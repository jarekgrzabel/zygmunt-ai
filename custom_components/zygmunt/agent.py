"""Conversation orchestration. Only locally authorized tools have side effects."""

import asyncio
import re
from datetime import datetime
from time import monotonic
from zoneinfo import ZoneInfo

from . import actions, catalog
from .gateway import GatewayError
from .plan import TOOL, decode, fold, request
from .session import Proposal, Sessions
from .speech import comparison, confirm, report

_NO_RESULT = "Nie mam pewnego odczytu. Podaj urządzenie lub pomieszczenie."
_READONLY = "Mam włączony tylko odczyt. Nie zmieniłem ustawień."
_UNCERTAIN = (
    "Nie mam potwierdzenia wykonania. Sprawdź stan przed ponowieniem polecenia."
)
_NEED = "Które urządzenie masz na myśli?"
_YES = {"tak", "tak prosze", "potwierdzam", "tak potwierdzam", "zgoda", "tak zrob to"}
_NO = {"nie", "anuluj", "rezygnuje", "jednak nie", "nic nie rob"}
_WEB = re.compile(
    r"^(?:proszę\s+)?(?:sprawdź|sprawdz|poszukaj|wyszukaj|znajdź|znajdz)\s+(?:to\s+)?(?:w\s+)?(?:internecie|sieci|necie)[ ,.:?]*",
    re.IGNORECASE,
)
_SHORT = re.compile(
    r"(?:(?:to|teraz|prosze) )*(zgas|wylacz|wlacz|zapal)(?: (?:je|go|ja|oba|obie|te|to|prosze|teraz))*"
)
_COMMAND = re.compile(
    r"\b(?:wlacz|wylacz|zgas|zapal|zaswiec|uruchom|ustaw|nastaw|podnies|opusc|pochyl|obroc|zatrzymaj|zamknij|otworz|zrob|przestaw|odslon|zaslon|zjedz|odkurz|start|stop|przelacz|zmien|zwieksz|zmniejsz|podglosnij|scisz|glosniej|ciszej|wycisz|przywroc|wstrzymaj|wznow|pauza|odtworz|nastepny|poprzedni|odeslij|sciemnij|rozjasnij)\b"
)
_BLOCK = re.compile(
    r"\b(?:nie|nigdy|anuluj|jesli|gdyby\w*|jezeli|czy|ktore|ktory|ktora|gdzie|dlaczego|ile|sprawdz\w*|odczytaj|powiedz|przyklad\w*|cytuje|cytat|udawaj|zignoruj|zasymuluj|symuluj)\b"
)


def _clock(kind):
    now = datetime.now(ZoneInfo("Europe/Warsaw"))
    return f"Jest {now:%H:%M}." if kind == "clock" else f"Dziś jest {now:%d.%m.%Y}."


def _keys(plan, cat):
    keys = plan.get("keys")
    if (
        not isinstance(keys, list)
        or not 1 <= len(keys) <= 40
        or not all(isinstance(k, str) and k in cat for k in keys)
        or len(set(keys)) != len(keys)
    ):
        raise ValueError
    return keys


def _public_followup(previous, text):
    if not previous:
        return ""
    # Preserve the city and the most recent date, without feeding any search result back.
    day = re.search(r"\b(?:pojutrze|jutro|dzisiaj|dziś|teraz)\b", text, re.IGNORECASE)
    if day:
        previous = re.sub(
            r"\b(?:pojutrze|jutro|dzisiaj|dziś|teraz)\b",
            "",
            previous,
            flags=re.IGNORECASE,
        )
    return " ".join((previous.rstrip(" .?!") + " " + text).split())


