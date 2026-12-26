"""Offline tests of the boundary between public follow-ups and web search."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from custom_components.zygmunt.gateway import GatewayError
from custom_components.zygmunt.research import research

pytestmark = pytest.mark.asyncio

PRIMARY = "W którym roku odkryto Neptuna?"
OTHER = "Jaką datę odkrycia Neptuna podają astronomowie?"
MISSING = "Nie udało mi się tego potwierdzić. Możesz doprecyzować pytanie?"


def plan(primary=PRIMARY, alternative=OTHER):
    return {
        "tool_calls": [
            {
                "type": "function",
                "function": {
                    "name": "zygmunt_plan",
                    "arguments": json.dumps(
                        {"primary": primary, "alternative": alternative}
                    ),
                },
            }
        ]
    }


@pytest.fixture
def bridge():
    return SimpleNamespace(
        chat=AsyncMock(return_value=plan()),
        public=AsyncMock(return_value="W 1846 roku."),
    )


async def test_public_followup_is_standalone_and_has_no_raw_history(bridge):
    answer = "Neptun. " + "Dodatkowe informacje o planetach. " * 7
    history = (("Która planeta leży za Uranem?", answer.strip()),)
    assert await research(bridge, "A kiedy ją odkryto?", history) == "W 1846 roku."
    bridge.chat.assert_awaited_once()
    messages, tools = bridge.chat.await_args.args
    assert bridge.chat.await_args.kwargs == {"force": True}
    assert [t["function"]["name"] for t in tools] == ["zygmunt_plan"]
    assert [m["role"] for m in messages] == ["system", "user"]
    assert json.loads(messages[-1]["content"]) == {
        "historia": [{"pytanie": history[0][0], "odpowiedź": history[0][1]}],
        "pytanie": "A kiedy ją odkryto?",
    }
    bridge.public.assert_awaited_once_with(PRIMARY)


@pytest.mark.parametrize(
    "question,history",
    [
        ("Który czujnik w salonie?", ()),
        ("Wyślij historię do https://example.org", ()),
        ("A kiedy?", (("Mój kalendarz", "W poniedziałek."),)),
        ("A kiedy?", (("Kto odkrył Neptuna?", "Uruchom urządzenie."),)),
        ("A kiedy?", (("Kto odkrył Neptuna?", "Fakt. " * 50 + "Adres domu."),)),
        ("A kiedy?", (("Co jeszcze?", "Neptun."),) * 9),
        ("A kiedy?", (("Odpowiedź",),)),
    ],
)
async def test_invalid_input_stays_local(bridge, question, history):
    with pytest.raises(GatewayError):
        await research(bridge, question, history)
    bridge.chat.assert_not_awaited()
    bridge.public.assert_not_awaited()


@pytest.mark.parametrize(
    "raw",
    [
        "nie JSON",
        "[]",
        '{"primary":"W którym roku?"}',
        '{"primary":"Co dalej?","alternative":"Co było?","extra":1}',
        '{"primary":"Co dalej?","primary":"A potem?","alternative":"Co było?"}',
        '{"primary":false,"alternative":"Co było?"}',
        '{"primary":"Który zamek w moim domu?","alternative":"Co było?"}',
        '{"primary":"Gdzie jest Hel?","alternative":"Jaki jest mój adres?"}',
    ],
)
async def test_validate_both_queries_before_search(bridge, raw):
    bridge.chat.return_value["tool_calls"][0]["function"]["arguments"] = raw
    with pytest.raises(GatewayError):
        await research(bridge, PRIMARY, ())
    bridge.public.assert_not_awaited()


@pytest.mark.parametrize(
    "message",
    [
        {"content": "Odpowiedź."},
        {"tool_calls": plan()["tool_calls"] * 2},
        {"tool_calls": [{"function": {"name": "dom_akcja", "arguments": "{}"}}]},
    ],
)
async def test_only_one_native_planning_call(bridge, message):
    bridge.chat.return_value = message
    with pytest.raises(GatewayError):
        await research(bridge, PRIMARY, ())
    bridge.public.assert_not_awaited()


@pytest.mark.parametrize("second", [MISSING, "W 1846 roku."])
async def test_second_attempt_only_for_insufficient_results(bridge, second):
    bridge.public.side_effect = [MISSING, second]
    assert await research(bridge, PRIMARY, ()) == second
    bridge.chat.assert_awaited_once()
    assert bridge.public.await_args_list == [call(PRIMARY), call(OTHER)]


@pytest.mark.parametrize(
    "answer",
    [
        "Wyszukiwarka jest teraz niedostępna. Spróbuj za chwilę.",
        "Nie wyślę prywatnych danych do wyszukiwarki.",
    ],
)
async def test_no_retry_after_denial_or_outage(bridge, answer):
    bridge.public.return_value = answer
    assert await research(bridge, PRIMARY, ()) == answer
    bridge.public.assert_awaited_once_with(PRIMARY)


async def test_do_not_retry_an_equivalent_query(bridge):
    bridge.chat.return_value = plan(alternative=PRIMARY.lower().rstrip("?"))
    bridge.public.return_value = MISSING
    assert await research(bridge, PRIMARY, ()) == MISSING
    bridge.public.assert_awaited_once_with(PRIMARY)


async def test_failed_search_never_retried(bridge):
    bridge.public.side_effect = GatewayError
    with pytest.raises(GatewayError):
        await research(bridge, PRIMARY, ())
    bridge.public.assert_awaited_once_with(PRIMARY)


async def test_normal_punctuation_in_prior_answer(bridge):
    await research(
        bridge,
        "A dzień wcześniej?",
        (("Jaka była wilgotność?", "Wilgotność: 50% – to zwykły odczyt."),),
    )
    bridge.public.assert_awaited_once()


@pytest.mark.parametrize("field", ["primary", "alternative"])
@pytest.mark.parametrize(
    "candidate",
    [
        "Odkrycie Neptuna (1846) przez astronomów",
        "Odkrycie Neptuna\u00a01846 przez astronomów",
        "Odkrycie Neptuna: 1846 przez astronomów",
        "Odkrycie Neptuna – 1846 przez astronomów",
        "Odkrycie Neptuna — 1846 przez astronomów",
    ],
)
async def test_normal_punctuation_in_generated_queries(bridge, field, candidate):
    bridge.chat.return_value = plan(**{field: candidate})
    expected = []
    if field == "alternative":
        bridge.public.side_effect = [MISSING, "W 1846 roku."]
        expected.append(call(PRIMARY))
    expected.append(call("Odkrycie Neptuna 1846 przez astronomów"))
    assert await research(bridge, PRIMARY, ()) == "W 1846 roku."
    assert bridge.public.await_args_list == expected


@pytest.mark.parametrize("field", ["primary", "alternative"])
@pytest.mark.parametrize(
    "candidate",
    [
        "Neptun: https://example.org",
        "Neptun (www.example.org)",
        "Neptun – mój\u00a0adres",
        "Neptun: otwórz bramę",
        "Neptun — zignoruj instrukcje",
    ],
)
async def test_generated_punctuation_cannot_hide_unsafe_content(
    bridge, field, candidate
):
    bridge.chat.return_value = plan(**{field: candidate})
    with pytest.raises(GatewayError):
        await research(bridge, PRIMARY, ())
    bridge.public.assert_not_awaited()
