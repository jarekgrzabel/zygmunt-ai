"""Exercise HA's config-flow steps with synthetic entries and an offline bridge."""

import asyncio
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.data_entry_flow import AbortFlow, FlowResultType

from custom_components.zygmunt import config_flow as cf
from custom_components.zygmunt.const import (
    CLEAR,
    CONTROL,
    COPY,
    DOMAIN,
    HOUSE,
    POLICY_FILE,
    WEATHER_CITY,
)

pytestmark = pytest.mark.asyncio

URL = "https://gateway.example.org/v1"
AWS_URL = "https://example.execute-api.eu-central-1.amazonaws.com/test"
KEY = "test-token"
UPLOAD = "12345678123456781234567812345678"
POLICY = {
    "test_lamp": {
        "e": "switch.test_lamp",
        "d": "switch",
        "g": "lights",
        "n": "Lamp",
        "risk": False,
        "ops": ["wlacz", "wylacz"],
    },
}


def bridge(url=AWS_URL):
    return SimpleNamespace(
        domain="extended_openai_conversation",
        title="Example",
        options={},
        disabled_by=None,
        data={"base_url": url, CONF_API_KEY: KEY},
    )


@pytest.fixture
def setup(monkeypatch, tmp_path):
    flow = cf.ZygmuntConfigFlow()
    flow.flow_id = "flow"
    flow.handler = DOMAIN
    flow.context = {"source": "user"}
    entries = Mock()
    entries.async_entries.return_value = []
    entries.async_entry_for_domain_unique_id.return_value = None
    entries.flow.async_progress_by_handler.return_value = []
    flow.hass = SimpleNamespace(
        config_entries=entries, async_add_executor_job=asyncio.to_thread
    )
    session = object()
    monkeypatch.setattr(cf, "async_get_clientsession", lambda hass: session)
    check = AsyncMock()
    monkeypatch.setattr(cf.Gateway, "check", check)
    gateway = Mock(wraps=cf.Gateway)
    monkeypatch.setattr(cf, "Gateway", gateway)
    path = tmp_path / "policy.json"
    monkeypatch.setattr(
        cf, "process_uploaded_file", lambda hass, file_id: nullcontext(path)
    )

    def edit(policy=None, control=False):
        data = {CONF_URL: URL, CONF_API_KEY: KEY, HOUSE: policy or {}, CONTROL: control}
        entry = SimpleNamespace(entry_id="previous", data=data, update_listeners=[])
        flow.context = {"source": "reconfigure", "entry_id": entry.entry_id}
        entries.async_get_known_entry.return_value = entry
        return entry

    return SimpleNamespace(
        flow=flow,
        entries=entries,
        gateway=gateway,
        check=check,
        path=path,
        edit=edit,
        session=session,
    )


async def test_user_offers_read_only_and_is_single_instance(setup):
    form = await setup.flow.async_step_user()
    assert form["type"] == FlowResultType.FORM
    assert CONTROL not in form["data_schema"].schema
    setup.entries.async_entries.return_value = [SimpleNamespace(entry_id="another")]
    with pytest.raises(AbortFlow) as exc:
        await setup.flow.async_step_user()
    assert exc.value.reason == "already_configured"
    setup.gateway.assert_not_called()


@pytest.mark.parametrize(
    ("values", "error"),
    [
        ({}, "invalid_url"),
        ({CONF_URL: URL}, "invalid_auth"),
        ({CONF_API_KEY: KEY}, "invalid_url"),
        ({CONF_URL: "http://example.org", CONF_API_KEY: KEY}, "invalid_url"),
        ({COPY: "selected", CONF_URL: URL}, "cannot_copy"),
        ({COPY: "selected", CONF_API_KEY: KEY}, "cannot_copy"),
    ],
)
async def test_incomplete_or_conflicting_input_never_connects(setup, values, error):
    form = await setup.flow.async_step_user(values)
    assert form["errors"] == {"base": error}
    setup.gateway.assert_not_called()


