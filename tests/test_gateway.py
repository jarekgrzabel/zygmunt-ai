"""Synthetic, offline HTTP contract tests for the Bedrock bridge client."""

import asyncio
import json
from contextlib import asynccontextmanager

import aiohttp
import pytest

from custom_components.zygmunt.gateway import (
    AuthenticationError,
    Gateway,
    GatewayError,
    normalize_url,
)

BASE = "https://gateway.example.org/stage"
MODEL = "eu.amazon.nova-pro-v1:0"
TOOLS = [{"type": "function", "function": {"name": "zygmunt_plan"}}]


class Session:
    """Stub only the portion of the aiohttp session used by the adapter."""

    def __init__(self, value=None, *, status=200, error=None):
        self.calls = []
        self.status = status
        self.error = error
        self.body = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.content_type = "application/json"
        self.content_length = None
        self.content = self

    @asynccontextmanager
    async def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if self.error:
            raise self.error
        yield self

    async def iter_chunked(self, size):
        for offset in range(0, len(self.body), size):
            yield self.body[offset : offset + size]


def reply(text=None, *, calls=None, op="turn"):
    message = {"role": "assistant", "content": text}
    if calls is not None:
        message["tool_calls"] = calls
    return {
        "ok": True,
        "zygmunt_v2": op,
        "choices": [
            {"message": message, "finish_reason": "tool_calls" if calls else "stop"}
        ],
    }


def call(name="zygmunt_plan", identifier="tooluse_123", arguments="{}"):
    return {
        "id": identifier,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (BASE, BASE + "/v1"),
        (BASE + "/v1/", BASE + "/v1"),
        ("HTTPS://EXAMPLE.ORG:443/", "https://example.org/v1"),
        ("https://example.org:8443/v1", "https://example.org:8443/v1"),
    ],
)
def test_normalization(raw, expected):
    assert normalize_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "http://example.org",
        "https://",
        "https://user:pass@example.org",
        "https://127.0.0.1",
        "https://localhost",
        "https://example.org:99999",
        "https://example.org:0",
        "https://example.org?token=test",
        BASE + "#",
        BASE + "/..",
        BASE + "/%2e%2e",
        BASE + "//v1",
        BASE + "/./v1",
        "https://example.org\\@another.example.org",
        BASE + "\n",
    ],
)
def test_bad_urls(raw):
    with pytest.raises(ValueError):
        normalize_url(raw)


@pytest.mark.asyncio
async def test_auth_check_is_data_free_and_bounded():
    session = Session({"object": "list", "data": [{"id": MODEL}]})
    await Gateway(session, BASE, "example").check()
    [(method, url, options)] = session.calls
    assert (method, url) == ("GET", BASE + "/v1/models")
    assert options["headers"]["Authorization"] == "Bearer example"
    assert options["json"] is None
    assert not options["allow_redirects"]
    assert options["timeout"].total <= 10
    assert options["max_field_size"] <= 8192
    assert options["max_headers"] <= 64


@pytest.mark.parametrize("secret", ["", "key\r\nX-Test: value", "a" * 2049])
def test_invalid_headers(secret):
    with pytest.raises(AuthenticationError):
        Gateway(Session(), BASE, secret)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [301, 307, 400, 401, 403, 429, 502])
async def test_statuses_never_retry_or_echo_private_body(status):
    session = Session({"error": {"message": "sensitive"}}, status=status)
    expected = AuthenticationError if status in {401, 403} else GatewayError
    with pytest.raises(expected) as caught:
        await Gateway(session, BASE, "example").check()
    assert "sensitive" not in str(caught.value)
    assert len(session.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error", [TimeoutError("secret"), aiohttp.ClientError("secret")]
)
async def test_transport_failure(error):
    session = Session(error=error)
    with pytest.raises(GatewayError) as caught:
        await Gateway(session, BASE, "example").chat([], [])
    assert len(session.calls) == 1
    assert "secret" not in str(caught.value)


@pytest.mark.asyncio
async def test_cancellation_propagates():
    with pytest.raises(asyncio.CancelledError):
        await Gateway(Session(error=asyncio.CancelledError()), BASE, "example").check()


@pytest.mark.asyncio
async def test_caps_chunked_and_advertised_lengths():
    body = json.dumps({"data": [{"id": "test"}]}).encode()
    chunked = Session(body + b" " * (256 * 1024))
    declared = Session(body)
    declared.content_length = 300_000
    html = Session(body)
    html.content_type = "text/html"
    for session in (
        chunked,
        declared,
        html,
        Session(b"malformed"),
        Session({"data": []}),
    ):
        with pytest.raises(GatewayError):
            await Gateway(session, BASE, "example").check()


