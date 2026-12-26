"""Restricted, single-attempt execution of locally authorized HA actions."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from math import isfinite

from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.components.cover import CoverEntityFeature
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.components.vacuum import VacuumEntityFeature
from homeassistant.components.water_heater import WaterHeaterEntityFeature
from homeassistant.core import Context, HomeAssistant

from . import catalog as devices


class ActionUncertain(Exception):
    """At least one service call may have run. Never replay the command."""


# HA service and required supported_features flag. The catalog can narrow
# this policy but cannot provide arbitrary service names or service arguments.
# Scripts and scenes can fan out to unexposed entities, so are read-only.
_POWER = {"wlacz": ("turn_on", 0), "wylacz": ("turn_off", 0)}
_SERVICES = {
    "switch": _POWER,
    "light": {**_POWER, "jasnosc": ("turn_on", 0), "barwa_kelwin": ("turn_on", 0)},
    "cover": {
        "otworz": ("open_cover", CoverEntityFeature.OPEN),
        "zamknij": ("close_cover", CoverEntityFeature.CLOSE),
        "wysokosc": ("set_cover_position", CoverEntityFeature.SET_POSITION),
        "stop": ("stop_cover", CoverEntityFeature.STOP),
        "kat": ("set_cover_tilt_position", CoverEntityFeature.SET_TILT_POSITION),
        "tilt_pct": ("set_cover_tilt_position", CoverEntityFeature.SET_TILT_POSITION),
    },
    "climate": {
        "wlacz": ("turn_on", ClimateEntityFeature.TURN_ON),
        "wylacz": ("turn_off", ClimateEntityFeature.TURN_OFF),
        "temperatura": ("set_temperature", ClimateEntityFeature.TARGET_TEMPERATURE),
        "tryb": ("set_hvac_mode", 0),
        "wentylator": ("set_fan_mode", ClimateEntityFeature.FAN_MODE),
    },
    "water_heater": {
        "temperatura": ("set_temperature", WaterHeaterEntityFeature.TARGET_TEMPERATURE)
    },
    "vacuum": {
        "uruchom": ("start", VacuumEntityFeature.START),
        "pauza": ("pause", VacuumEntityFeature.PAUSE),
        "stop": ("stop", VacuumEntityFeature.STOP),
        "baza": ("return_to_base", VacuumEntityFeature.RETURN_HOME),
        "znajdz": ("locate", VacuumEntityFeature.LOCATE),
    },
    "media_player": {
        "wlacz": ("turn_on", MediaPlayerEntityFeature.TURN_ON),
        "wylacz": ("turn_off", MediaPlayerEntityFeature.TURN_OFF),
        "pauza": ("media_pause", MediaPlayerEntityFeature.PAUSE),
        "odtwarzaj": ("media_play", MediaPlayerEntityFeature.PLAY),
        "stop": ("media_stop", MediaPlayerEntityFeature.STOP),
        "glosnosc": ("volume_set", MediaPlayerEntityFeature.VOLUME_SET),
        "wycisz": ("volume_mute", MediaPlayerEntityFeature.VOLUME_MUTE),
        "przywroc_dzwiek": ("volume_mute", MediaPlayerEntityFeature.VOLUME_MUTE),
        "glosniej": ("volume_up", MediaPlayerEntityFeature.VOLUME_STEP),
        "ciszej": ("volume_down", MediaPlayerEntityFeature.VOLUME_STEP),
        "zrodlo": ("select_source", MediaPlayerEntityFeature.SELECT_SOURCE),
        "nastepny": ("media_next_track", MediaPlayerEntityFeature.NEXT_TRACK),
        "poprzedni": ("media_previous_track", MediaPlayerEntityFeature.PREVIOUS_TRACK),
    },
}
_LIMITS = {
    "kat": (0, 90),
    "wysokosc": (0, 100),
    "tilt_pct": (0, 100),
    "jasnosc": (0, 100),
    "glosnosc": (0, 100),
    "barwa_kelwin": (1000, 15000),
    "temperatura": (0, 90),
}
_OPTIONS = {
    "tryb": ("hvac_modes", "hvac_mode"),
    "wentylator": ("fan_modes", "fan_mode"),
    "zrodlo": ("source_list", "source"),
}
_GATE_STATES = {
    "otworz": {"closed"},
    "zamknij": {"open"},
    "stop": {"opening", "closing"},
}
_DIMMABLE = {"brightness", "color_temp", "hs", "xy", "rgb", "rgbw", "rgbww", "white"}
_TIMEOUT = 8.0


def _validate(args: dict) -> tuple[list[str], str]:
    """Require one unambiguous operation and exactly its expected parameters."""
    if not isinstance(args, dict) or not args:
        raise ValueError
    keys, op = args.get("cele"), args.get("akcja")
    if (
        not isinstance(keys, list)
        or not 1 <= len(keys) <= 40
        or not all(isinstance(k, str) and k for k in keys)
        or len(set(keys)) != len(keys)
        or args.get("wiele") is not (len(keys) > 1)
        or not isinstance(op, str)
    ):
        raise ValueError
    fields = {"cele", "akcja", "wiele"}
    if op in _LIMITS:
        fields.add("wartosc")
        value = args.get("wartosc")
        lo, hi = _LIMITS[op]
        if type(value) is not int and not (
            op == "temperatura" and type(value) is float
        ):
            raise ValueError
        if not lo <= value <= hi:
            raise ValueError
    elif op in _OPTIONS:
        fields.add("opcja")
        option = args.get("opcja")
        if (
            not isinstance(option, str)
            or not re.fullmatch(r"[\w .()+/-]{1,45}", option)
            or not option.strip()
        ):
            raise ValueError
    if set(args) != fields:
        raise ValueError
    return keys.copy(), op


def _parameters(op: str, args: dict, attrs: dict) -> dict:
    """Build only allowlisted service data after checking live capabilities."""
    value = args.get("wartosc")
    if op in _OPTIONS:
        choices_key, field = _OPTIONS[op]
        choices = attrs.get(choices_key)
        if not isinstance(choices, (list, tuple)) or args["opcja"] not in choices:
            raise ValueError
        return {field: args["opcja"]}
    if op in ("kat", "tilt_pct"):
        return {"tilt_position": round(value * 100 / 90) if op == "kat" else value}
    if op == "wysokosc":
        return {"position": value}
    if op == "glosnosc":
        return {"volume_level": value / 100}
    if op in ("wycisz", "przywroc_dzwiek"):
        return {"is_volume_muted": op == "wycisz"}
    if op in ("jasnosc", "barwa_kelwin"):
        modes = attrs.get("supported_color_modes")
        if not isinstance(modes, (list, tuple, set, frozenset)):
            raise ValueError
        if op == "jasnosc":
            if not any(mode in modes for mode in _DIMMABLE):
                raise ValueError
            return {"brightness_pct": value}
        if "color_temp" not in modes:
            raise ValueError
    if op in ("temperatura", "barwa_kelwin"):
        field = "temperature" if op == "temperatura" else "color_temp_kelvin"
        attr = "temp" if op == "temperatura" else field
        lo, hi = attrs.get(f"min_{attr}"), attrs.get(f"max_{attr}")
        if not all(type(v) in (float, int) and isfinite(v) for v in (lo, hi)):
            raise ValueError
        if not lo <= value <= hi:
            raise ValueError
        return {field: value}
    return {}


def _prepare(
    hass: HomeAssistant, row: dict, args: dict, op: str, confirmed: bool
) -> tuple[str, str, dict]:
    """Translate a catalog entry into exactly one service call."""
    domain, entity, group = row["d"], row["e"], row["g"]
    if (
        op not in _SERVICES.get(domain, {})
        or not re.fullmatch(rf"{domain}\.[a-z0-9_]+", entity)
        or not isinstance(row["ops"], (list, tuple))
        or op not in row["ops"]
        or type(row["risk"]) is not bool
    ):
        raise ValueError
    gate = domain == "cover" and group == "gates"
    if (row["risk"] or gate or domain == "water_heater") and (
        confirmed is not True or args["wiele"]
    ):
        raise ValueError
    if args["wiele"] and not (
        (group == "lights" and domain in ("light", "switch"))
        or (group == "blinds" and domain == "cover")
    ):
        raise ValueError
    state = hass.states.get(entity)
    if state is None or state.state in ("unavailable", "unknown"):
        raise ValueError
    attrs = state.attributes
    if domain in ("light", "switch", "cover", "media_player") and "entity_id" in attrs:
        raise ValueError
    if gate:
        if state.state not in _GATE_STATES.get(op, ()):
            raise ValueError
    elif domain == "cover" and (
        group != "blinds"
        or attrs.get("device_class") in ("gate", "garage", "door")
        or op not in ("kat", "tilt_pct", "wysokosc", "stop")
    ):
        raise ValueError
    service, bit = _SERVICES[domain][op]
    features = attrs.get("supported_features", 0)
    if bit and (
        not isinstance(features, int)
        or isinstance(features, bool)
        or features <= 0
        or not features & bit
    ):
        raise ValueError
    if not hass.services.has_service(domain, service):
        raise ValueError
    return domain, service, {"entity_id": entity, **_parameters(op, args, attrs)}


async def async_execute(
    hass: HomeAssistant,
    context: Context,
    args: dict,
    catalog: dict,
    *,
    confirmed: bool = False,
    still_active: Callable[[], bool] | None = None,
) -> list[dict]:
    """Preflight every target, send once per entity and return fresh states.

    The caller owns confirmation and consumes it before dispatch. HA services
    are not transactional. Once a send has started, any failure is uncertain.
    """
    keys, op = _validate(args)
    args = args.copy()
    sent = False
    try:
        async with asyncio.timeout(_TIMEOUT):
            current = await devices.async_catalog(hass, context, control=True)
            if any(k not in current or current[k] != catalog.get(k) for k in keys):
                raise ValueError
            if len({current[k]["e"] for k in keys}) != len(keys):
                raise ValueError
            if len({current[k]["g"] for k in keys}) != 1:
                raise ValueError
            for key in keys:
                _prepare(hass, current[key], args, op, confirmed)
            for key in keys:
                # Check again after each await. Rights, availability, device
                # mappings or supported operations may have changed mid-batch.
                if sent:
                    current = await devices.async_catalog(hass, context, control=True)
                    if key not in current or current[key] != catalog.get(key):
                        raise ValueError
                domain, service, data = _prepare(
                    hass, current[key], args, op, confirmed
                )
                if still_active is not None and not still_active():
                    raise ValueError
                sent = True
                await hass.services.async_call(
                    domain, service, service_data=data, blocking=True, context=context
                )
            # Allow physical relays a short time to report their actual states.
            if op in _POWER and all(
                catalog[k]["d"] in ("light", "switch") for k in keys
            ):
                desired = "on" if op == "wlacz" else "off"
                for _ in range(12):
                    if all(
                        hass.states.is_state(catalog[k]["e"], desired) for k in keys
                    ):
                        break
                    await asyncio.sleep(0.1)
            return await devices.async_read(hass, context, keys, catalog)
    except Exception as exc:
        if sent:
            raise ActionUncertain from exc
        raise ValueError from exc
