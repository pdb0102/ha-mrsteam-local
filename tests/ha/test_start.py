"""Every path of a start from Home Assistant (DESIGN section 6), and off.

1. "May start" off: refused, saying where to turn it on.
2. Not connected, unknown layout, error flag: refused, saying why.
3. On, confirmed. 4. Minutes, then temperature, each confirmed, within the
ceilings. 5. Any of them failing: off again, and the failure reported.
And the TempoFlex's 30 minutes after an untouched warm-up.
"""

from __future__ import annotations

from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import pytest

from custom_components.mrsteam_local import coordinator as coordinator_module
from custom_components.mrsteam_local.const import CONF_MAX_MINUTES, CONF_MAY_START
from fake_module import FakeModule

from ..conftest import spack_count, wait_for
from .conftest import MAY_START, MINUTES, STEAM, TEMPERATURE, SetupSteam, state, wait_state

ON, MIN, TEMP = 0x0100, 0x0105, 0x0108


def writes(fake: FakeModule) -> list[tuple[int, int]]:
    return [(w.address, w.value) for w in fake.writes]


async def turn_on(hass: HomeAssistant) -> None:
    await hass.services.async_call("switch", "turn_on", {"entity_id": STEAM}, blocking=True)


async def turn_off(hass: HomeAssistant) -> None:
    await hass.services.async_call("switch", "turn_off", {"entity_id": STEAM}, blocking=True)


class Clock:
    """The coordinator's clock, moved by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        """The time now."""
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(coordinator_module, "_now", clock)
    return clock


# -- 1. may start ----------------------------------------------------------------------


async def test_may_start_is_off_at_install(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam()
    with pytest.raises(ServiceValidationError) as refused:
        await turn_on(hass)
    assert refused.value.translation_key == "may_start_off"
    assert "Configure" in str(refused.value)
    assert spack_count(fake) == 0
    assert state(hass, STEAM) == STATE_OFF


async def test_off_works_without_may_start(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam()
    fake.wall_start()
    await wait_state(hass, STEAM, STATE_ON)
    await turn_off(hass)
    assert not fake.steam_on
    assert writes(fake) == [(ON, 0)]


# -- 3 and 4: the whole sequence ---------------------------------------------------------------


async def test_start_writes_on_minutes_temperature(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam(options=MAY_START)
    await turn_on(hass)
    assert writes(fake) == [(ON, 1), (MIN, 15), (TEMP, 780)]
    assert fake.steam_on
    await wait_state(hass, STEAM, STATE_ON)
    assert state(hass, MINUTES) == "15"


async def test_start_uses_the_next_session_values(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam(options=MAY_START)
    await hass.services.async_call(
        "number", "set_value", {"entity_id": MINUTES, "value": 9}, blocking=True
    )
    await hass.services.async_call(
        "number", "set_value", {"entity_id": TEMPERATURE, "value": 40}, blocking=True
    )
    assert fake.writes == []
    await turn_on(hass)
    assert writes(fake) == [(ON, 1), (MIN, 9), (TEMP, 720)]


async def test_lowered_ceiling_caps_the_next_session(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    entry = await setup_steam(options=MAY_START)
    hass.config_entries.async_update_entry(
        entry, options={CONF_MAY_START: True, CONF_MAX_MINUTES: 8}
    )
    await hass.async_block_till_done()
    assert state(hass, MINUTES) == "8"
    await turn_on(hass)
    assert writes(fake) == [(ON, 1), (MIN, 8), (TEMP, 780)]


async def test_already_on_writes_nothing(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam(options=MAY_START)
    fake.wall_start(minutes=30)
    await wait_state(hass, STEAM, STATE_ON)
    await turn_on(hass)
    assert fake.writes == []
    assert fake.word(MIN) == 30


# -- 2. refusals ---------------------------------------------------------------------------------


async def test_refused_on_an_error_flag(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam(options=MAY_START)
    fake.set_errors(0x0002)
    await wait_for(lambda: hass.states.get("binary_sensor.steam_shower_problem").state == "on")
    with pytest.raises(HomeAssistantError) as refused:
        await turn_on(hass)
    assert refused.value.translation_key == "start_refused_unit_problem"
    assert "(0x0111 bit 1)" in str(refused.value)  # a bit without a name
    assert spack_count(fake) == 0


async def test_refused_when_not_connected(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    entry = await setup_steam(options=MAY_START)
    fake.silent = True
    coordinator = entry.runtime_data
    await wait_for(lambda: not coordinator.client.connected, what="lost")
    with pytest.raises(HomeAssistantError) as refused:
        await coordinator.async_turn_on()
    assert refused.value.translation_key == "start_refused_not_connected"
    fake.silent = False
    await wait_for(lambda: coordinator.client.connected, what="back")
    assert spack_count(fake) == 0


async def test_refused_with_an_unknown_layout(
    hass: HomeAssistant, setup_steam: SetupSteam, socket_enabled: None
) -> None:
    newer = FakeModule(files=("MrSt_C04.xml", "MrSt_S04.xml"))
    await newer.start()
    try:
        await setup_steam(options=MAY_START, module=newer)
        with pytest.raises(HomeAssistantError) as refused:
            await turn_on(hass)
        assert refused.value.translation_key == "start_refused_read_only"
        newer.wall_start()
        await wait_state(hass, STEAM, STATE_ON)
        with pytest.raises(HomeAssistantError) as refused:
            await turn_off(hass)
        assert refused.value.translation_key == "start_refused_read_only"
        assert spack_count(newer) == 0
    finally:
        await newer.stop()


# -- 5. failures turn it off again --------------------------------------------------------------------


async def test_on_not_confirmed(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam(options=MAY_START)
    fake.answer_writes = False
    with pytest.raises(HomeAssistantError) as failed:
        await turn_on(hass)
    assert failed.value.translation_key == "start_failed"
    assert "did not confirm the start" in str(failed.value)
    assert writes(fake) == [(ON, 1), (ON, 0)]  # on is sent once
    assert not fake.steam_on


@pytest.mark.parametrize(
    ("failing", "words"), [(MIN, "session minutes"), (TEMP, "target temperature")]
)
async def test_later_step_fails(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule, failing: int, words: str
) -> None:
    await setup_steam(options=MAY_START)
    # values other than the unit's own defaults, so that a write is needed
    await hass.services.async_call(
        "number", "set_value", {"entity_id": MINUTES, "value": 9}, blocking=True
    )
    await hass.services.async_call(
        "number", "set_value", {"entity_id": TEMPERATURE, "value": 40}, blocking=True
    )
    fake.ignore_writes_to = {failing}
    with pytest.raises(HomeAssistantError) as failed:
        await turn_on(hass)
    assert failed.value.translation_key == "start_failed"
    assert words in str(failed.value)
    assert writes(fake)[-1] == (ON, 0)
    assert not fake.steam_on
    await wait_state(hass, STEAM, STATE_OFF)


async def test_off_after_failure_not_confirmed(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    """The module falls silent half way: the unit's own timer must end it."""
    await setup_steam(options=MAY_START)
    fake.ignore_writes_to = {MIN}
    real_write = fake._write

    def write_then_fall_silent(client: object, data: bytes) -> None:
        real_write(client, data)  # type: ignore[arg-type]
        if fake.writes and fake.writes[-1].address == MIN:
            fake.silent = True

    fake._write = write_then_fall_silent  # type: ignore[method-assign]
    with pytest.raises(HomeAssistantError) as failed:
        await turn_on(hass)
    assert failed.value.translation_key == "start_failed_off_unconfirmed"
    assert "own timer" in str(failed.value)
    fake.silent = False


