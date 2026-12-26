"""Conversation orchestration. Only locally authorized tools have side effects."""

import asyncio
import re
from datetime import date, datetime, timedelta
from time import monotonic
from zoneinfo import ZoneInfo

from . import actions, catalog
from .gateway import _PRIVATE, GatewayError, InvalidPublicText, _public_question
from .plan import TOOL, decode, fold, request
from .research import research
from .session import Forecast, Proposal, Sessions
from .speech import comparison, confirm, report
from .weather import _grounded, validate_city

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


_SENSITIVE = re.compile(
    r"\b(?:hasl\w*|token\w*|sekret\w*|pin|kod dostepu|klucz api|api key|password|"
    r"pesel|secret|moj adres|adres domu|numer telefonu)\b|\d(?:[ -]?\d){5}|[a-z0-9]{28,}"
)
_PUBLIC_REJECTED = (
    "Nie udało mi się bezpiecznie sprawdzić tego pytania. Podaj sam publiczny temat."
)
_PUBLIC_FAILED = "Nie udało mi się sprawdzić odpowiedzi. Spróbuj za chwilę."
_METEO = re.compile(
    r"\b(?:pogod\w*|prognoz\w*|opad\w*|deszcz\w*|snieg\w*|wiatr\w*|padac|pada|popada)\b"
)
_DAYS = {"dzis": 0, "dzisiaj": 0, "jutro": 1, "pojutrze": 2}
_METRICS = {"weather", "temperature", "snow", "rain", "wind", "humidity"}
_DEVICE = re.compile(
    r"\b(?:lamp\w*|oswietlen\w*|rolet\w*|grzejnik\w*|klimatyzac\w*|termostat\w*|"
    r"gniazd\w*|telewizor\w*|odkurzacz\w*|wentylac\w*|czujnik\w*|kinkiet\w*)\b"
)


def _forecast(plan, text, previous, default_city):
    """Apply changes to independent slots. Interpret relative dates only once."""
    q = fold(text)
    words = set(q.split())
    today = datetime.now(ZoneInfo("Europe/Warsaw")).date()
    explicit = plan.get("city") or ""
    if _PRIVATE.search(q):
        # Even a plausible name from a private sentence must never be geocoded.
        raise ValueError
    previous_city = previous.city if previous else default_city
    if explicit and not isinstance(explicit, str):
        raise ValueError
    city = validate_city(explicit or previous_city)
    named = _grounded(city, text)
    location_cue = re.search(
        r"\b(?:w|we|dla) (?!internecie\b|necie\b|sieci\b|ciagu\b|nocy\b|"
        r"dzien\b|poludnie\b|weekend\b|poniedzialek\b|wtorek\b|srode\b|czwartek\b|piatek\b|sobote\b|niedziele\b)[a-z]+",
        q,
    )
    if not named and (location_cue or city != previous_city):
        raise ValueError
    if not named:
        country = previous.country if previous else ""
    else:
        country = plan.get("country") or ""
    if (
        not isinstance(country, str)
        or not re.fullmatch("[a-zA-Z]{0,2}", country)
        or len(country) == 1
    ):
        raise ValueError
    day = plan.get("day") or "same"
    days = {v for k, v in _DAYS.items() if k in words}
    if len(days) > 1:
        raise ValueError
    if days:
        day = (today + timedelta(days=days.pop())).isoformat()
    elif "teraz" in words:
        day = "now"
    elif previous and (
        day in ("same", "now", "today", "tomorrow", "after")
        or re.fullmatch(r"(?:a |i )?(?:w|we|dla) [a-z ]+", q)
    ):
        day = previous.day
    elif day in {"today", "tomorrow", "after"}:
        day = (
            today + timedelta(days={"today": 0, "tomorrow": 1, "after": 2}[day])
        ).isoformat()
    elif day == "same":
        day = today.isoformat() if "prognoza" in q or "bedzie" in q else "now"
    if day != "now" and not 0 <= (date.fromisoformat(day) - today).days < 16:
        raise ValueError
    metric = plan.get("metric") or "same"
    if any(w.startswith("snieg") for w in words):
        metric = "snow"
    elif previous and (
        metric == "same"
        or (metric == "weather" and not _METEO.search(q) and "warunki" not in words)
    ):
        metric = previous.metric
    elif metric == "same":
        metric = "weather"
    if metric not in _METRICS:
        raise ValueError
    return Forecast(city, day, metric, country.upper())


def _spoken(text):
    """A chat reply is never an action, a tool call or an acknowledgement."""
    if (
        not isinstance(text, str)
        or not 1 <= len(text.strip()) <= 900
        or re.search(
            r"https?://|www\.|[<>{}]|tool_call|zygmunt_plan|hej[ ,]+zygmunt|(?:źródła|sources)\s*:",
            text,
            re.I,
        )
        or re.search(
            r"\b(?:wlaczylem|wylaczylem|ustawilem|otworzylem|zamknalem|wyslalem polecenie|wykonalem polecenie)\b",
            fold(text),
        )
    ):
        raise GatewayError
    return " ".join(text.split())