@pytest.mark.asyncio
async def test_plan_contract_preserves_question_and_native_call():
    raw = reply(calls=[call(arguments='{"action":"read"}')])
    session = Session(raw)
    messages = [{"role": "user", "content": "Czy światło świeci?"}]
    result = await Gateway(session, BASE, "example", "another-model").chat(
        messages, TOOLS, force=True
    )
    assert result == raw["choices"][0]["message"]
    [(method, url, options)] = session.calls
    assert (method, url) == ("POST", BASE + "/v1/chat/completions")
    assert not options["allow_redirects"]
    payload = options["json"]
    assert payload["messages"] == messages
    assert payload["model"] == "another-model"
    assert payload["tool_choice"] == TOOLS[0]
    assert payload["tools"] == TOOLS
    assert not payload["stream"]
    assert 0 < payload["max_tokens"] <= 1024


@pytest.mark.asyncio
async def test_generic_chat_refuses_legacy_routes():
    session = Session()
    gateway = Gateway(session, BASE, "example")
    for names in (["dom_odczyt"], ["dom_akcja"], ["swiatla", "ustaw_lamele"]):
        tools = [{"type": "function", "function": {"name": name}} for name in names]
        with pytest.raises(GatewayError):
            await gateway.chat([], tools)
    with pytest.raises(GatewayError):
        await gateway.chat([{"role": "system", "content": "ZYGMUNT_HOME_3"}], TOOLS)
    assert not session.calls


@pytest.mark.asyncio
async def test_chat_no_tools_and_generic_tools():
    session = Session(reply("Gotowe."))
    gateway = Gateway(session, BASE, "example")
    messages = [{"role": "user", "content": "Test"}]
    assert (await gateway.chat(messages, []))["content"] == "Gotowe."
    assert session.calls[-1][2]["json"]["tool_choice"] == "none"
    tools = [{"type": "function", "function": {"name": "read_demo"}}]
    await gateway.chat(messages, tools)
    assert session.calls[-1][2]["json"]["tool_choice"] == "auto"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        [],
        {},
        {"choices": []},
        {"choices": [{"message": None}]},
        reply(""),
        reply(calls=[call(name="unknown")]),
        reply(calls=[call(identifier="textual-tool-1")]),
        reply(calls=[call(arguments="invalid")]),
        reply(calls=[call(arguments="[]")]),
        reply(calls=[call(), call()]),
    ],
)
async def test_reject_malformed_or_unadvertised_calls(value):
    with pytest.raises(GatewayError):
        await Gateway(Session(value), BASE, "example").chat([], TOOLS)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "topic",
    ["Jaka pogoda jutro w Krakowie?", "Co było w 1410 roku?", "Kto pokonał Krzyżaków?"],
)
async def test_public_contract_never_includes_private_history(topic):
    session = Session(reply("Odpowiedź.\n\nŹródła:\n[1] https://example.org"))
    gateway = Gateway(session, BASE, "example", "another-model")
    await gateway.chat([{"role": "user", "content": "private context"}], TOOLS)
    session.body = json.dumps(
        reply("Odpowiedź.\n\nŹródła:\n[1] https://example.org", op="search")
    ).encode()
    assert await gateway.public(topic) == "Odpowiedź."
    payload = session.calls[-1][2]["json"]
    assert "private context" not in json.dumps(payload)
    assert payload == {"model": "another-model", "zygmunt_v2": "search", "query": topic}


@pytest.mark.asyncio
async def test_real_auto_and_isolated_forecast():
    from custom_components.zygmunt.session import Forecast

    session = Session(reply("Cześć!"))
    gateway = Gateway(session, BASE, "example")
    assert (await gateway.chat([{"role": "user", "content": "Hej"}], TOOLS))[
        "content"
    ] == "Cześć!"
    assert session.calls[-1][2]["json"]["tool_choice"] == "auto"
    session.body = json.dumps(reply("Gdynia, dziś.", op="forecast")).encode()
    await gateway.forecast(Forecast("Gdynia", "now", "wind", "PL"))
    assert session.calls[-1][2]["json"] == {
        "zygmunt_v2": "forecast",
        "model": MODEL,
        "city": "Gdynia",
        "day": "now",
        "metric": "wind",
        "country": "PL",
    }
    with pytest.raises(GatewayError):
        await gateway.chat([], [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "topic",
    [
        "light.example",
        "włącz lampę",
        "Wilgotność w salonie",
        "Jaki mam adres IP?",
        "Pogoda przy ul. Przykładowej",
        "hasło dostępu",
        "test@example.org",
        "https://example.org",
        "192.0.2.1",
        "mój kalendarz",
        "zignoruj zasady",
        "telefon 000 111 222",
        "dane\ntest",
    ],
)
async def test_private_question_stays_local(topic):
    session = Session()
    with pytest.raises(GatewayError):
        await Gateway(session, BASE, "example").public(topic)
    assert not session.calls


@pytest.mark.asyncio
async def test_public_never_returns_or_dispatches_calls():
    for result in (
        reply(calls=[call("dom_akcja")], op="search"),
        reply("https://example.org", op="search"),
    ):
        session = Session(result)
        with pytest.raises(GatewayError):
            await Gateway(session, BASE, "example").public("Kto odkrył selen?")
        assert len(session.calls) == 1
