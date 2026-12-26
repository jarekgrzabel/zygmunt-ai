"""Smoke-test the real HA loader and Assist lifecycle in an offline instance."""

import json
import re
import socket
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant import auth, bootstrap, config_entries, loader, setup
from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.components import conversation
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import Context, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components import zygmunt
from custom_components.zygmunt import config_flow
from custom_components.zygmunt.const import CONTROL, DOMAIN
from custom_components.zygmunt.gateway import Gateway


@pytest.mark.asyncio
async def test_offline_config_flow_conversation_and_unload(tmp_path, monkeypatch):
    """Run config flow, a local clock turn and unload without a real gateway."""

    def offline(*args, **kwargs):
        pytest.fail("The isolated HA smoke test attempted a network connection")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    monkeypatch.setattr(socket, "getaddrinfo", offline)
    # HA's full HTTP helper bootstraps network and mDNS. Only the bridge
    # connection check needs a session, and no transport should be used here.
    session = Mock()
    session.request.side_effect = offline
    for module in (zygmunt, config_flow):
        monkeypatch.setattr(module, "async_get_clientsession", lambda hass: session)
    check = AsyncMock()
    monkeypatch.setattr(Gateway, "check", check)
    hass = HomeAssistant(str(tmp_path))
    try:
        loader.async_setup(hass)
        hass.config.skip_pip = True
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        assert DOMAIN in await loader.async_get_custom_components(hass)
        assert await bootstrap.async_load_base_functionality(hass)
        hass.auth = await auth.auth_manager_from_config(hass, [], [])
        user = await hass.auth.async_create_user(
            "Test", group_ids=[GROUP_ID_USER], local_only=True
        )
        # Conversation and file_upload register HTTP views. Avoid opening a port.
        hass.http = Mock()
        hass.config.components.add("http")
        assert await setup.async_setup_component(hass, "homeassistant", {})
        assert await setup.async_setup_component(hass, "conversation", {})
        previous = set(hass.states.async_entity_ids("conversation"))
        default = conversation.async_get_agent(hass)
        start = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert start["type"] is FlowResultType.FORM
        finish = await hass.config_entries.flow.async_configure(
            start["flow_id"],
            {CONF_URL: "https://gateway.invalid/v1", CONF_API_KEY: "synthetic"},
        )
        assert finish["type"] is FlowResultType.CREATE_ENTRY, finish.get("errors")
        entry = finish["result"]
        await hass.async_block_till_done()
        assert entry.state is config_entries.ConfigEntryState.LOADED
        assert entry.data[CONTROL] is False
        assert isinstance(entry.runtime_data, Gateway)
        (entity_id,) = set(hass.states.async_entity_ids("conversation")) - previous
        agent = conversation.async_get_agent(hass, entity_id)
        assert isinstance(agent, conversation.ConversationEntity)
        assert (
            not agent.supported_features
            & conversation.ConversationEntityFeature.CONTROL
        )
        assert "pl" in agent.supported_languages
        thread = None
        for _ in range(2):
            result = await conversation.async_converse(
                hass,
                "Która godzina?",
                thread,
                Context(user_id=user.id),
                language="pl",
                agent_id=entity_id,
            )
            assert result.conversation_id
            if thread is not None:
                assert result.conversation_id == thread
            thread = result.conversation_id
            assert re.search(
                r"\b\d{1,2}:\d{2}\b", result.response.speech["plain"]["speech"]
            )
        # A synthetic light uses real HA exposure settings and user permissions.
        target = "light.test_bulb"
        hass.states.async_set(target, "on", {"friendly_name": "Testowa żarówka"})
        async_expose_entity(hass, "conversation", target, True)

        async def fake_chat(messages, tools, *, force=False):
            context = json.loads(messages[0]["content"].split("\n")[-1])
            key = next(
                x[0]
                for x in context["catalog_key_name_area_aliases_group_ops"]
                if x[1] == "Testowa żarówka"
            )
            return {
                "tool_calls": [
                    {
                        "function": {
                            "name": "zygmunt_plan",
                            "arguments": json.dumps({"kind": "read", "keys": [key]}),
                        }
                    }
                ]
            }

        monkeypatch.setattr(entry.runtime_data, "chat", fake_chat)

        async def ask(text):
            answer = await conversation.async_converse(
                hass,
                text,
                thread,
                Context(user_id=user.id),
                language="pl",
                agent_id=entity_id,
            )
            return answer.response.speech["plain"]["speech"]

        assert "włączone" in await ask("Czy świeci testowa żarówka?")
        hass.states.async_set(target, "off", {"friendly_name": "Testowa żarówka"})
        assert "wyłączone" in await ask("Sprawdź ponownie")
        async_expose_entity(hass, "conversation", target, False)
        assert "Testowa żarówka" not in await ask("Sprawdź ponownie")
        # A reload should replace the agent without creating a second entity,
        # changing the default agent, or checking the bridge again at startup.
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is config_entries.ConfigEntryState.LOADED
        assert set(hass.states.async_entity_ids("conversation")) == previous | {
            entity_id
        }
        fresh = conversation.async_get_agent(hass, entity_id)
        assert isinstance(fresh, conversation.ConversationEntity) and fresh is not agent
        assert conversation.async_get_agent(hass) is default
        check.assert_awaited_once()
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert DOMAIN not in hass.data
        assert conversation.async_get_agent(hass, entity_id) is None
        assert previous <= set(hass.states.async_entity_ids("conversation"))
        await hass.config_entries.async_remove(entry.entry_id)
        assert not hass.config_entries.async_entries(DOMAIN)
        assert conversation.async_get_agent(hass) is default
    finally:
        await hass.async_stop(force=True)
