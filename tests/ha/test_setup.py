"""Setting up, the repair notice, options in force, persistence, unloading."""

from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.mrsteam_local.const import (
    CONF_MAX_MINUTES,
    CONF_MAX_TEMPERATURE_RAW,
    CONF_MAY_START,
)
from custom_components.mrsteam_local.diagnostics import async_get_config_entry_diagnostics
from fake_module import FakeModule

from ..conftest import spack_count
from .conftest import DOMAIN, MINUTES, TEMPERATURE, SetupSteam, make_entry, state


async def test_module_not_answering(hass: HomeAssistant, unused_udp_port: int) -> None:
    entry = make_entry(unused_udp_port)
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_another_module_at_the_address(hass: HomeAssistant, fake: FakeModule) -> None:
    entry = make_entry(fake.port, mac="00:00:5e:00:53:02")
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert spack_count(fake) == 0


async def test_a_hot_tub_at_the_address(hass: HomeAssistant, socket_enabled: None) -> None:
    tub = FakeModule(files=("inYJ_C21.xml", "inYJ_S21.xml"))
    await tub.start()
    try:
        entry = make_entry(tub.port)
        entry.add_to_hass(hass)
        assert not await hass.config_entries.async_setup(entry.entry_id)
        assert entry.state is ConfigEntryState.SETUP_ERROR
    finally:
        await tub.stop()


async def test_unknown_layout_raises_a_repair_notice(
    hass: HomeAssistant, setup_steam: SetupSteam, socket_enabled: None
) -> None:
    newer = FakeModule(files=("MrSt_C04.xml", "MrSt_S04.xml"))
    await newer.start()
    try:
        entry = await setup_steam(module=newer)
        issue = ir.async_get(hass).async_get_issue(DOMAIN, f"unknown_layout_{entry.entry_id}")
        assert issue is not None
        assert issue.translation_key == "unknown_layout"
        assert issue.translation_placeholders is not None
        assert "MrSt_C04.xml" in issue.translation_placeholders["files"]
        assert state(hass, "switch.steam_shower") == "off"
        await hass.config_entries.async_remove(entry.entry_id)
        assert (
            ir.async_get(hass).async_get_issue(DOMAIN, f"unknown_layout_{entry.entry_id}") is None
        )
    finally:
        await newer.stop()


async def test_known_layout_has_no_notice(hass: HomeAssistant, setup_steam: SetupSteam) -> None:
    entry = await setup_steam()
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"unknown_layout_{entry.entry_id}") is None


async def test_options_are_in_force_at_once(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    entry = await setup_steam()
    coordinator = entry.runtime_data
    client = coordinator.client
    hass.config_entries.async_update_entry(
        entry, options={CONF_MAX_MINUTES: 25, CONF_MAX_TEMPERATURE_RAW: 830, CONF_MAY_START: True}
    )
    await hass.async_block_till_done()
    assert coordinator.client is client, "no reconnect"
    assert client.limits().minutes_max == 25
    assert client.limits().temperature_max == 830
    assert hass.states.get(MINUTES).attributes["max"] == 25
    assert coordinator.may_start


async def test_unit_limits_cap_the_options(hass: HomeAssistant, setup_steam: SetupSteam) -> None:
    # 90 minutes and 140 °F, as if stored by hand
    entry = await setup_steam(options={CONF_MAX_MINUTES: 90, CONF_MAX_TEMPERATURE_RAW: 1080})
    client = entry.runtime_data.client
    assert client.limits().minutes_max == 60  # the unit's own, and the hard cap
    assert client.limits().temperature_max == 830  # the hard cap, below the unit's 880


async def test_next_session_values_survive_a_reload(
    hass: HomeAssistant, setup_steam: SetupSteam
) -> None:
    entry = await setup_steam()
    await hass.services.async_call(
        "number", "set_value", {"entity_id": MINUTES, "value": 11}, blocking=True
    )
    await hass.services.async_call(
        "number", "set_value", {"entity_id": TEMPERATURE, "value": 38}, blocking=True
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert state(hass, MINUTES) == "11"
    # 38 °C is raw 684 (100.4 °F), kept as it is
    assert float(state(hass, TEMPERATURE)) == 38.0
    assert entry.runtime_data.next_temperature == 684


async def test_unload_ends_the_session(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    entry = await setup_steam()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    count = len(fake.received)
    await asyncio.sleep(0.4)
    assert len(fake.received) == count, "no more pings after unloading"


async def test_diagnostics_redact_mac_and_host(
    hass: HomeAssistant, setup_steam: SetupSteam
) -> None:
    entry = await setup_steam()
    diagnostics: dict[str, Any] = await async_get_config_entry_diagnostics(hass, entry)
    text = str(diagnostics).lower()
    for mac in ("00:00:5e:00:53:01", "00005e005301", "00-00-5e-00-53-01"):
        assert mac not in text
    assert "127.0.0.1" not in text
    assert diagnostics["module"]["structure_files"] == ["MrSt_C03.xml", "MrSt_S03.xml"]
    assert diagnostics["decoded"]["firmware"] == "MrSteam 90 v11.0"
    assert len(bytes.fromhex(diagnostics["status_block"].replace(" ", ""))) == 82
    assert len(bytes.fromhex(diagnostics["config_block"].replace(" ", ""))) == 18
    assert diagnostics["entry"]["data"]["host"] == "**REDACTED**"
