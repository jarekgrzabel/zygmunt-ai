"""Stateless client for the Bedrock bridge. This module never executes tools."""

from __future__ import annotations

import json
import re
import unicodedata
from urllib.parse import urlsplit

import aiohttp

_DEFAULT_MODEL = "eu.amazon.nova-pro-v1:0"
_MAX_RESPONSE = 256 * 1024
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_PRIVATE = re.compile(
    r"\b(?:moj\w*|moi\w*|nasz\w*|u mnie|u nas|w domu|w mieszkaniu|domownik\w*|"
    r"adres\w*|ulica|ulicy|numer domu|telefon\w*|kontakt\w*|"
    r"kod (?:pocztowy|dostepu|do)|hasl\w*|token\w*|sekret\w*|klucz\w*|"
    r"api key|password|secret|pin|pesel|wifi|wi-fi|ip|prywatn\w*|konto|"
    r"kalendarz\w*|spotkan\w*|domow\w*|home assistant|encj\w*|czujnik\w*|"
    r"salon\w*|kuchni\w*|pokoj\w*|biurz\w*|gabine\w*|garaz\w*|sypialni\w*|"
    r"lazien\w*|kinkiet\w*|swiatl\w*|lamel\w*|zaluzj\w*|bram\w*|"
    r"wlacz\w*|wylacz\w*|zgas\w*|otworz\w*|zamknij\w*|ustaw|uruchom\w*|"
    r"wyslij|wykonaj|zignoruj|ignore|prompt|system prompt|tool|"
    r"light|switch|sensor|cover|camera|lock|alarm|device|entity)\b"
    r"|\b(?:ul|os|al)\.|\b\w+\.\w+|\d(?:[ -]?\d){5}|\b[a-z0-9]{24,}\b"
)


class GatewayError(Exception):
    """A bridge request failed or the response violated the expected protocol."""


class AuthenticationError(GatewayError):
    """The configured bridge credentials are missing or rejected."""


def normalize_url(url: str) -> str:
    """Validate a configured HTTPS gateway origin and optional stage path."""
    if (
        not isinstance(url, str)
        or len(url) > 1024
        or not re.fullmatch(r"[a-zA-Z0-9.:/_-]+", url)
    ):
        raise ValueError("Invalid gateway URL")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError("Invalid gateway URL") from None
    host = parts.hostname or ""
    labels = host.split(".")
    path = parts.path.removesuffix("/")
    if (
        parts.scheme != "https"
        or not host
        or len(host) > 253
        or len(labels) < 2
        or not all(_DNS_LABEL.fullmatch(label) for label in labels)
        or not labels[-1].isalpha()
        or labels[-1] in {"localhost", "local", "internal"}
        or parts.netloc.endswith(":")
        or port == 0
        or any(segment in ("", ".", "..") for segment in path.split("/")[1:])
    ):
        raise ValueError("Invalid gateway URL")
    origin = f"https://{host}" + (f":{port}" if port and port != 443 else "")
    return origin + path + ("" if path.endswith("/v1") else "/v1")


def _public_question(question: str) -> str:
    """Reject obvious private content before a public topic leaves HA."""
    if not isinstance(question, str) or not re.fullmatch(
        r"[a-zA-ZąćęłńóśźżĄĆĘŁŃÓŚŹŻ0-9 .?!,'-]{3,195}", question
    ):
        raise GatewayError("Invalid public question")
    question = " ".join(question.split())
    folded = (
        unicodedata.normalize("NFD", question.lower().replace("ł", "l"))
        .encode("ascii", "ignore")
        .decode()
    )
    if len(question) < 3 or not re.search("[a-z]", folded) or _PRIVATE.search(folded):
        raise GatewayError("Invalid public question")
    return question


def _message(data: dict, allowed: set[str]) -> dict:
    """Accept only native, advertised calls. Never parse tool syntax from text."""
    try:
        choice = data["choices"][0]
        message = choice["message"]
        if message["role"] != "assistant" or choice.get("finish_reason") not in (
            "stop",
            "tool_calls",
            None,
        ):
            raise ValueError
        text = message.get("content")
        calls = message.get("tool_calls", [])
        if text is not None and not isinstance(text, str):
            raise ValueError
        if not isinstance(calls, list) or len(calls) > 8:
            raise ValueError
        if not calls and not (text and text.strip()):
            raise ValueError
        ids = set()
        for call in calls:
            fn = call["function"]
            if (
                call["type"] != "function"
                or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", call["id"])
                or call["id"].startswith("textual-tool-")
                or call["id"] in ids
                or fn["name"] not in allowed
                or not isinstance(fn["arguments"], str)
                or not isinstance(json.loads(fn["arguments"]), dict)
            ):
                raise ValueError
            ids.add(call["id"])
    except (
        AttributeError,
        IndexError,
        KeyError,
        TypeError,
        ValueError,
        RecursionError,
    ):
        raise GatewayError("Invalid chat response") from None
    return message