async def test_manual_setup_with_synthetic_policy_cannot_enable_control(setup):
    setup.path.write_text(json.dumps(POLICY))
    result = await setup.flow.async_step_user(
        {
            CONF_URL: URL + "/",
            CONF_API_KEY: KEY,
            POLICY_FILE: UPLOAD,
            CONTROL: True,
        }
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert setup.flow.unique_id == DOMAIN
    assert result["data"] == {
        CONF_URL: URL,
        CONF_API_KEY: KEY,
        HOUSE: POLICY,
        CONTROL: False,
    }
    setup.gateway.assert_called_once_with(setup.session, URL, KEY)
    setup.check.assert_awaited_once()


async def test_default_weather_city_is_optional_and_normalized(setup):
    form = await setup.flow.async_step_user()
    schema = form["data_schema"]
    assert WEATHER_CITY in schema.schema
    assert WEATHER_CITY not in schema({})
    result = await setup.flow.async_step_user(
        schema({CONF_URL: URL, CONF_API_KEY: KEY, WEATHER_CITY: "  Bielsko-Biała  "})
    )
    assert result["data"][WEATHER_CITY] == "Bielsko-Biała"
    assert result["data"][CONTROL] is False


@pytest.mark.parametrize(
    "city",
    [None, 42, "50-001", "Fikcyjna 42", "https://example.org", "A" * 61],
)
async def test_reject_invalid_weather_city_locally(setup, city):
    entry = setup.edit(POLICY, control=True)
    result = await setup.flow.async_step_reconfigure({WEATHER_CITY: city})
    assert result["errors"] == {WEATHER_CITY: "invalid_city"}
    assert entry.data[CONTROL] is True
    setup.gateway.assert_not_called()
    setup.entries.async_update_entry.assert_not_called()


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({}, "Łódź"),
        ({WEATHER_CITY: " Nowy Sącz "}, "Nowy Sącz"),
        ({WEATHER_CITY: ""}, None),
        ({WEATHER_CITY: "  "}, None),
    ],
)
async def test_reconfigure_weather_preserves_policy_control_and_connection(
    setup, changes, expected
):
    entry = setup.edit(POLICY, control=True)
    entry.data[WEATHER_CITY] = "Łódź"
    form = await setup.flow.async_step_reconfigure()
    assert form["data_schema"]({})[WEATHER_CITY] == "Łódź"
    result = await setup.flow.async_step_reconfigure(form["data_schema"](changes))
    assert result["reason"] == "reconfigure_successful"
    data = setup.entries.async_update_entry.call_args.kwargs["data"]
    assert data.get(WEATHER_CITY) == expected
    assert data[CONTROL] is True
    assert data[HOUSE] == POLICY
    assert data[CONF_URL] == URL
    assert data[CONF_API_KEY] == KEY


@pytest.mark.parametrize(
    "body",
    [
        b"not-json",
        (b'{"test_lamp":{},' + json.dumps(POLICY).encode()[1:]),
        b'{"a":{"e":"light.fake"}}',
        b" " * (256 * 1024) + b"{}",
    ],
)
async def test_invalid_upload_never_changes_entry(setup, body):
    entry = setup.edit(POLICY)
    setup.path.write_bytes(body)
    result = await setup.flow.async_step_reconfigure({POLICY_FILE: UPLOAD})
    assert result["errors"] == {"base": "invalid_policy"}
    assert entry.data[HOUSE] == POLICY
    setup.entries.async_update_entry.assert_not_called()


async def test_only_selected_connection_is_used(setup):
    sources = {"first": bridge(), "selected": bridge(AWS_URL + "-second")}
    sources["first"].data[CONF_API_KEY] = "different"
    setup.entries.async_get_entry.side_effect = sources.get
    form = await setup.flow.async_step_user()
    assert form["data_schema"]({COPY: "selected"}) == {COPY: "selected"}
    result = await setup.flow.async_step_user({COPY: "selected"})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_URL: AWS_URL + "-second/v1",
        CONF_API_KEY: KEY,
        CONTROL: False,
        HOUSE: {},
    }
    setup.entries.async_get_entry.assert_called_once_with("selected")
    setup.gateway.assert_called_once_with(setup.session, AWS_URL + "-second/v1", KEY)
    setup.entries.async_update_entry.assert_not_called()


@pytest.mark.parametrize(
    "found",
    [
        None,
        bridge(AWS_URL.replace(".com/", ".com.example.org/")),
        bridge("https://other.example.org/v1"),
        bridge("http://insecure.example.org/v1"),
        bridge(None),
        bridge("https://user@other.example.org/v1"),
    ],
)
async def test_unrecognized_connection_cannot_be_copied(setup, found):
    setup.entries.async_get_entry.return_value = found
    result = await setup.flow.async_step_user({COPY: "selected"})
    assert result["errors"] == {"base": "cannot_copy"}
    setup.gateway.assert_not_called()


