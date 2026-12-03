"""The rules around a start in Home Assistant (DESIGN sections 6-8), from the first review.

1. Restart, reload, unload (and a DHCP address change, which reloads) turn off
   a session that this Home Assistant started, after a running start has
   finished; sessions started elsewhere are left alone.
2. Off at the wall during a start is reported, not fought.
3. A second on during a start is ignored at once; an off waits for the start;
   other commands during a start fail at once; nothing is sent later.
4. The options page offers nothing above the hard caps, and nothing at all
   when the unit's own limits make no sense.
5. The target temperature in °C (0.5 ° steps) or °F (1 ° steps); the ceiling
   in °C rounds to the nearest; a unit that takes only whole °F is found out.
6. A running session can be raised without "may start", within the ceilings.
7. Any error after on leads to an off.
8. The problem sensor names the error flags.
"""

from __future__ import annotations

import asyncio
import socket
from typing import Any

from homeassistant.config_entries import SOURCE_DHCP
from homeassistant.const import CONF_HOST, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
import pytest

from custom_components.mrsteam_local import const
from custom_components.mrsteam_local.const import CONF_MAX_MINUTES, CONF_MAY_START
from custom_components.mrsteam_local.intouch2 import client as client_module
from fake_module import FakeModule, FakeWrite

from ..conftest import spack_count, wait_for
from ..test_session_rules import unit_with_limits
from .conftest import (
    DOMAIN,
    MAY_START,
    MINUTES,
    PROBLEM,
    STEAM,
    TEMPERATURE,
    SetupSteam,
    state,
    wait_state,
)

ON, MIN, TEMP = 0x0100, 0x0105, 0x0108


def writes(fake: FakeModule) -> list[tuple[int, int]]:
    return [(w.address, w.value) for w in fake.writes]


def ons(fake: FakeModule) -> int:
    return writes(fake).count((ON, 1))


async def turn_on(hass: HomeAssistant) -> None:
    await hass.services.async_call("switch", "turn_on", {"entity_id": STEAM}, blocking=True)


async def turn_off(hass: HomeAssistant) -> None:
    await hass.services.async_call("switch", "turn_off", {"entity_id": STEAM}, blocking=True)


async def set_number(hass: HomeAssistant, entity_id: str, value: float) -> None:
    await hass.services.async_call(
        "number", "set_value", {"entity_id": entity_id, "value": value}, blocking=True
    )


def ceiling(raw: int) -> dict[str, Any]:
    """Options with this temperature ceiling (raw), "may start" on."""
    return {CONF_MAY_START: True, const.CONF_MAX_TEMPERATURE_RAW: raw}


# -- 1. restart, reload, unload -------------------------------------------------------------------


