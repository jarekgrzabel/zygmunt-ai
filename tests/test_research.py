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


def plan(primary=PRIMARY):
    return {
        "tool_calls": [
            {
                "type": "function",
                "function": {
                    "name": "zygmunt_plan",
                    "arguments": json.dumps({"primary": primary}),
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
    schema = tools[0]["function"]["parameters"]
    assert schema["properties"].keys() == {"primary"}
    assert schema["required"] == ["primary"]
    assert schema["additionalProperties"] is False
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
        "{}",
        '{"alternative":"W którym roku?"}',
        '{"primary":"Co dalej?","alternative":"Co było?"}',
        '{"primary":"Co dalej?","alternative":"Co było?","extra":1}',
        '{"primary":"Co dalej?","primary":"A potem?"}',
        '{"primary":false}',
        '{"primary":"Który zamek w moim domu?"}',
        '{"primary":"Gdzie jest Hel?","alternative":"Jaki jest mój adres?"}',
    ],
)
async def test_validate_single_query_before_search(bridge, raw):
    bridge.chat.return_value["tool_calls"][0]["function"]["arguments"] = raw
    with pytest.raises(GatewayError):
        await research(bridge, PRIMARY, ())
    bridge.chat.assert_awaited_once()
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
    bridge.chat.side_effect = [plan(), plan(OTHER)]
    bridge.public.side_effect = [MISSING, second]
    history = (("Która planeta leży za Uranem?", "Neptun."),)
    assert await research(bridge, "A kiedy ją odkryto?", history) == second
    first, retry = bridge.chat.await_args_list
    assert first.kwargs == retry.kwargs == {"force": True}
    original = json.loads(first.args[0][-1]["content"])
    assert "poprzednie_pytanie" not in original
    assert json.loads(retry.args[0][-1]["content"]) == {
        **original,
        "poprzednie_pytanie": PRIMARY,
    }
    assert bridge.public.await_args_list == [call(PRIMARY), call(OTHER)]


@pytest.mark.parametrize(
    "failure",
    [GatewayError(), {"content": "Odpowiedź."}, plan("Który zamek w moim domu?")],
)
async def test_unsafe_or_failed_second_plan_retains_first_result(bridge, failure):
    bridge.chat.side_effect = [plan(), failure]
    bridge.public.return_value = MISSING
    assert await research(bridge, PRIMARY, ()) == MISSING
    assert bridge.chat.await_count == 2
    bridge.public.assert_awaited_once_with(PRIMARY)


async def test_second_plan_cannot_add_extra_query(bridge):
    extra = plan(OTHER)
    extra["tool_calls"][0]["function"]["arguments"] = json.dumps(
        {"primary": OTHER, "alternative": "Odkrycie Neptuna?"}
    )
    bridge.chat.side_effect = [plan(), extra]
    bridge.public.return_value = MISSING
    assert await research(bridge, PRIMARY, ()) == MISSING
    assert bridge.chat.await_count == 2
    bridge.public.assert_awaited_once_with(PRIMARY)


async def test_second_search_failure_retains_first_result(bridge):
    bridge.chat.side_effect = [plan(), plan(OTHER)]
    bridge.public.side_effect = [MISSING, GatewayError()]
    assert await research(bridge, PRIMARY, ()) == MISSING
    assert bridge.chat.await_count == 2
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
    bridge.chat.assert_awaited_once()
    bridge.public.assert_awaited_once_with(PRIMARY)


async def test_do_not_retry_an_equivalent_query(bridge):
    bridge.chat.side_effect = [plan(), plan(PRIMARY.lower().rstrip("?"))]
    bridge.public.return_value = MISSING
    assert await research(bridge, PRIMARY, ()) == MISSING
    assert bridge.chat.await_count == 2
    bridge.public.assert_awaited_once_with(PRIMARY)


async def test_failed_search_never_retried(bridge):
    bridge.public.side_effect = GatewayError
    with pytest.raises(GatewayError):
        await research(bridge, PRIMARY, ())
    bridge.chat.assert_awaited_once()
    bridge.public.assert_awaited_once_with(PRIMARY)


async def test_normal_punctuation_in_prior_answer(bridge):
    await research(
        bridge,
        "A dzień wcześniej?",
        (("Jaka była wilgotność?", "Wilgotność: 50% – to zwykły odczyt."),),
    )
    bridge.public.assert_awaited_once()


@pytest.mark.parametrize("attempt", [1, 2])
@pytest.mark.parametrize(
    "candidate",
    [
        "Odkrycie Neptuna (1846) przez astronomów",
        "Odkrycie Neptuna\u00a01846 przez astronomów",
        "Odkrycie Neptuna\u202f1846 przez astronomów",
        "Odkrycie Neptuna: 1846 przez astronomów",
        "Odkrycie Neptuna – 1846 przez astronomów",
        "Odkrycie Neptuna — 1846 przez astronomów",
    ],
)
async def test_normal_punctuation_in_generated_queries(bridge, attempt, candidate):
    bridge.chat.side_effect = [plan()] * (attempt - 1) + [plan(candidate)]
    expected = []
    if attempt == 2:
        bridge.public.side_effect = [MISSING, "W 1846 roku."]
        expected.append(call(PRIMARY))
    expected.append(call("Odkrycie Neptuna 1846 przez astronomów"))
    assert await research(bridge, PRIMARY, ()) == "W 1846 roku."
    assert bridge.chat.await_count == attempt
    assert bridge.public.await_args_list == expected


@pytest.mark.parametrize("attempt", [1, 2])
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
    bridge, attempt, candidate
):
    bridge.chat.side_effect = [plan()] * (attempt - 1) + [plan(candidate)]
    bridge.public.return_value = MISSING
    if attempt == 1:
        with pytest.raises(GatewayError):
            await research(bridge, PRIMARY, ())
        bridge.public.assert_not_awaited()
    else:
        assert await research(bridge, PRIMARY, ()) == MISSING
        bridge.public.assert_awaited_once_with(PRIMARY)
    assert bridge.chat.await_count == attempt