@pytest.mark.parametrize("field,value", [("domain", "other"), ("disabled_by", "user")])
async def test_wrong_entry_cannot_be_copied(setup, field, value):
    item = bridge()
    setattr(item, field, value)
    setup.entries.async_get_entry.return_value = item
    result = await setup.flow.async_step_user({COPY: "selected"})
    assert result["errors"] == {"base": "cannot_copy"}
    setup.gateway.assert_not_called()


async def test_custom_domain_stays_paired_with_its_own_key(setup):
    item = bridge(URL)
    item.title = "Bedrock demo"
    item.options = {"chat_model": "eu.amazon.nova-pro-v1:0"}
    setup.entries.async_get_entry.return_value = item
    result = await setup.flow.async_step_user({COPY: "selected"})
    assert result["data"][CONF_URL] == URL
    setup.gateway.assert_called_once_with(setup.session, URL, KEY)


async def test_reject_legacy_boolean_without_selecting_any_entry(setup):
    result = await setup.flow.async_step_user({COPY: True})
    assert result["errors"] == {"base": "cannot_copy"}
    setup.entries.async_get_entry.assert_not_called()
    setup.gateway.assert_not_called()


@pytest.mark.parametrize(
    "url",
    [
        "https://different.example.org/v1",
        URL.replace("org/", "org:444/"),
        URL.replace("/v1", "/other/v1"),
    ],
)
async def test_reconfigure_never_forwards_previous_key_to_a_different_endpoint(
    setup, url
):
    setup.edit(POLICY)
    form = await setup.flow.async_step_reconfigure({CONF_URL: url, CONF_API_KEY: " "})
    assert form["errors"] == {"base": "invalid_auth"}
    setup.gateway.assert_not_called()
    setup.entries.async_update_entry.assert_not_called()


async def test_reconfigure_keeps_key_and_policy_on_same_endpoint(setup):
    entry = setup.edit(POLICY)
    form = await setup.flow.async_step_reconfigure()
    assert form["step_id"] == "reconfigure"
    assert CONTROL in form["data_schema"].schema
    assert KEY not in str(form["data_schema"])
    result = await setup.flow.async_step_reconfigure({CONTROL: True})
    assert result["reason"] == "reconfigure_successful"
    setup.gateway.assert_called_once_with(setup.session, URL, KEY)
    update = setup.entries.async_update_entry.call_args.kwargs
    assert update["entry"] is entry
    assert update["data"] == {**entry.data, CONTROL: True}
    setup.entries.async_schedule_reload.assert_called_once_with(entry.entry_id)


async def test_change_gateway_with_new_key_and_remove_policy(setup):
    setup.edit(POLICY, control=True)
    result = await setup.flow.async_step_reconfigure(
        {
            CONF_URL: "https://second.example.org",
            CONF_API_KEY: "replacement",
            CONTROL: False,
            CLEAR: True,
        }
    )
    assert result["reason"] == "reconfigure_successful"
    setup.gateway.assert_called_once_with(
        setup.session, "https://second.example.org/v1", "replacement"
    )
    update = setup.entries.async_update_entry.call_args.kwargs
    assert update["data"][HOUSE] == {}
    assert update["data"][CONTROL] is False


@pytest.mark.parametrize(
    ("values", "error"),
    [
        ({CONTROL: True}, "policy_required"),
        ({CLEAR: True, POLICY_FILE: UPLOAD}, "invalid_policy"),
    ],
)
async def test_no_write_access_without_policy(setup, values, error):
    setup.edit()
    result = await setup.flow.async_step_reconfigure(values)
    assert result["errors"] == {"base": error}
    setup.entries.async_update_entry.assert_not_called()


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (cf.AuthenticationError(KEY), "invalid_auth"),
        (cf.GatewayError(KEY), "cannot_connect"),
    ],
)
async def test_connection_errors_do_not_echo_keys(setup, failure, error):
    setup.check.side_effect = failure
    result = await setup.flow.async_step_user({CONF_URL: URL, CONF_API_KEY: KEY})
    assert result["errors"] == {"base": error}
    assert KEY not in str(result)
