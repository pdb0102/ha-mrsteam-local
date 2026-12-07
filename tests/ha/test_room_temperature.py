"""The room temperature sensor (DESIGN section 6): the wall control's reading.

The unit has a reading only while a session runs and someone has pressed a
button at the wall control during it. The rest of the time both room
temperature words hold placeholders, or the last reading of a session that
ended, and the sensor is unknown: it shows a reading only while the steam is
on, and only once the reading has changed during that session.
"""

from __future__ import annotations

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
import pytest

from fake_module import FakeModule

from ..conftest import wait_for
from .conftest import (
    MAY_START,
    MINUTES_LEFT,
    ROOM_TEMPERATURE,
    STEAM,
    SetupSteam,
    state,
    wait_state,
)


async def wait_celsius(hass: HomeAssistant, raw: int) -> None:
    """Wait until the sensor shows this raw reading, in °C."""

    def shows() -> bool:
        found = hass.states.get(ROOM_TEMPERATURE)
        if found is None or found.state in (STATE_UNKNOWN, "unavailable"):
            return False
        return float(found.state) == pytest.approx(raw / 18, abs=0.01)

    await wait_for(shows, what=f"{ROOM_TEMPERATURE} = {raw / 18:.2f} °C")


async def test_unknown_at_the_placeholders(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam()
    assert (fake.word(0x0128), fake.word(0x0116)) == (450, 500)
    assert state(hass, ROOM_TEMPERATURE) == STATE_UNKNOWN
    sensor = hass.states.get(ROOM_TEMPERATURE)
    assert sensor is not None
    assert sensor.attributes["device_class"] == "temperature"
    assert sensor.attributes["state_class"] == "measurement"
    assert sensor.attributes["unit_of_measurement"] == UnitOfTemperature.CELSIUS
    assert sensor.attributes["friendly_name"] == "Steam Shower Room temperature"
    entry = er.async_get(hass).async_get(ROOM_TEMPERATURE)
    assert entry is not None
    assert entry.disabled_by is None, "enabled at install"
    assert entry.entity_category is None


async def test_a_live_reading_in_celsius(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam()
    fake.wall_start()
    fake.set_room_temperature(523)  # 84.3 °F
    await wait_celsius(hass, 523)  # 29.1 °C
    sensor = hass.states.get(ROOM_TEMPERATURE)
    assert sensor is not None
    assert sensor.attributes["unit_of_measurement"] == UnitOfTemperature.CELSIUS


async def test_a_live_reading_in_fahrenheit(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    hass.config.units = US_CUSTOMARY_SYSTEM
    await setup_steam()
    fake.wall_start()
    fake.set_room_temperature(551)
    await wait_state(hass, ROOM_TEMPERATURE, "87.1")
    sensor = hass.states.get(ROOM_TEMPERATURE)
    assert sensor is not None
    assert sensor.attributes["unit_of_measurement"] == UnitOfTemperature.FAHRENHEIT


async def test_it_follows_pushes(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam()
    fake.wall_start()

    def reads() -> int:
        return sum(1 for _, data in fake.received if data.startswith(b"STATU"))

    before = reads()
    for reading in (470, 486, 523, 551, 500):
        fake.set_room_temperature(reading)
        await wait_celsius(hass, reading)
    assert reads() == before, "every change came by push, none by a read"


async def test_unknown_again_after_off(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam()
    fake.wall_start()
    fake.set_room_temperature(486)
    await wait_celsius(hass, 486)
    fake.wall_stop()
    fake.advance(1)
    await wait_state(hass, ROOM_TEMPERATURE, STATE_UNKNOWN)
    # The next session has no reading until someone uses the control.
    fake.wall_start()
    await wait_celsius(hass, 486)


async def test_a_start_from_home_assistant_stays_unknown(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam(options=MAY_START)
    fake.set_room_temperature(523)
    await hass.services.async_call("switch", "turn_on", {"entity_id": STEAM}, blocking=True)
    await wait_state(hass, STEAM, STATE_ON)
    fake.advance(300)
    await wait_state(hass, MINUTES_LEFT, "10")  # 15 minutes, 5 of them gone
    assert state(hass, ROOM_TEMPERATURE) == STATE_UNKNOWN
    fake.wall_button()  # someone presses a button at the control
    await wait_celsius(hass, 523)


async def test_the_placeholder_pair_is_never_a_reading(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam()
    fake.wall_start()
    fake.set_room_temperature(470)
    await wait_celsius(hass, 470)
    # A reading of exactly 77.0 °F gives 0x0116 = 500: the placeholder pair.
    fake.set_room_temperature(450)
    assert (fake.word(0x0128), fake.word(0x0116)) == (450, 500)
    await wait_state(hass, ROOM_TEMPERATURE, STATE_UNKNOWN)
    fake.set_room_temperature(451)
    await wait_celsius(hass, 451)


async def test_unknown_at_off_when_the_unit_keeps_the_reading(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    fake.room_reset_delay = None  # the unit keeps the last reading after off
    await setup_steam()
    fake.wall_start()
    fake.set_room_temperature(487)
    await wait_celsius(hass, 487)
    fake.wall_stop()
    await wait_state(hass, STEAM, STATE_OFF)
    fake.advance(3600)
    assert fake.word(0x0128) == 487, "the unit still holds the old reading"
    assert state(hass, ROOM_TEMPERATURE) == STATE_UNKNOWN


async def test_a_kept_reading_stays_unknown_in_a_start_from_home_assistant(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    fake.room_reset_delay = None
    await setup_steam(options=MAY_START)
    fake.wall_start()
    fake.set_room_temperature(487)
    await wait_celsius(hass, 487)
    fake.wall_stop()
    await wait_state(hass, STEAM, STATE_OFF)
    fake.set_room_temperature(470)  # the room now; nobody is at the control
    await hass.services.async_call("switch", "turn_on", {"entity_id": STEAM}, blocking=True)
    await wait_state(hass, STEAM, STATE_ON)
    fake.advance(300)
    await wait_state(hass, MINUTES_LEFT, "10")  # 15 minutes, 5 of them gone
    assert fake.word(0x0128) == 487
    assert state(hass, ROOM_TEMPERATURE) == STATE_UNKNOWN
    fake.wall_button()
    await wait_celsius(hass, 470)
