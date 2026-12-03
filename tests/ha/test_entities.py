"""The entities, as DESIGN section 6 names them, against the stand-in module."""

from __future__ import annotations

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
import pytest

from fake_module import FakeModule

from ..conftest import MAC, wait_for
from .conftest import (
    ALL_ENTITIES,
    AROMA,
    AUTOFLUSH,
    CHROMA,
    DOMAIN,
    FIRMWARE,
    MINUTES,
    MINUTES_LEFT,
    PHASE,
    PROBLEM,
    STEAM,
    TEMPERATURE,
    WATER,
    SetupSteam,
    registry_ids,
    state,
    wait_state,
)


async def test_entity_ids_and_first_states(hass: HomeAssistant, setup_steam: SetupSteam) -> None:
    await setup_steam()
    assert registry_ids(hass) == ALL_ENTITIES
    assert state(hass, STEAM) == STATE_OFF
    assert state(hass, MINUTES) == "15"  # the lower of the ceiling (15) and the unit's 20
    assert float(state(hass, TEMPERATURE)) == pytest.approx(43.3, abs=0.05)  # 110 °F in °C
    assert state(hass, MINUTES_LEFT) == "0"
    assert state(hass, PHASE) == "off"
    assert state(hass, FIRMWARE) == "MrSteam 90 v11.0"
    assert state(hass, WATER) == STATE_OFF
    assert state(hass, AUTOFLUSH) == STATE_OFF
    assert state(hass, PROBLEM) == STATE_OFF
    # disabled at install
    assert hass.states.get(AROMA) is None
    assert hass.states.get(CHROMA) is None
    registry = er.async_get(hass)
    for entity_id in (AROMA, CHROMA):
        entry = registry.async_get(entity_id)
        assert entry is not None
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    firmware = registry.async_get(FIRMWARE)
    assert firmware is not None
    assert firmware.entity_category is not None


async def test_device(hass: HomeAssistant, setup_steam: SetupSteam) -> None:
    entry = await setup_steam()
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert len(devices) == 1
    device = devices[0]
    assert device.name == "Steam Shower"
    assert device.manufacturer == "Mr. Steam"
    assert device.model == "MrSteam 90"
    assert device.sw_version == "11.0"
    assert (DOMAIN, MAC) in device.identifiers


async def test_temperature_in_fahrenheit(hass: HomeAssistant, setup_steam: SetupSteam) -> None:
    hass.config.units = US_CUSTOMARY_SYSTEM
    await setup_steam()
    temperature = hass.states.get(TEMPERATURE)
    assert temperature is not None
    assert float(temperature.state) == 110
    assert temperature.attributes["min"] == 80
    assert temperature.attributes["max"] == 110
    assert temperature.attributes["step"] == 1


async def test_minutes_number_range(hass: HomeAssistant, setup_steam: SetupSteam) -> None:
    await setup_steam()
    minutes = hass.states.get(MINUTES)
    assert minutes is not None
    assert minutes.attributes["min"] == 2
    assert minutes.attributes["max"] == 15
    assert minutes.attributes["step"] == 1