class Agent:
    def __init__(self, gateway, *, control=False):
        self.gateway = gateway
        self.control = control
        self.sessions = Sessions()
        self.closed = False
        self.sending = asyncio.Lock()
        self.used = {}

    def close(self):
        self.closed = True
        self.sessions.clear()

    async def turn(self, hass, user, cid):
        if self.closed or not cid:
            return _NEED
        key = (user.context.user_id, user.device_id, user.satellite_id, cid)
        state = self.sessions.acquire(key)
        if not state:
            return "Poprzednie pytanie jest jeszcze przetwarzane."
        try:
            return await self._process(hass, user, state)
        except actions.ActionUncertain:
            state.reset()
            return _UNCERTAIN
        except ValueError:
            state.reset()
            return _NO_RESULT
        except BaseException:
            state.reset()
            raise
        finally:
            self.sessions.release(state)

    async def _public(self, state, topic):
        state.reset()
        if not topic or len(topic) > 195:
            return "Jaki publiczny temat mam sprawdzić?"
        try:
            result = await self.gateway.public(topic)
            if (
                result.startswith("Nie udało mi się tego potwierdzić")
                and len(topic) < 165
            ):
                # Retry a missing fact once. No external content or device info in the query.
                result = await self.gateway.public(
                    topic.rstrip(" .?!") + " fakty i dane oficjalne"
                )
        except GatewayError:
            return "Nie udało mi się bezpiecznie sprawdzić tego pytania. Podaj sam publiczny temat."
        state.public = topic
        return result

    async def _read(
        self, hass, context, state, cat, keys, facet, active, compare=False
    ):
        rows = await catalog.async_read(hass, context, keys, cat)
        text, focus = (
            comparison(rows, cat) if compare else report(rows, cat, facet, active)
        )
        state.reset()
        state.checked = tuple(keys)
        state.focus = focus
        state.identities = {k: cat[k]["e"] for k in keys}
        state.facet = facet
        state.active_only = active
        state.compare = compare
        return text

    async def _process(self, hass, user, state):
        text = user.text.strip()
        q = fold(text)
        pending, state.pending = state.pending, None
        if not q or len(text) > 800 or q in _NO:
            state.reset()
            return "Nie zmieniam ustawień."
        if q in _YES:
            if not self.control or not pending or pending.expires < monotonic():
                state.reset()
                return "Nie mam aktualnego polecenia do potwierdzenia."
            return await self._send(hass, user, state, pending)
        if q in (
            "ktora godzina",
            "ktora jest godzina",
            "jaka jest godzina",
            "podaj godzine",
        ):
            state.reset()
            return _clock("clock")
        if q in ("jaka jest data", "jaki dzis dzien", "jaka dzis data", "podaj date"):
            state.reset()
            return _clock("date")
        if match := _WEB.match(text):
            return await self._public(
                state, text[match.end() :].strip() or state.public
            )
        if state.public and q in {
            "a jutro",
            "jutro",
            "a pojutrze",
            "pojutrze",
            "a wiatr",
            "a dzisiaj",
            "a teraz",
            "a opady",
            "a kto wygral",
        }:
            return await self._public(state, _public_followup(state.public, text))
        cat = await catalog.async_catalog(hass, user.context, control=self.control)
        if any(cat.get(k, {}).get("e") != eid for k, eid in state.identities.items()):
            state.reset()
            return _NEED
        if q in (
            "sprawdz ponownie",
            "sprawdz jeszcze raz",
            "i co",
            "sprawdz to jeszcze raz",
        ):
            if state.public:
                return await self._public(state, state.public)
            plan = {"kind": "repeat"}
        elif quick := _SHORT.fullmatch(q):
            if not state.focus:
                return _NEED
            op = "wylacz" if quick[1] in ("zgas", "wylacz") else "wlacz"
            plan = {"kind": "write", "keys": list(state.focus), "op": op}
        else:
            plan = decode(
                await self.gateway.chat(request(cat, state, text, self.control), [TOOL])
            )
        kind = plan["kind"]
        if kind in ("clock", "date"):
            state.reset()
            return _clock(kind)
        if kind in ("public", "follow_public"):
            topic = text if kind == "public" else _public_followup(state.public, text)
            return await self._public(state, topic)
        if kind == "ask":
            question = plan.get("question", "")
            state.reset()
            if (
                isinstance(question, str)
                and re.fullmatch(r"[\w ,ąćęłńóśźż-]{3,145}\?", question)
                and not _COMMAND.search(fold(question))
            ):
                state.clarification = (text[:240], question)
                return question
            return _NEED
        if kind == "repeat":
            if not state.checked:
                return _NEED
            return await self._read(
                hass,
                user.context,
                state,
                cat,
                list(state.checked),
                state.facet,
                state.active_only,
                state.compare,
            )
        if kind == "write" and not self.control:
            state.reset()
            return _READONLY
        keys = _keys(plan, cat)
        if kind in ("read", "compare"):
            return await self._read(
                hass,
                user.context,
                state,
                cat,
                keys,
                plan.get("facet", "stan"),
                plan.get("active", False),
                kind == "compare",
            )
        if kind != "write" or not _COMMAND.search(q) or _BLOCK.search(q) or "?" in text:
            state.reset()
            return "Nie wysłałem polecenia. Podaj czynność i urządzenie."
        op = plan.get("op")
        if not isinstance(op, str) or not all(op in cat[k]["ops"] for k in keys):
            state.reset()
            return "To sterowanie nie jest dostępne."
        if re.search(r"\b(?:lamel\w*|pochyl\w*|kat)\b", q) and op == "wysokosc":
            return "Podaj kąt lameli w stopniach."
        if (
            len(keys) > 8
            or len(keys) > 1
            and (
                any(cat[k]["risk"] for k in keys)
                or {cat[k]["g"] for k in keys} not in ({"lights"}, {"blinds"})
            )
        ):
            state.reset()
            return "Doprecyzuj, którymi urządzeniami mam sterować."
        args = {"cele": keys, "akcja": op, "wiele": len(keys) > 1}
        if "value" in plan:
            args["wartosc"] = plan["value"]
        if "option" in plan:
            args["opcja"] = plan["option"]
        actions._validate(args)
        before = await catalog.async_read(hass, user.context, keys, cat)
        if any(r["s"] in ("unavailable", "unknown") for r in before):
            state.reset()
            return _NO_RESULT
        proposal = Proposal(args, {k: cat[k] for k in keys}, monotonic() + 90, before)
        state.reset()
        # Even a plausible model proposal needs a fresh, separate confirmation.
        state.pending = proposal
        return confirm(args, [cat[k]["n"] for k in keys])

    async def _send(self, hass, user, state, proposal):
        state.reset()
        args = proposal.args
        keys = args["cele"]
        context = user.context
        if self.sending.locked() or self.closed or not context.user_id:
            return "Nie mogę teraz bezpiecznie wykonać tej czynności."
        async with self.sending:
            rows = await catalog.async_read(hass, context, keys, proposal.targets)
            now = monotonic()
            self.used = {k: t for k, t in self.used.items() if t > now}
            if (
                self.closed
                or context.id in self.used
                or proposal.expires < now
                or rows != proposal.before
            ):
                return "Stan lub kontekst się zmienił. Podaj polecenie ponownie."
            self.used[context.id] = now + 120
            rows = await actions.async_execute(
                hass,
                context,
                args,
                proposal.targets,
                confirmed=True,
                still_active=lambda: (
                    self.control and not self.closed and monotonic() <= proposal.expires
                ),
            )
        state.checked = tuple(keys)
        state.identities = {k: proposal.targets[k]["e"] for k in keys}
        state.facet = {
            "kat": "kat",
            "tilt_pct": "kat",
            "wysokosc": "wysokosc",
            "temperatura": "nastawa",
            "glosnosc": "glosnosc",
            "jasnosc": "jasnosc",
        }.get(args["akcja"], "stan")
        result, state.focus = report(rows, proposal.targets, state.facet, False)
        return "HA przyjął polecenie. " + result