async def test_reload_during_a_start_ends_it_off(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    """Review finding 1."""
    entry = await setup_steam(options={**ceiling(730), CONF_MAX_MINUTES: 10})
    fake.ignore_writes_to = {MIN}  # the minutes write goes unanswered for a while
    call = hass.async_create_task(turn_on(hass))
    await wait_for(lambda: any(w.address == MIN for w in fake.writes), what="minutes sent")
    assert await hass.config_entries.async_reload(entry.entry_id)
    with pytest.raises(HomeAssistantError):
        await call
    await hass.async_block_till_done()
    assert not fake.steam_on
    assert writes(fake)[-1] == (ON, 0)
    await wait_state(hass, STEAM, STATE_OFF)


async def test_unload_ends_a_session_home_assistant_started(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    entry = await setup_steam(options=MAY_START)
    await turn_on(hass)
    assert fake.steam_on
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not fake.steam_on
    assert writes(fake) == [(ON, 1), (MIN, 15), (TEMP, 780), (ON, 0)]


async def test_unload_leaves_a_wall_session_alone(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    entry = await setup_steam(options=MAY_START)
    fake.wall_start()
    await wait_state(hass, STEAM, STATE_ON)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert fake.steam_on
    assert fake.writes == []


async def test_restart_ends_a_session_home_assistant_started(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam(options=MAY_START)
    await turn_on(hass)
    assert fake.steam_on
    await hass.async_stop()
    assert not fake.steam_on
    assert writes(fake)[-1] == (ON, 0)


async def test_a_new_address_from_dhcp_reloads_and_ends_a_session_home_assistant_started(
    hass: HomeAssistant,
    setup_steam: SetupSteam,
    fake: FakeModule,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The module answers at a new address: reconnect by reloading, which turns our session off.

    The new address is "localhost": the same loopback written another way (the
    test harness resolves no other names), so the stand-in module answers there too.
    """
    first = socket.getaddrinfo("localhost", fake.port, type=socket.SOCK_DGRAM)[0][4][0]
    if first != "127.0.0.1":
        pytest.skip("localhost does not resolve to 127.0.0.1 first here")
    monkeypatch.setattr(const, "DEFAULT_PORT", fake.port)
    entry = await setup_steam(options=MAY_START)
    old = entry.runtime_data
    await turn_on(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(ip="localhost", hostname="intouch2", macaddress="00005e005301"),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    await hass.async_block_till_done()
    assert entry.data[CONF_HOST] == "localhost"
    assert entry.runtime_data is not old, "reloaded"
    assert entry.runtime_data.client.host == "localhost"
    assert not fake.steam_on
    assert writes(fake)[-1] == (ON, 0)
    await wait_state(hass, STEAM, STATE_OFF)


# -- 2. off at the wall during a start -------------------------------------------------------------


async def test_off_at_the_wall_during_a_start_is_reported_not_fought(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam(options=MAY_START)
    fake.drop_next(b"PACKS")

    def wall_off_after_on(write: FakeWrite) -> None:
        if (write.address, write.value) == (ON, 1):
            fake.wall_stop()

    fake.after_write = wall_off_after_on
    with pytest.raises(HomeAssistantError) as stopped:
        await turn_on(hass)
    assert stopped.value.translation_key == "start_stopped_elsewhere"
    assert writes(fake) in ([(ON, 1)], [(ON, 1), (MIN, 15)])  # see the library's test
    assert ons(fake) == 1
    assert (ON, 0) not in writes(fake)
    assert not fake.steam_on


# -- 3. commands during a start -----------------------------------------------------------------------


async def test_a_second_on_during_a_start_is_ignored(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    """Review finding 3."""
    await setup_steam(options=MAY_START)
    fake.ignore_next_writes = 1  # the first start's on goes unanswered (sent once: it fails)
    loop = asyncio.get_running_loop()
    first = hass.async_create_task(turn_on(hass))
    await wait_for(lambda: spack_count(fake) >= 1, what="the first on")
    began = loop.time()
    await turn_on(hass)  # no error
    assert loop.time() - began < 0.1, "ignored at once, not held back"
    with pytest.raises(HomeAssistantError):
        await first
    await asyncio.sleep(0.5)
    assert ons(fake) == 1, "the second on was never sent"
    assert not fake.steam_on


async def test_off_during_a_start_waits_for_it_then_goes_out(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    """The rule; also with PARALLEL_UPDATES = 0, which no longer holds the off back."""
    await setup_steam(options=MAY_START)
    fake.delay = 0.03
    on = hass.async_create_task(turn_on(hass))
    await wait_for(lambda: fake.steam_on, what="on taken")
    await turn_off(hass)
    await on  # the start was not interrupted
    assert writes(fake) == [(ON, 1), (MIN, 15), (TEMP, 780), (ON, 0)]
    assert not fake.steam_on


async def test_a_number_change_during_a_start_fails_at_once(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam(options=MAY_START)
    fake.ignore_writes_to = {MIN}  # the start hangs on the minutes for a while
    on = hass.async_create_task(turn_on(hass))
    await wait_state(hass, STEAM, STATE_ON)
    loop = asyncio.get_running_loop()
    began = loop.time()
    with pytest.raises(HomeAssistantError) as busy:
        await set_number(hass, TEMPERATURE, 40)
    assert busy.value.translation_key == "busy"
    assert loop.time() - began < 0.1
    with pytest.raises(HomeAssistantError):
        await on
    await asyncio.sleep(0.3)
    assert TEMP not in [w.address for w in fake.writes], "never sent later"
    assert not fake.steam_on


def test_no_platform_holds_a_command_back() -> None:
    from custom_components.mrsteam_local import number, switch

    assert switch.PARALLEL_UPDATES == 0
    assert number.PARALLEL_UPDATES == 0


# -- 4. hard caps on the options page -----------------------------------------------------------------


def _selector_limits(result: dict[str, Any], key: str) -> tuple[float, float]:
    for marker, selector in result["data_schema"].schema.items():
        if marker == key:
            return selector.config["min"], selector.config["max"]
    raise AssertionError(key)


async def test_options_offer_nothing_above_the_hard_caps(
    hass: HomeAssistant, setup_steam: SetupSteam, socket_enabled: None
) -> None:
    """Review finding 4: the unit says 90 minutes and 132 °F; the page stops at 60 and 46.1 °C."""
    module = unit_with_limits(max_minutes=90, max_temperature=1000)
    await module.start()
    try:
        entry = await setup_steam(module=module)
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert _selector_limits(result, CONF_MAX_MINUTES)[1] == 60
        assert _selector_limits(result, const.CONF_MAX_TEMPERATURE)[1] == 46.1
        for minutes, celsius in ((61, 43.3), (15, 46.2)):
            with pytest.raises(InvalidData):
                await hass.config_entries.options.async_configure(
                    result["flow_id"],
                    {
                        CONF_MAX_MINUTES: minutes,
                        const.CONF_MAX_TEMPERATURE: celsius,
                        CONF_MAY_START: True,
                    },
                )
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {CONF_MAX_MINUTES: 60, const.CONF_MAX_TEMPERATURE: 46.1, CONF_MAY_START: True},
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert entry.options[const.CONF_MAX_TEMPERATURE_RAW] == 830
        limits = entry.runtime_data.client.limits()
        assert (limits.minutes_max, limits.temperature_max) == (60, 830)
    finally:
        await module.stop()


async def test_options_in_fahrenheit_stop_at_115(
    hass: HomeAssistant, setup_steam: SetupSteam
) -> None:
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry = await setup_steam()  # the stand-in unit's own maximum is 120 °F
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert _selector_limits(result, const.CONF_MAX_TEMPERATURE) == (80, 115)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"],
            {CONF_MAX_MINUTES: 15, const.CONF_MAX_TEMPERATURE: 116, CONF_MAY_START: False},
        )


async def test_limits_that_make_no_sense_offer_and_write_nothing(
    hass: HomeAssistant, setup_steam: SetupSteam, socket_enabled: None
) -> None:
    """0xFFFF let the options go to 600 minutes and 90 °C."""
    module = unit_with_limits(max_minutes=0xFFFF, max_temperature=0xFFFF)
    await module.start()
    try:
        entry = await setup_steam(module=module, options={**MAY_START, CONF_MAX_MINUTES: 60})
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "unit_limits_invalid"
        with pytest.raises(ServiceValidationError):
            await turn_on(hass)
        assert module.writes == []
    finally:
        await module.stop()


# -- 5. temperature units ---------------------------------------------------------------------------------


async def test_ceiling_in_celsius_rounds_to_the_nearest(
    hass: HomeAssistant, setup_steam: SetupSteam
) -> None:
    """43.7 °C became 111 °F (43.9 °C)."""
    entry = await setup_steam()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_MAX_MINUTES: 15, const.CONF_MAX_TEMPERATURE: 43.7, CONF_MAY_START: False},
    )
    await hass.async_block_till_done()
    assert entry.runtime_data.client.limits().temperature_max == 787  # 43.72 °C
    assert entry.options[const.CONF_MAX_TEMPERATURE_RAW] == 787


async def test_an_unchanged_ceiling_keeps_its_value(
    hass: HomeAssistant, setup_steam: SetupSteam
) -> None:
    """110 °F is shown as 43.3 °C; saving the page as it is keeps 110 °F (780), not 779."""
    entry = await setup_steam()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_MAX_MINUTES: 15, const.CONF_MAX_TEMPERATURE: 43.3, CONF_MAY_START: True},
    )
    assert entry.options[const.CONF_MAX_TEMPERATURE_RAW] == 780


async def test_target_temperature_in_celsius(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    entry = await setup_steam(options=ceiling(830))
    temperature = hass.states.get(TEMPERATURE)
    assert temperature is not None
    assert temperature.attributes["unit_of_measurement"] == "°C"
    assert temperature.attributes["step"] == 0.5
    assert float(temperature.state) == 43.3
    coordinator = entry.runtime_data
    await set_number(hass, TEMPERATURE, 43.5)
    assert coordinator.next_temperature == 783
    await set_number(hass, TEMPERATURE, 41.3)  # any value to one decimal
    assert coordinator.next_temperature == 743
    assert float(state(hass, TEMPERATURE)) == 41.3
    fake.wall_start()
    await wait_state(hass, STEAM, STATE_ON)
    await set_number(hass, TEMPERATURE, 42.5)
    assert fake.word(TEMP) == 765


async def test_target_temperature_in_fahrenheit(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry = await setup_steam()
    temperature = hass.states.get(TEMPERATURE)
    assert temperature is not None
    assert temperature.attributes["unit_of_measurement"] == "°F"
    assert temperature.attributes["step"] == 1
    await set_number(hass, TEMPERATURE, 105)
    assert entry.runtime_data.next_temperature == 730
    await set_number(hass, TEMPERATURE, 104.6)  # whole °F
    assert entry.runtime_data.next_temperature == 730


async def test_a_unit_that_takes_only_whole_fahrenheit(
    hass: HomeAssistant, setup_steam: SetupSteam, socket_enabled: None
) -> None:
    """DESIGN section 12: the read-back shows that 43.5 °C (raw 783) was not taken."""
    module = FakeModule(whole_fahrenheit_only=True)
    await module.start()
    try:
        await setup_steam(module=module, options=ceiling(830))
        module.wall_start()
        await wait_state(hass, STEAM, STATE_ON)
        with pytest.raises(HomeAssistantError) as failed:
            await set_number(hass, TEMPERATURE, 43.5)
        assert failed.value.translation_key == "write_failed"
        assert module.word(TEMP) == 780
        await set_number(hass, TEMPERATURE, 43.9)  # 111 °F, raw 790
        assert module.word(TEMP) == 790
    finally:
        await module.stop()


# -- 6. raising a running session ---------------------------------------------------------------------------


async def test_raising_a_running_session_needs_no_may_start(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    entry = await setup_steam()  # "may start" off
    assert not entry.runtime_data.may_start
    fake.wall_start(minutes=10, temperature=740)
    await wait_state(hass, MINUTES, "10")
    await set_number(hass, MINUTES, 14)
    assert fake.word(MIN) == 14
    await set_number(hass, TEMPERATURE, 43)  # 774, up from 740
    assert fake.word(TEMP) == 774
    with pytest.raises(ServiceValidationError):
        await set_number(hass, MINUTES, 16)  # above the ceiling of 15
    assert fake.word(MIN) == 14


# -- 7. any error after on --------------------------------------------------------------------------------------


async def test_an_unexpected_error_during_a_start_turns_off(
    hass: HomeAssistant,
    setup_steam: SetupSteam,
    fake: FakeModule,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await setup_steam(options=MAY_START)
    real = client_module.wire.build_write

    def build_write(*args: Any) -> bytes:
        if args[4] == MIN:
            raise RuntimeError("boom")
        return real(*args)

    monkeypatch.setattr(client_module.wire, "build_write", build_write)
    with pytest.raises(HomeAssistantError) as failed:
        await turn_on(hass)
    assert failed.value.translation_key == "start_failed"
    assert writes(fake) == [(ON, 1), (ON, 0)]
    assert not fake.steam_on


# -- 8. error flags by name ------------------------------------------------------------------------------------


async def test_the_problem_names_the_error_flags(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    await setup_steam(options=MAY_START)
    fake.set_errors(0x0401)  # 0x0110 bit 2, 0x0111 bit 0
    await wait_state(hass, PROBLEM, STATE_ON)
    problem = hass.states.get(PROBLEM)
    assert problem is not None
    assert problem.attributes["errors"] == ["Prr1", "Prr4"]
    with pytest.raises(HomeAssistantError) as refused:
        await turn_on(hass)
    assert "Prr1, Prr4" in str(refused.value)
    assert fake.writes == []
