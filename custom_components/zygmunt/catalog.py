"""Build a request-local view of Assist from live HA permissions and states."""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any

from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components.homeassistant.exposed_entities import (
    async_get_entity_settings,
)
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN, HOUSE

_GROUPS = {
    "switch": {"switch", "lights"},
    "light": {"lights"},
    "cover": {"blinds", "gates"},
    **{
        domain: {domain}
        for domain in (
            "binary_sensor",
            "sensor",
            "weather",
            "climate",
            "water_heater",
            "vacuum",
            "media_player",
            "scene",
            "script",
            "calendar",
            "todo",
        )
    },
}
_ACTIONS = {
    "switch": {"wlacz", "wylacz"},
    "lights": {"wlacz", "wylacz", "jasnosc", "barwa_kelwin"},
    "blinds": {"kat", "tilt_pct", "wysokosc", "stop"},
    "gates": {"otworz", "zamknij", "stop"},
    "water_heater": {"temperatura"},
    "climate": {"wlacz", "wylacz", "temperatura", "tryb", "wentylator"},
    "script": {"uruchom"},
    "scene": {"uruchom"},
    "vacuum": {"uruchom", "pauza", "stop", "baza", "znajdz"},
    "media_player": {
        "wlacz",
        "wylacz",
        "pauza",
        "odtwarzaj",
        "stop",
        "glosnosc",
        "wycisz",
        "przywroc_dzwiek",
        "glosniej",
        "ciszej",
        "zrodlo",
        "nastepny",
        "poprzedni",
    },
}
_CODE = re.compile(r"[a-z0-9_]{1,90}")
_NAME = re.compile(r"[\w ().,+/–-]{1,80}")
_UNIT = re.compile(r"[A-Za-z0-9µμ°%²³·Ω/ -]{1,16}")
_STATE = re.compile(r"[\w .:+-]{1,48}")
_NUMERIC = re.compile(r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?")
_ATTRS = {
    "cover": ("current_tilt_position", "current_position"),
    "climate": ("current_temperature", "temperature", "current_humidity", "humidity"),
    "water_heater": ("current_temperature", "temperature"),
    "weather": ("temperature", "humidity", "pressure", "wind_speed"),
    "light": ("brightness", "color_temp_kelvin"),
    "media_player": ("volume_level", "is_volume_muted"),
}
_TEXT_ATTRS = {"media_player": ("source",), "climate": ("hvac_action", "fan_mode")}
_AUTO = "auto_"


def _label(value: Any) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        return ""
    if re.search(r"www\.|\w\.[a-z]{2,}\b|//", value, re.IGNORECASE):
        return ""
    return " ".join(value.split())


def validate_house(raw: dict) -> dict:
    """Validate a local alias/action map. No service names or templates are accepted."""
    if not isinstance(raw, dict) or len(raw) > 1024:
        raise ValueError("Invalid catalog size")
    result = {}
    seen = set()
    for key, row in raw.items():
        if (
            not isinstance(key, str)
            or not _CODE.fullmatch(key)
            or key.startswith(_AUTO)
            or not isinstance(row, dict)
            or set(row) != {"e", "d", "g", "n", "ops", "risk"}
        ):
            raise ValueError("Invalid catalog entry")
        entity_id, domain, group = row["e"], row["d"], row["g"]
        name, ops, risk = _label(row["n"]), row["ops"], row["risk"]
        if (
            not isinstance(domain, str)
            or domain not in _GROUPS
            or not isinstance(group, str)
            or group not in _GROUPS[domain]
            or not isinstance(entity_id, str)
            or not re.fullmatch(r"[a-z_]+\.[a-z0-9_]{1,200}", entity_id)
            or entity_id.split(".", 1)[0] != domain
            or entity_id in seen
            or not name
            or type(risk) is not bool
            or not isinstance(ops, list)
            or len(ops) > 20
            or any(not isinstance(op, str) for op in ops)
            or len(set(ops)) != len(ops)
            or not set(ops)
            <= _ACTIONS.get("switch" if domain == "switch" else group, set())
            or (group in {"gates", "scene", "water_heater"} and ops and not risk)
        ):
            raise ValueError("Invalid catalog mapping")
        seen.add(entity_id)
        result[key] = {**row, "n": name, "ops": list(ops)}
    return result


def _aliases(hass, entry) -> list[str]:
    if entry is None:
        return []
    # Older HA registries stored only literal alias strings. Newer ones also
    # carry a computed-name marker resolved by this public HA helper.
    resolve = getattr(er, "async_get_entity_aliases", None)
    values = (
        resolve(hass, entry)
        if resolve
        else sorted(name for name in entry.aliases if isinstance(name, str))
    )
    return list(dict.fromkeys(name for value in values if (name := _label(value))))[:6]


def _area(hass, entry) -> str:
    if entry is None:
        return ""
    area_id = entry.area_id
    if not area_id and entry.device_id:
        device = dr.async_get(hass).async_get(entry.device_id)
        area_id = device.area_id if device else None
    area = ar.async_get(hass).async_get_area(area_id) if area_id else None
    return _label(area.name) if area else ""


def _unmapped(state: State, entry, aliases: list[str]) -> tuple[str, dict] | None:
    """Automatically discovered objects are always read-only."""
    name = aliases[0] if aliases else _label(state.name)
    if not name or (entry is not None and entry.entity_category is not None):
        return None
    domain = state.domain
    if (
        domain == "sensor"
        and state.state not in ("unknown", "unavailable")
        and not _number(state.state)
    ):
        return None
    group = "lights" if domain == "light" else domain
    # Don't pass internal HA identifiers to the planner for newly exposed devices.
    uid = f"{state.entity_id}:{entry.id if entry else ''}"
    code = _AUTO + hashlib.blake2s(uid.encode(), digest_size=12).hexdigest()
    return code, {
        "d": domain,
        "e": state.entity_id,
        "g": group,
        "n": name,
        "ops": [],
        "risk": False,
    }


def _exposed(hass: HomeAssistant, eid: str) -> bool:
    # The default HA conversation agent initializes exposure at startup. Its
    # async_should_expose helper also *writes* unset defaults. Only read here.
    try:
        settings = async_get_entity_settings(hass, eid)
    except HomeAssistantError:
        return False
    return settings.get("conversation", {}).get("should_expose") is True


async def async_catalog(
    hass: HomeAssistant, context: Context, *, control: bool
) -> dict[str, dict]:
    """Intersect the active user's rights with the live Assist exposure settings."""
    if not context or not context.user_id:
        return {}
    user = await hass.auth.async_get_user(context.user_id)
    if not user or not user.is_active:
        return {}
    permissions = user.permissions
    registry = er.async_get(hass)
    # Validated at config import. Never mutate the shared map for a particular user.
    house = hass.data.get(DOMAIN, {}).get(HOUSE, {})
    mapped = {row["e"]: (key, row) for key, row in house.items()}
    result = {}
    for state in hass.states.async_all():
        eid = state.entity_id
        if (
            state.domain not in _GROUPS
            or not permissions.check_entity(eid, POLICY_READ)
            or not _exposed(hass, eid)
        ):
            continue
        entry = registry.async_get(eid)
        if entry and (entry.disabled_by is not None or entry.platform == "group"):
            continue
        if (
            state.domain in {"switch", "light", "cover", "media_player"}
            and "entity_id" in state.attributes
        ):
            continue
        aliases = _aliases(hass, entry)
        pair = mapped.get(eid) or _unmapped(state, entry, aliases)
        if pair is None:
            continue
        key, row = pair
        if key in result:
            raise ValueError("Ambiguous catalog code")
        # A scene or script can affect entities that weren't individually authorized.
        ops = (
            list(row["ops"])
            if (
                control
                and state.domain not in {"script", "scene"}
                and permissions.check_entity(eid, POLICY_CONTROL)
            )
            else []
        )
        result[key] = {
            **row,
            "ops": ops,
            "area": _area(hass, entry),
            "aliases": [name for name in aliases if name != row["n"]],
        }
    return result


def _number(value: str) -> bool:
    return bool(
        len(value) <= 48 and _NUMERIC.fullmatch(value) and math.isfinite(float(value))
    )


def _reading(key: str, state: State) -> dict:
    attrs = state.attributes
    domain = state.domain
    selected = {}
    for attr in (*_ATTRS.get(domain, ()), "battery_level", "battery"):
        value = attrs.get(attr)
        if attr == "is_volume_muted":
            if type(value) is bool:
                selected[attr] = value
        elif type(value) in (float, int) and -1e15 < value < 1e15:
            selected[attr] = value
    for attr in _TEXT_ATTRS.get(domain, ()):
        if (value := _label(attrs.get(attr))) and len(value) <= 48:
            selected[attr] = value
    unit = attrs.get("unit_of_measurement")
    if not isinstance(unit, str) or not _UNIT.fullmatch(unit):
        unit = ""
    status = state.state
    if (
        not _STATE.fullmatch(status)
        or (
            domain in ("sensor", "todo")
            and status != "unavailable"
            and not _number(status)
        )
        or (
            domain in ("calendar", "script", "binary_sensor", "switch", "light")
            and status not in {"on", "off", "unavailable"}
        )
    ):
        status = "unknown"
    return {"k": key, "s": status, "u": unit, "a": selected}


async def async_read(
    hass: HomeAssistant, context: Context, keys: list[str], catalog: dict
) -> list[dict]:
    """Return fresh states only if every target is still authorized and unambiguous."""
    if (
        not isinstance(keys, list)
        or not 1 <= len(keys) <= 40
        or any(not isinstance(k, str) or k not in catalog for k in keys)
        or len(set(keys)) != len(keys)
    ):
        raise ValueError("Invalid read targets")
    current = await async_catalog(hass, context, control=False)
    rows = []
    for key in keys:
        row = current.get(key)
        if not row or any(
            row[field] != catalog[key].get(field)
            for field in ("e", "d", "g", "n", "risk")
        ):
            raise ValueError("Target changed or no longer available")
        state = hass.states.get(row["e"])
        if state is None:
            raise ValueError("Missing state")
        rows.append(_reading(key, state))
    return rows
