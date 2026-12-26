"""Exercise the local executor with synthetic states and an in-memory service bus."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest
from homeassistant.core import Context, State

from custom_components.zygmunt import actions

pytestmark = pytest.mark.asyncio


def _row(entity, group, *ops, risk=False):
    domain, name = entity.split(".")
    return {
        "e": entity,
        "d": domain,
        "g": group,
        "n": name,
        "risk": risk,
        "ops": list(ops),
    }


def _args(keys, op, **extra):
    return {"cele": keys, "akcja": op, "wiele": len(keys) > 1, **extra}


@pytest.fixture
def rig(monkeypatch):
    """Keep distinct planning and live catalogs so that either can change."""
    plan = {
        "a": _row("switch.a", "lights", "wlacz", "wylacz"),
        "b": _row("light.b", "lights", "wlacz", "wylacz", "jasnosc", "barwa_kelwin"),
        "plug": _row("switch.plug", "switch", "wlacz", "wylacz"),
        "restricted": _row("switch.restricted", "switch", "wlacz", risk=True),
        "blind": _row("cover.blind", "blinds", "kat", "wysokosc", "tilt_pct", "stop"),
        "gate": _row("cover.gate", "gates", "otworz", "zamknij", "stop", risk=True),
        "hvac": _row("climate.test", "climate", "temperatura", "tryb", "wentylator"),
        "media": _row("media_player.speaker", "media_player", "glosnosc", "zrodlo"),
        "robot": _row("vacuum.robot", "vacuum", "baza"),
    }
    live = deepcopy(plan)
    states = {row["e"]: State(row["e"], "off") for row in plan.values()}
    calls = []
    user = Context(user_id="synthetic")

    async def current(hass, context, *, control):
        assert context is user
        return deepcopy(live)

    async def call(domain, service, *, service_data, blocking, context):
        assert context is user and blocking is True
        calls.append((domain, service, service_data))
        entity = service_data["entity_id"]
        if service in ("turn_on", "turn_off"):
            states[entity] = State(entity, service.removeprefix("turn_"))

    hass = SimpleNamespace(
        states=SimpleNamespace(
            get=states.get, is_state=lambda eid, state: states[eid].state == state
        ),
        services=SimpleNamespace(has_service=lambda d, s: True, async_call=call),
    )
    monkeypatch.setattr(actions.devices, "async_catalog", current)

    async def execute(args, *, confirmed=False, still_active=None):
        return await actions.async_execute(
            hass, user, args, plan, confirmed=confirmed, still_active=still_active
        )

    return SimpleNamespace(
        execute=execute,
        calls=calls,
        states=states,
        plan=plan,
        live=live,
        services=hass.services,
    )


async def test_reload_during_batch_stops_remaining_calls(rig):
    with pytest.raises(actions.ActionUncertain):
        await rig.execute(
            _args(["a", "b"], "wlacz"), still_active=lambda: not rig.calls
        )
    assert len(rig.calls) == 1


async def test_mixed_lights_once_each_and_fresh_receipt(rig):
    result = await rig.execute(_args(["a", "b"], "wlacz"))
    assert rig.calls == [
        ("switch", "turn_on", {"entity_id": "switch.a"}),
        ("light", "turn_on", {"entity_id": "light.b"}),
    ]
    assert [(row["k"], row["s"]) for row in result] == [("a", "on"), ("b", "on")]


@pytest.mark.parametrize(
    "args",
    [
        None,
        {},
        _args([], "wlacz"),
        _args(["a"] * 41, "wlacz"),
        _args(["a", "a"], "wlacz"),
        _args(["a", "b"], "wlacz", wiele=False),
        _args(["a"], "wlacz", wiele=0),
        _args(["a", {}], "wlacz"),
        _args(["a"], "wlacz", potwierdzono=True),
        _args(["a"], "wlacz", wartosc=10),
        _args(["a"], "wlacz", entity_id="switch.plug"),
        _args(["a"], "turn_on"),
        _args(["a", "plug"], "wlacz"),
        _args(["a", "missing"], "wlacz"),
        _args(["restricted"], "wlacz"),
        _args(["restricted", "a"], "wlacz"),
        _args(["a", "b"], "jasnosc", wartosc=20),
        _args(["blind"], "kat", wartosc=91),
        _args(["blind"], "kat", wartosc=True),
        _args(["blind"], "kat", wartosc="45"),
        _args(["blind"], "wysokosc", wartosc=-1),
        _args(["media"], "glosnosc", wartosc=101),
        _args(["hvac"], "temperatura", wartosc=float("nan")),
        _args(["hvac"], "temperatura", wartosc=22, opcja="heat"),
        _args(["hvac"], "tryb", opcja=""),
        _args(["hvac"], "tryb", opcja="heat\n"),
    ],
)
async def test_reject_invalid_payload_without_dispatch(rig, args):
    with pytest.raises(ValueError):
        await rig.execute(args)
    assert not rig.calls


@pytest.mark.parametrize(
    "entity, group, op",
    [
        ("script.synthetic", "script", "uruchom"),
        ("scene.synthetic", "scene", "uruchom"),
        ("automation.synthetic", "automation", "wlacz"),
        ("light.synthetic", "lights", "toggle"),
        ("cover.synthetic", "gates", "wysokosc"),
        ("cover.synthetic", "blinds", "otworz"),
    ],
)
async def test_policy_cannot_enable_arbitrary_services(rig, entity, group, op):
    rig.plan["x"] = rig.live["x"] = _row(entity, group, op)
    rig.states[entity] = State(entity, "closed", {"supported_features": 255})
    extra = {"wartosc": 40} if op == "wysokosc" else {}
    with pytest.raises(ValueError):
        await rig.execute(_args(["x"], op, **extra), confirmed=True)
    assert not rig.calls


@pytest.mark.parametrize(
    "fault",
    ["hidden", "remapped", "denied", "unavailable", "group", "duplicate", "service"],
)
async def test_preflight_validates_entire_group(rig, fault):
    if fault == "hidden":
        del rig.live["b"]
    elif fault == "remapped":
        rig.live["b"]["e"] = "light.other"
    elif fault == "denied":
        rig.live["b"]["ops"] = []
    elif fault == "unavailable":
        rig.states["light.b"] = State("light.b", "unavailable")
    elif fault == "group":
        rig.states["light.b"] = State("light.b", "on", {"entity_id": ["light.hidden"]})
    elif fault == "duplicate":
        rig.plan["b"] = rig.live["b"] = rig.live["a"]
    else:
        rig.services.has_service = lambda domain, service: domain == "switch"
    with pytest.raises(ValueError):
        await rig.execute(_args(["a", "b"], "wlacz"))
    assert not rig.calls


@pytest.mark.parametrize(
    "op, value, bit, service, extra",
    [
        ("kat", 0, 128, "set_cover_tilt_position", {"tilt_position": 0}),
        ("kat", 45, 128, "set_cover_tilt_position", {"tilt_position": 50}),
        ("kat", 90, 128, "set_cover_tilt_position", {"tilt_position": 100}),
        ("tilt_pct", 45, 128, "set_cover_tilt_position", {"tilt_position": 45}),
        ("wysokosc", 45, 4, "set_cover_position", {"position": 45}),
    ],
)
async def test_distinct_blind_axes_and_feature_checks(
    rig, op, value, bit, service, extra
):
    args = _args(["blind"], op, wartosc=value)
    with pytest.raises(ValueError):
        await rig.execute(args)
    rig.states["cover.blind"] = State(
        "cover.blind", "open", {"supported_features": bit}
    )
    await rig.execute(args)
    assert rig.calls == [("cover", service, {"entity_id": "cover.blind", **extra})]


@pytest.mark.parametrize(
    "op, state, flag, service",
    [
        ("otworz", "closed", 1, "open_cover"),
        ("zamknij", "open", 2, "close_cover"),
        ("stop", "opening", 8, "stop_cover"),
        ("stop", "closing", 8, "stop_cover"),
    ],
)
async def test_gate_requires_exact_state_and_external_confirmation(
    rig, op, state, flag, service
):
    args = _args(["gate"], op)
    for bad_state in (
        "unknown",
        "unavailable",
        "idle",
        "open" if state != "open" else "closed",
    ):
        rig.states["cover.gate"] = State(
            "cover.gate", bad_state, {"supported_features": flag}
        )
        with pytest.raises(ValueError):
            await rig.execute(args, confirmed=True)
    rig.states["cover.gate"] = State("cover.gate", state, {"supported_features": flag})
    for invalid in (False, 1, "yes"):
        with pytest.raises(ValueError):
            await rig.execute(args, confirmed=invalid)
    with pytest.raises(ValueError):
        await rig.execute({**args, "potwierdzono": True})
    await rig.execute(args, confirmed=True)
    assert rig.calls == [("cover", service, {"entity_id": "cover.gate"})]


@pytest.mark.parametrize(
    "key, op, kwargs, attrs, service, data",
    [
        (
            "b",
            "jasnosc",
            {"wartosc": 75},
            {"supported_color_modes": ["hs"]},
            "turn_on",
            {"brightness_pct": 75},
        ),
        (
            "b",
            "barwa_kelwin",
            {"wartosc": 3100},
            {
                "supported_color_modes": ["color_temp"],
                "min_color_temp_kelvin": 2000,
                "max_color_temp_kelvin": 6400,
            },
            "turn_on",
            {"color_temp_kelvin": 3100},
        ),
        (
            "hvac",
            "temperatura",
            {"wartosc": 22.5},
            {"supported_features": 1, "min_temp": 16, "max_temp": 28},
            "set_temperature",
            {"temperature": 22.5},
        ),
        (
            "hvac",
            "tryb",
            {"opcja": "heat"},
            {"hvac_modes": ["heat", "off"]},
            "set_hvac_mode",
            {"hvac_mode": "heat"},
        ),
        (
            "media",
            "glosnosc",
            {"wartosc": 20},
            {"supported_features": 4},
            "volume_set",
            {"volume_level": 0.2},
        ),
        (
            "media",
            "zrodlo",
            {"opcja": "TV"},
            {"supported_features": 2048, "source_list": ["TV"]},
            "select_source",
            {"source": "TV"},
        ),
        ("robot", "baza", {}, {"supported_features": 16}, "return_to_base", {}),
    ],
)
async def test_parameters_are_checked_against_live_capabilities(
    rig, key, op, kwargs, attrs, service, data
):
    args = _args([key], op, **kwargs)
    with pytest.raises(ValueError):
        await rig.execute(args)
    entity = rig.live[key]["e"]
    rig.states[entity] = State(entity, "off", attrs)
    await rig.execute(args)
    assert rig.calls == [(rig.live[key]["d"], service, {"entity_id": entity, **data})]


async def test_access_revoked_during_batch_is_partial_never_retried(rig):
    send = rig.services.async_call

    async def revoke(*args, **kwargs):
        await send(*args, **kwargs)
        del rig.live["b"]

    rig.services.async_call = revoke
    with pytest.raises(actions.ActionUncertain):
        await rig.execute(_args(["a", "b"], "wlacz"))
    assert rig.calls == [("switch", "turn_on", {"entity_id": "switch.a"})]


@pytest.mark.parametrize("failure", ["timeout", "service_error", "missing_readback"])
async def test_unconfirmed_gate_action_never_repeated(rig, monkeypatch, failure):
    rig.states["cover.gate"] = State("cover.gate", "closed", {"supported_features": 1})
    send = rig.services.async_call

    async def fail(*args, **kwargs):
        await send(*args, **kwargs)
        if failure == "timeout":
            await asyncio.sleep(10)
        if failure == "service_error":
            raise RuntimeError
        del rig.live["gate"]

    monkeypatch.setattr(actions, "_TIMEOUT", 0.1)
    rig.services.async_call = fail
    with pytest.raises(actions.ActionUncertain):
        await rig.execute(_args(["gate"], "otworz"), confirmed=True)
    assert rig.calls == [("cover", "open_cover", {"entity_id": "cover.gate"})]