# -- the TempoFlex's 30 minutes ---------------------------------------------------------------------------


@pytest.mark.parametrize("refused_start", ["packs", "silent"])
async def test_refused_after_an_untouched_warm_up(
    hass: HomeAssistant,
    setup_steam: SetupSteam,
    socket_enabled: None,
    clock: Clock,
    refused_start: str,
) -> None:
    module = FakeModule(refused_start=refused_start)
    await module.start()
    try:
        entry = await setup_steam(options=MAY_START, module=module)
        await turn_on(hass)
        clock.now += 601
        module.advance(601)
        await wait_state(hass, STEAM, STATE_OFF)
        coordinator = entry.runtime_data
        assert coordinator.in_tempoflex_lockout
        with pytest.raises(HomeAssistantError) as refused:
            await turn_on(hass)
        assert refused.value.translation_key == "start_refused_tempoflex"
        assert "30 minutes" in str(refused.value)
        assert not module.steam_on
        ons = [w for w in module.writes if (w.address, w.value) == (ON, 1)]
        # the start, then one refused start: on is sent once per start,
        # whether the unit answers the refusal with PACKS or not
        assert len(ons) == 2
        clock.now += 1800
        assert not coordinator.in_tempoflex_lockout
    finally:
        await module.stop()


async def test_a_short_session_is_not_a_warm_up(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule, clock: Clock
) -> None:
    entry = await setup_steam(options=MAY_START)
    await hass.services.async_call(
        "number", "set_value", {"entity_id": MINUTES, "value": 10}, blocking=True
    )
    await turn_on(hass)
    clock.now += 600
    fake.advance(600)
    await wait_state(hass, STEAM, STATE_OFF)
    assert fake.stops[-1][1] == "timer"
    assert not entry.runtime_data.in_tempoflex_lockout


async def test_stopped_by_home_assistant_is_not_a_warm_up(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule, clock: Clock
) -> None:
    entry = await setup_steam(options=MAY_START)
    await turn_on(hass)
    clock.now += 600
    await turn_off(hass)
    await wait_state(hass, STEAM, STATE_OFF)
    assert not entry.runtime_data.in_tempoflex_lockout


async def test_continued_at_the_control(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule, clock: Clock
) -> None:
    entry = await setup_steam(options=MAY_START)
    await turn_on(hass)
    fake.wall_button()
    clock.now += 900
    fake.advance(900)
    await wait_state(hass, STEAM, STATE_OFF)
    assert fake.stops[-1][1] == "timer"
    assert not entry.runtime_data.in_tempoflex_lockout