async def test_a_wall_session_is_shown(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam()
    fake.wall_start(minutes=30, temperature=850)
    await wait_state(hass, STEAM, STATE_ON)
    assert state(hass, MINUTES) == "30", "shown as it is, above the ceiling"
    assert float(state(hass, TEMPERATURE)) == pytest.approx(850 / 18, abs=0.05)
    assert state(hass, MINUTES_LEFT) == "30"
    assert state(hass, PHASE) == "filling"
    assert state(hass, WATER) == STATE_ON
    assert state(hass, AUTOFLUSH) == STATE_OFF
    assert fake.writes == []
    fake.advance(60)
    await wait_state(hass, PHASE, "heating")
    await wait_state(hass, MINUTES_LEFT, "29")
    fake.wall_stop()
    await wait_state(hass, STEAM, STATE_OFF)
    await wait_state(hass, PHASE, "drain_pending")
    assert state(hass, AUTOFLUSH) == STATE_ON
    assert state(hass, MINUTES) == "15", "back to the next session's value"
    assert state(hass, MINUTES_LEFT) == "0"
    fake.advance(7201)
    await wait_state(hass, PHASE, "off")
    assert state(hass, AUTOFLUSH) == STATE_OFF
    assert state(hass, WATER) == STATE_OFF


async def test_problem_sensor(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam()
    fake.set_errors(0x0104)
    await wait_state(hass, PROBLEM, STATE_ON)
    problem = hass.states.get(PROBLEM)
    assert problem is not None
    assert problem.attributes["error_flags"] == "0x0104"
    assert problem.attributes["errors"] == ["power fail", "0x0111 bit 2"]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_aroma_and_chroma(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam()
    assert state(hass, AROMA) == STATE_UNAVAILABLE, "only while the steam is on"
    assert state(hass, CHROMA) == STATE_UNAVAILABLE
    fake.wall_start()
    await wait_state(hass, AROMA, STATE_OFF)
    await hass.services.async_call("switch", "turn_on", {"entity_id": AROMA}, blocking=True)
    assert fake.byte(0x0102) == 1
    await wait_state(hass, AROMA, STATE_ON)
    fake.wall_chroma()
    await wait_state(hass, CHROMA, STATE_ON)
    await hass.services.async_call("switch", "turn_off", {"entity_id": CHROMA}, blocking=True)
    assert fake.byte(0x0103) == 0
    fake.wall_stop()
    await wait_state(hass, AROMA, STATE_UNAVAILABLE)


async def test_unavailable_while_the_module_is_silent(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam()
    fake.silent = True
    await wait_state(hass, STEAM, STATE_UNAVAILABLE)
    for entity_id in ALL_ENTITIES - {AROMA, CHROMA}:
        assert state(hass, entity_id) == STATE_UNAVAILABLE
    fake.silent = False
    await wait_state(hass, STEAM, STATE_OFF)
    assert state(hass, PHASE) == "off"


async def test_live_changes_while_on(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam()
    fake.wall_start(minutes=12)
    await wait_state(hass, MINUTES, "12")
    await hass.services.async_call(
        "number", "set_value", {"entity_id": MINUTES, "value": 8}, blocking=True
    )
    assert fake.word(0x0105) == 8
    await wait_state(hass, MINUTES, "8")
    await hass.services.async_call(
        "number", "set_value", {"entity_id": TEMPERATURE, "value": 40}, blocking=True
    )
    # 40 °C = 104 °F = raw 720
    assert fake.word(0x0108) == 720


async def test_never_above_the_ceilings(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    from homeassistant.exceptions import ServiceValidationError

    await setup_steam()
    fake.wall_start(minutes=30)
    await wait_state(hass, MINUTES, "30")
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "number", "set_value", {"entity_id": MINUTES, "value": 20}, blocking=True
        )
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "number", "set_value", {"entity_id": TEMPERATURE, "value": 45}, blocking=True
        )
    assert fake.writes == []
    await hass.services.async_call(
        "number", "set_value", {"entity_id": MINUTES, "value": 15}, blocking=True
    )
    assert fake.word(0x0105) == 15


async def test_next_session_values_while_off(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    entry = await setup_steam()
    await hass.services.async_call(
        "number", "set_value", {"entity_id": MINUTES, "value": 10}, blocking=True
    )
    await hass.services.async_call(
        "number", "set_value", {"entity_id": TEMPERATURE, "value": 40}, blocking=True
    )
    assert state(hass, MINUTES) == "10"
    assert float(state(hass, TEMPERATURE)) == pytest.approx(40, abs=0.05)
    assert fake.writes == [], "nothing is written while off"
    coordinator = entry.runtime_data
    assert (coordinator.next_minutes, coordinator.next_temperature) == (10, 720)
    await wait_for(lambda: True)
