"""Synthetic, local-only catalog and authorization regression tests."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.core import Context, State
from homeassistant.exceptions import HomeAssistantError

from custom_components.zygmunt import catalog


def mapping(**updates):
    row = {
        "e": "switch.test_lamp",
        "d": "switch",
        "g": "lights",
        "n": "Lampa próbna",
        "ops": ["wlacz", "wylacz"],
        "risk": False,
    }
    return {**row, **updates}


def test_validate_map_detaches_mutable_lists():
    raw = {"test": mapping()}
    out = catalog.validate_house(raw)
    raw["test"]["ops"].clear()
    assert out == {"test": mapping()}
    assert catalog.validate_house({}) == {}


@pytest.mark.parametrize(
    "bad",
    [
        [],
        {"invalid|name": mapping()},
        {"auto_test": mapping()},
        {"first": mapping(), "second": mapping()},
        {"test": mapping(e="switch.lamp\n")},
        {"test": mapping(e="cover.demo")},
        {"test": mapping(g="blinds")},
        {"test": mapping(g=[])},
        {"test": mapping(d="camera", e="camera.demo", g="camera", ops=[])},
        {"test": mapping(n="{{ arbitrary }}")},
        {"test": mapping(n="Room\nName")},
        {"test": mapping(ops=["jasnosc"])},
        {"test": mapping(ops=["turn_on"])},
        {"test": mapping(ops=["wlacz", "wlacz"])},
        {"test": mapping(ops=[{}])},
        {"test": mapping(risk=1)},
        {"test": mapping(service="turn_on")},
        {"gate": mapping(d="cover", e="cover.test", g="gates", ops=["otworz"])},
    ],
)
def test_reject_invalid_mapping(bad):
    with pytest.raises(ValueError):
        catalog.validate_house(bad)


@pytest.fixture
def ha(monkeypatch):
    class Registry(dict):
        async_get = dict.get

    states = {"switch.test_lamp": State("switch.test_lamp", "on")}
    registry = Registry()
    denied = set()
    user = SimpleNamespace(
        is_active=True,
        permissions=SimpleNamespace(
            check_entity=lambda eid, policy: (eid, policy) not in denied
        ),
    )
    hass = SimpleNamespace(
        auth=SimpleNamespace(async_get_user=AsyncMock(return_value=user)),
        states=SimpleNamespace(async_all=states.values, get=states.get),
        data={"zygmunt": {"house": catalog.validate_house({"test": mapping()})}},
    )
    settings = {"switch.test_lamp": {"conversation": {"should_expose": True}}}

    def get_settings(hass, eid):
        if eid not in settings:
            raise HomeAssistantError
        return settings[eid]

    monkeypatch.setattr(catalog, "async_get_entity_settings", get_settings)
    monkeypatch.setattr(catalog.er, "async_get", lambda hass: registry)
    return SimpleNamespace(
        hass=hass,
        user=user,
        registry=registry,
        denied=denied,
        states=states,
        settings=settings,
        ctx=Context(user_id="user"),
    )


def entry(**kwargs):
    return SimpleNamespace(
        **{
            "disabled_by": None,
            "platform": "test",
            "entity_category": None,
            "area_id": None,
            "device_id": None,
            "aliases": [],
            "id": "test-id",
            **kwargs,
        }
    )


@pytest.mark.asyncio
async def test_active_user_and_both_permissions_are_required(ha):
    assert not await catalog.async_catalog(ha.hass, Context(), control=True)
    ha.hass.auth.async_get_user.assert_not_awaited()
    ha.user.is_active = False
    assert not await catalog.async_catalog(ha.hass, ha.ctx, control=True)
    ha.user.is_active = True
    assert (await catalog.async_catalog(ha.hass, ha.ctx, control=False))["test"][
        "ops"
    ] == []
    assert (await catalog.async_catalog(ha.hass, ha.ctx, control=True))["test"][
        "ops"
    ] == ["wlacz", "wylacz"]
    ha.denied.add(("switch.test_lamp", "control"))
    assert (await catalog.async_catalog(ha.hass, ha.ctx, control=True))["test"][
        "ops"
    ] == []
    ha.denied.add(("switch.test_lamp", "read"))
    assert not await catalog.async_catalog(ha.hass, ha.ctx, control=True)


@pytest.mark.asyncio
async def test_use_live_aliases_and_area(ha, monkeypatch):
    area = SimpleNamespace(name="Pracownia")
    device = SimpleNamespace(area_id="workshop")
    ha.registry["switch.test_lamp"] = entry(
        device_id="lamp", aliases=["Lampka", "Lampka", "https://example.org"]
    )
    monkeypatch.setattr(
        catalog.dr,
        "async_get",
        lambda hass: SimpleNamespace(async_get=lambda key: device),
    )
    monkeypatch.setattr(
        catalog.ar,
        "async_get",
        lambda hass: SimpleNamespace(async_get_area=lambda key: area),
    )
    result = await catalog.async_catalog(ha.hass, ha.ctx, control=True)
    assert result["test"] == mapping(aliases=["Lampka"], area="Pracownia")
    ha.registry["switch.test_lamp"].aliases = ["Oświetlenie"]
    assert (await catalog.async_catalog(ha.hass, ha.ctx, control=True))["test"][
        "aliases"
    ] == ["Oświetlenie"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason", ["disabled", "group", "members", "implicit", "other_assistant", "revoked"]
)
async def test_no_groups_or_unexposed_entities(ha, reason):
    eid = "switch.test_lamp"
    if reason == "disabled":
        ha.registry[eid] = entry(disabled_by="user")
    elif reason == "group":
        ha.registry[eid] = entry(platform="group")
    elif reason == "members":
        ha.states[eid] = State(eid, "on", {"entity_id": ["switch.a", "switch.b"]})
    elif reason == "implicit":
        ha.settings.clear()
    elif reason == "other_assistant":
        ha.settings[eid] = {"cloud.alexa": {"should_expose": True}}
    else:
        ha.settings[eid]["conversation"]["should_expose"] = False
    assert not await catalog.async_catalog(ha.hass, ha.ctx, control=True)


@pytest.mark.asyncio
async def test_unknown_devices_read_only_and_opaque(ha):
    ha.hass.data.clear()
    for eid, value in [
        ("sensor.test", "12.5"),
        ("sensor.words", "free text"),
        ("camera.test", "idle"),
        ("input_text.test", "abc"),
    ]:
        ha.states[eid] = State(eid, value)
        ha.settings[eid] = {"conversation": {"should_expose": True}}
    devices = await catalog.async_catalog(ha.hass, ha.ctx, control=True)
    assert {row["e"] for row in devices.values()} == {"sensor.test", "switch.test_lamp"}
    assert all(
        not row["ops"] and key.startswith("auto_") for key, row in devices.items()
    )
    assert devices == await catalog.async_catalog(ha.hass, ha.ctx, control=True)


@pytest.mark.asyncio
async def test_scripts_and_scenes_never_gain_control(ha):
    for domain in ("script", "scene"):
        eid = domain + ".test"
        ha.hass.data["zygmunt"]["house"][domain] = mapping(
            d=domain, e=eid, g=domain, ops=["uruchom"], risk=True
        )
        ha.states[eid] = State(eid, "off")
        ha.settings[eid] = {"conversation": {"should_expose": True}}
    devices = await catalog.async_catalog(ha.hass, ha.ctx, control=True)
    assert not devices["script"]["ops"]
    assert not devices["scene"]["ops"]


@pytest.mark.asyncio
async def test_fresh_ordered_reads_and_no_extra_attributes(ha):
    ha.states["media_player.test"] = State(
        "media_player.test",
        "playing",
        {
            "volume_level": 0.6,
            "source": "Input 2",
            "is_volume_muted": False,
            "media_title": "private",
            "battery": float("nan"),
            "media_content_id": "https://example.org/",
        },
    )
    ha.settings["media_player.test"] = {"conversation": {"should_expose": True}}
    snapshot = await catalog.async_catalog(ha.hass, ha.ctx, control=True)
    key = next(k for k in snapshot if k != "test")
    ha.states["switch.test_lamp"] = State(
        "switch.test_lamp",
        "off",
        {"source": "anything", "unit_of_measurement": "https://example.org"},
    )
    assert await catalog.async_read(ha.hass, ha.ctx, [key, "test"], snapshot) == [
        {
            "k": key,
            "s": "playing",
            "a": {"volume_level": 0.6, "is_volume_muted": False, "source": "Input 2"},
            "u": "",
        },
        {"k": "test", "s": "off", "a": {}, "u": ""},
    ]


@pytest.mark.asyncio
async def test_numeric_measurements_and_blind_dimensions(ha):
    ha.hass.data["zygmunt"]["house"].update(
        catalog.validate_house(
            {
                "temp": mapping(d="sensor", e="sensor.test", g="sensor", ops=[]),
                "blind": mapping(d="cover", e="cover.test", g="blinds", ops=["kat"]),
            }
        )
    )
    ha.states["sensor.test"] = State(
        "sensor.test", "-1.4", {"unit_of_measurement": "°C"}
    )
    ha.states["cover.test"] = State(
        "cover.test", "open", {"current_position": 100, "current_tilt_position": 50}
    )
    for eid in ha.states:
        ha.settings[eid] = {"conversation": {"should_expose": True}}
    devices = await catalog.async_catalog(ha.hass, ha.ctx, control=False)
    assert await catalog.async_read(ha.hass, ha.ctx, ["temp", "blind"], devices) == [
        {"k": "temp", "s": "-1.4", "u": "°C", "a": {}},
        {
            "k": "blind",
            "s": "open",
            "u": "",
            "a": {"current_position": 100, "current_tilt_position": 50},
        },
    ]
    ha.states["sensor.test"] = State("sensor.test", "untrusted text")
    assert (await catalog.async_read(ha.hass, ha.ctx, ["temp"], devices))[0][
        "s"
    ] == "unknown"


@pytest.mark.asyncio
async def test_calendar_description_and_todo_content_are_never_returned(ha):
    for domain, value in (("calendar", "on"), ("todo", "4")):
        eid = f"{domain}.test"
        ha.settings[eid] = {"conversation": {"should_expose": True}}
        ha.states[eid] = State(
            eid,
            value,
            {"message": "message", "description": "description", "items": ["text"]},
        )
    devices = await catalog.async_catalog(ha.hass, ha.ctx, control=True)
    rows = await catalog.async_read(
        ha.hass, ha.ctx, [k for k in devices if k != "test"], devices
    )
    assert {row["s"] for row in rows} == {"on", "4"}
    assert all(row["a"] == {} for row in rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["exposure", "rights", "map", "state", "keys"])
async def test_stale_catalog_never_authorizes_read(ha, change):
    devices = await catalog.async_catalog(ha.hass, ha.ctx, control=True)
    keys = ["test"]
    if change == "exposure":
        ha.settings.clear()
    elif change == "rights":
        ha.denied.add(("switch.test_lamp", "read"))
    elif change == "map":
        ha.hass.data["zygmunt"]["house"]["test"]["e"] = "switch.another"
    elif change == "state":
        ha.states.clear()
    else:
        keys.append("test")
    with pytest.raises(ValueError):
        await catalog.async_read(ha.hass, ha.ctx, keys, devices)
