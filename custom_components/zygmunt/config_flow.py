"""Configure a private bridge and optional device policy through the HA UI."""

import json
import re
from urllib.parse import urlsplit

import probatio as vol
from homeassistant.components.file_upload import process_uploaded_file
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .catalog import validate_house
from .const import CLEAR, CONTROL, COPY, DOMAIN, HOUSE, NAME, POLICY_FILE, WEATHER_CITY
from .gateway import AuthenticationError, Gateway, GatewayError, normalize_url
from .weather import validate_city

_MAX_FILE = 256 * 1024


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate policy key")
    return result


def _read_file(hass, upload):
    with process_uploaded_file(hass, upload) as path:
        with path.open("rb") as stream:
            raw = stream.read(_MAX_FILE + 1)
        if len(raw) > _MAX_FILE:
            raise ValueError("Policy too large")
        return validate_house(json.loads(raw, object_pairs_hook=_unique_pairs))


_SOURCE = "extended_openai_conversation"


def _import_connection(hass, entry_id):
    """Resolve just the selected entry. A key must stay paired with its own URL."""
    if not isinstance(entry_id, str) or not entry_id:
        raise ValueError("Select a connection")
    entry = hass.config_entries.async_get_entry(entry_id)
    if not entry or entry.domain != _SOURCE or entry.disabled_by is not None:
        raise ValueError("Invalid source entry")
    raw = entry.data.get("base_url")
    url = normalize_url(raw.strip() if isinstance(raw, str) else "")
    host = urlsplit(url).hostname or ""
    aws = re.fullmatch(
        r"[a-z0-9-]+\.(?:execute-api|lambda-url)\.[a-z0-9-]+\.(?:amazonaws\.com|on\.aws)",
        host,
    )
    # A custom HTTPS domain is accepted only from a named Bedrock entry
    # already using Amazon Nova. Do not copy generic providers' credentials.
    model = entry.options.get("chat_model", "")
    custom = (
        "bedrock" in entry.title.casefold()
        and isinstance(model, str)
        and re.fullmatch(r"(?:[a-z]+\.)?amazon\.nova-[\w.:-]+", model)
        and not host.endswith((".amazonaws.com", ".on.aws"))
    )
    if not (aws or custom) or not entry.data.get(CONF_API_KEY):
        raise ValueError("Unsupported source")
    return url, entry.data[CONF_API_KEY]


def _schema(existing):
    city = (existing or {}).get(WEATHER_CITY, vol.UNDEFINED)
    fields = {
        vol.Optional(COPY): selector.ConfigEntrySelector(
            selector.ConfigEntrySelectorConfig(integration=_SOURCE)
        ),
        vol.Optional(CONF_URL): selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.URL)
        ),
        vol.Optional(CONF_API_KEY): selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
        ),
        vol.Optional(WEATHER_CITY, default=city): selector.TextSelector(
            selector.TextSelectorConfig(autocomplete="off")
        ),
        vol.Optional(POLICY_FILE): selector.FileSelector(
            selector.FileSelectorConfig(accept=".json,application/json")
        ),
    }
    if existing is not None:
        fields[vol.Optional(CLEAR, default=False)] = bool
        fields[vol.Required(CONTROL, default=existing.get(CONTROL, False))] = bool
    return vol.Schema(fields)


class ZygmuntConfigFlow(ConfigFlow, domain=DOMAIN):
    """A read-only first run. Enabling writes requires deliberate reconfiguration."""

    VERSION = 1

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        self._async_abort_entries_match()
        return await self._form("user", user_input)

    async def async_step_reconfigure(self, user_input=None) -> ConfigFlowResult:
        return await self._form(
            "reconfigure", user_input, self._get_reconfigure_entry()
        )

    async def _form(self, step, values, entry=None):
        previous = entry.data if entry is not None else {}
        errors = {}
        if values is not None:
            code = "invalid_city"
            try:
                city = values.get(WEATHER_CITY, previous.get(WEATHER_CITY, ""))
                if not isinstance(city, str):
                    raise ValueError
                city = validate_city(city) if city.strip() else ""
                code = "invalid_url"
                raw_url = values.get(CONF_URL, "").strip()
                key = values.get(CONF_API_KEY, "").strip()
                if values.get(COPY):
                    code = "cannot_copy"
                    if raw_url or key:
                        raise ValueError
                    url, key = _import_connection(self.hass, values[COPY])
                else:
                    url = normalize_url(raw_url or previous.get(CONF_URL, ""))
                    if not key:
                        code = "invalid_auth"
                        if url != previous.get(CONF_URL):
                            raise ValueError
                        key = previous[CONF_API_KEY]
                code = "invalid_auth"
                gateway = Gateway(async_get_clientsession(self.hass), url, key)
                await gateway.check()
                code = "invalid_policy"
                house = previous.get(HOUSE, {})
                if values.get(CLEAR):
                    if values.get(POLICY_FILE):
                        raise ValueError
                    house = {}
                if upload := values.get(POLICY_FILE):
                    house = await self.hass.async_add_executor_job(
                        _read_file, self.hass, upload
                    )
                control = entry is not None and values.get(CONTROL) is True
                if control and not house:
                    code = "policy_required"
                    raise ValueError
                data = {
                    CONF_URL: url,
                    CONF_API_KEY: key,
                    HOUSE: house,
                    CONTROL: control,
                }
                if city:
                    data[WEATHER_CITY] = city
            except AuthenticationError:
                errors["base"] = "invalid_auth"
            except GatewayError:
                errors["base"] = "cannot_connect"
            except ValueError, KeyError, TypeError, OSError, RecursionError:
                errors[WEATHER_CITY if code == "invalid_city" else "base"] = code
            else:
                if entry is not None:
                    return self.async_update_reload_and_abort(entry, data=data)
                await self.async_set_unique_id(DOMAIN)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=NAME, data=data)
        return self.async_show_form(
            step_id=step,
            data_schema=_schema(previous if entry is not None else None),
            errors=errors,
        )