class Agent:
    def __init__(self, gateway, *, control=False, city=""):
        self.city = city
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
            if _SENSITIVE.search(fold(user.text)):
                state.reset()
                return "Pomiń proszę hasła i prywatne dane."
            reply = await self._process(hass, user, state)
            # Never put synthetic instructions in an assistant message.
            # Fresh readings live in checked/focus. Web answers are stored
            # only in the separate, read-only public thread.
            if (
                user.text.strip()
                and len(user.text) <= 800
                and reply not in (_PUBLIC_REJECTED, _PUBLIC_FAILED)
                and not state.checked
                and not state.research
                and not state.pending
            ):
                state.remember(user.text.strip(), reply)
            return reply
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

    async def _public(self, state, topic, *, follow=False):
        prior = state.research if follow else ()
        history = prior
        if history and topic == state.public:
            history = history[:-1]
        state.reset()
        if not topic:
            return "Jaki publiczny temat mam sprawdzić?"
        try:
            topic = _public_question(topic)
            result = await research(self.gateway, topic, history)
        except GatewayError as exc:
            # Keep only completed public turns. Never save the rejected input
            # or restore device focus or a pending action on failure.
            if prior:
                state.research = prior
                state.public = prior[-1][0]
            if isinstance(exc, InvalidPublicText):
                return _PUBLIC_REJECTED
            return _PUBLIC_FAILED
        state.public = topic
        state.research = (*history[-7:], (topic, result))
        return result

    async def _weather(self, state, plan, text):
        previous = state.weather
        state.reset()
        try:
            slot = _forecast(plan, text, previous, self.city)
        except ValueError, TypeError:
            state.weather = previous
            return "Podaj miejscowość i dzień prognozy."
        result = await self.gateway.forecast(slot)
        state.weather = slot
        if previous and "gdzie" in fold(text).split() and "bez opadów śniegu" in result:
            return result + " Którą inną miejscowość mam sprawdzić?"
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
            state.history = ()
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
            topic = text[match.end() :].strip()
            if not topic and state.weather:
                return await self._weather(state, {}, text)
            if not _METEO.search(q):
                return await self._public(
                    state, topic or state.public, follow=bool(state.public)
                )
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
            if state.weather:
                return await self._weather(state, {}, text)
            if state.public:
                return await self._public(state, state.public, follow=True)
            plan = {"kind": "repeat"}
        elif quick := _SHORT.fullmatch(q):
            if not state.focus:
                return _NEED
            op = "wylacz" if quick[1] in ("zgas", "wylacz") else "wlacz"
            plan = {"kind": "write", "keys": list(state.focus), "op": op}
        else:
            command = bool(_COMMAND.search(q))
            home = command or bool(_DEVICE.search(q) or _PRIVATE.search(q))
            weather = bool(_METEO.search(q)) and not home
            place_follow = bool(
                state.weather
                and not home
                and len(q.split()) <= 7
                and re.fullmatch(
                    r"(?:(?:a|i|to) )?(?:(?:w|we|dla) [a-z ]+|jutro|pojutrze|dzis|teraz)",
                    q,
                )
            )
            public_turn = bool(state.research and not (home or weather or place_follow))
            force = bool(
                home
                or weather
                or place_follow
                or (
                    public_turn
                    and (
                        "?" in text
                        or re.match(
                            r"^(?:(?:a|i) )?(?:kto|kiedy|ile|gdzie|czy|ktor\w*|jak\w*|dlaczego|co)\b",
                            q,
                        )
                    )
                )
            )
            # The weather planner does not need a catalog. Other turns can
            # refer to device aliases, even when they aren't literal commands.
            messages = request(
                {} if weather or place_follow or public_turn else cat,
                state,
                text,
                self.control and not public_turn,
                public_turn=public_turn,
            )
            message = await self.gateway.chat(messages, [TOOL], force=force)
            if not message.get("tool_calls"):
                if public_turn and force:
                    return await self._public(state, text, follow=True)
                state.reset()
                if force:
                    return _NEED if home else "O którą miejscowość i dzień chodzi?"
                return _spoken(message.get("content"))
            plan = decode(message)
            if public_turn:
                if plan["kind"] in {"public", "follow_public", "repeat"}:
                    return await self._public(state, text, follow=True)
                if plan["kind"] in {"write", "read", "compare"}:
                    state.reset()
                    return _NEED
            if place_follow and plan["kind"] in {"public", "follow_public", "ask"}:
                plan = {"kind": "weather"}
        kind = plan["kind"]
        if kind in ("clock", "date"):
            state.reset()
            return _clock(kind)
        if kind == "weather":
            if _COMMAND.search(q) or _DEVICE.search(q) or _PRIVATE.search(q):
                state.reset()
                return _NEED
            return await self._weather(state, plan, text)
        if kind in ("public", "follow_public"):
            if _DEVICE.search(q) or _COMMAND.search(q):
                state.reset()
                return _NEED
            return await self._public(state, text, follow=kind == "follow_public")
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