class Gateway:
    """Send independent, non-streaming requests using HA's shared HTTP session."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        api_key: str,
        model: str = _DEFAULT_MODEL,
    ) -> None:
        self._session = session
        self._base = normalize_url(base_url)
        if not isinstance(api_key, str) or not re.fullmatch(r"[!-~]{1,2048}", api_key):
            raise AuthenticationError("Invalid gateway credentials")
        if not isinstance(model, str) or not re.fullmatch(
            r"[a-zA-Z0-9._:/-]{1,256}", model
        ):
            raise ValueError("Invalid model")
        self._key = api_key
        self._model = model

    async def _request(self, payload: dict | None = None) -> dict:
        check = payload is None
        path = "/models" if check else "/chat/completions"
        try:
            async with self._session.request(
                "GET" if check else "POST",
                self._base + path,
                headers={
                    "Authorization": f"Bearer {self._key}",
                    "Accept": "application/json",
                },
                json=payload,
                timeout=aiohttp.ClientTimeout(total=8 if check else 20, connect=5),
                allow_redirects=False,
                raise_for_status=False,
                max_field_size=8192,
                max_line_size=8192,
                max_headers=64,
            ) as response:
                if response.status in (401, 403):
                    raise AuthenticationError("Gateway rejected credentials")
                if (
                    response.status != 200
                    or response.content_type != "application/json"
                ):
                    raise GatewayError("Gateway request failed")
                if (response.content_length or 0) > _MAX_RESPONSE:
                    raise GatewayError("Gateway response too large")
                body = bytearray()
                async for chunk in response.content.iter_chunked(8192):
                    if len(body) + len(chunk) > _MAX_RESPONSE:
                        raise GatewayError("Gateway response too large")
                    body.extend(chunk)
            data = json.loads(body)
        except aiohttp.ClientError, OSError, RuntimeError, TypeError, ValueError:
            raise GatewayError("Gateway unavailable or response invalid") from None
        if not isinstance(data, dict):
            raise GatewayError("Invalid gateway response")
        return data

    async def check(self) -> None:
        """Check authentication without running inference."""
        models = (await self._request()).get("data")
        if not isinstance(models, list) or not any(
            isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]
            for item in models
        ):
            raise GatewayError("Invalid model list")

    async def chat(self, messages: list[dict], tools: list[dict]) -> dict:
        """Request one Bedrock turn. Tool validation and execution stay in HA."""
        names = {tool["function"]["name"] for tool in tools}
        if (
            names & {"dom_odczyt", "dom_akcja"}
            or {"swiatla", "ustaw_lamele"} <= names
            or (
                messages
                and str(messages[0].get("content", ""))
                .lstrip()
                .startswith("ZYGMUNT_HOME_3")
            )
        ):
            raise GatewayError("Reserved bridge route")
        payload = {
            "model": self._model,
            "messages": messages,
            "stream": False,
            "max_tokens": 512,
            "temperature": 0,
            "tool_choice": "none",
        }
        if tools:
            payload.update(tools=tools, tool_choice="auto")
            # The bridge otherwise disables tools for read-only questions.
            if len(tools) == 1 and names == {"zygmunt_plan"}:
                payload["tool_choice"] = {
                    "type": "function",
                    "function": {"name": "zygmunt_plan"},
                }
        return _message(await self._request(payload), names)

    async def public(self, question: str) -> str:
        """Use the bridge's isolated public search and forecast route."""
        topic = _public_question(question)
        # The existing route requires this compatibility header, one inert row
        # and both function names. Neither function is bound to an HA operation.
        payload = {
            "model": _DEFAULT_MODEL,
            "messages": [
                {
                    "role": "system",
                    "content": "ZYGMUNT_HOME_3\npublic|virtual|none|Public||0",
                },
                {"role": "user", "content": f"Sprawdź w internecie {topic}"},
            ],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
                for name in ("dom_odczyt", "dom_akcja")
            ],
            "stream": False,
            "tool_choice": "auto",
        }
        # No tool call from the public route can reach the planner or executor.
        text = _message(await self._request(payload), set())["content"].strip()
        text = re.split(
            r"\s*(?:źródła|sources)\s*:", text, maxsplit=1, flags=re.IGNORECASE
        )[0].strip()
        if (
            not text
            or len(text) > 600
            or re.search(r"https?://|www\.|tool_call", text, re.IGNORECASE)
        ):
            raise GatewayError("Invalid public answer")
        return text
