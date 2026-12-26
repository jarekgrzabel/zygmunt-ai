"""Install a separate Assist conversation agent without changing any pipeline."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_URL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .catalog import validate_house
from .const import DOMAIN, HOUSE
from .gateway import Gateway, GatewayError

PLATFORMS = [Platform.CONVERSATION]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """No connection or device actions at boot. An unavailable bridge is transient."""
    try:
        house = validate_house(entry.data.get(HOUSE, {}))
        gateway = Gateway(
            async_get_clientsession(hass),
            entry.data[CONF_URL],
            entry.data[CONF_API_KEY],
        )
    except ValueError, KeyError, TypeError, GatewayError:
        raise ConfigEntryError("Invalid Zygmunt AI setup") from None
    if DOMAIN in hass.data:
        raise ConfigEntryError("Only one Zygmunt AI entry is supported")
    hass.data[DOMAIN] = {HOUSE: house}
    entry.runtime_data = gateway
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        hass.data.pop(DOMAIN, None)
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Drop all session state with the entity."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data.pop(DOMAIN, None)
    return unloaded
