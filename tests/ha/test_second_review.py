"""The second review (2026-12-02) in Home Assistant: "ours" survives a reload (finding 7).

A reload (a new address from DHCP, say) closes the client, which turns off a
session this Home Assistant started. When the unit does not show that off,
the next client of the same entry is told, in memory only, so that its
close still turns the session off. The decision still follows rule 2: the
session is forgotten when the unit is seen off. The library's side of the
review is in tests/test_second_review.py.
"""

from __future__ import annotations

import socket

from homeassistant.config_entries import SOURCE_DHCP
from homeassistant.const import CONF_HOST, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
import pytest

from custom_components.mrsteam_local import const
from fake_module import FakeModule

from .conftest import DOMAIN, MAY_START, STEAM, SetupSteam, wait_state

ON = 0x0100


def writes(fake: FakeModule) -> list[tuple[int, int]]:
    return [(w.address, w.value) for w in fake.writes]


async def turn_on(hass: HomeAssistant) -> None:
    await hass.services.async_call("switch", "turn_on", {"entity_id": STEAM}, blocking=True)


async def test_a_session_home_assistant_started_survives_a_reload(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    """The off at the reload goes unanswered; the next client still turns the session off."""
    entry = await setup_steam(options=MAY_START)
    await turn_on(hass)
    fake.answer_writes = False  # the off while reloading is not taken
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    fake.answer_writes = True
    assert fake.steam_on, "the off at the reload was not taken"
    assert entry.runtime_data.client.started_by_us, "the new client knows the session is ours"
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not fake.steam_on
    assert writes(fake)[-1] == (ON, 0)


async def test_a_new_address_keeps_the_session_ours(
    hass: HomeAssistant,
    setup_steam: SetupSteam,
    fake: FakeModule,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The finding as named: DHCP finds a new address; the reload's off is not confirmed.

    The new address is "localhost", the same loopback written another way
    (see tests/ha/test_session_rules.py).
    """
    first = socket.getaddrinfo("localhost", fake.port, type=socket.SOCK_DGRAM)[0][4][0]
    if first != "127.0.0.1":
        pytest.skip("localhost does not resolve to 127.0.0.1 first here")
    monkeypatch.setattr(const, "DEFAULT_PORT", fake.port)
    entry = await setup_steam(options=MAY_START)
    old = entry.runtime_data
    await turn_on(hass)
    fake.answer_writes = False
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(ip="localhost", hostname="intouch2", macaddress="00005e005301"),
    )
    assert result["type"] is FlowResultType.ABORT
    await hass.async_block_till_done()
    fake.answer_writes = True
    assert entry.data[CONF_HOST] == "localhost"
    assert entry.runtime_data is not old, "reloaded"
    assert fake.steam_on
    assert entry.runtime_data.client.started_by_us
    await hass.async_stop()  # a restart: the shutdown job closes the client
    assert not fake.steam_on
    assert writes(fake)[-1] == (ON, 0)


async def test_a_handed_over_session_still_follows_rule_2(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    """Seen off after the reload: forgotten; a later wall session is left alone."""
    entry = await setup_steam(options=MAY_START)
    await turn_on(hass)
    fake.answer_writes = False
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    fake.answer_writes = True
    assert entry.runtime_data.client.started_by_us
    fake.wall_stop()
    await wait_state(hass, STEAM, STATE_OFF)
    assert not entry.runtime_data.client.started_by_us
    fake.wall_start()
    await wait_state(hass, STEAM, STATE_ON)
    count = len(fake.writes)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert fake.steam_on, "a wall session is left alone"
    assert len(fake.writes) == count


async def test_nothing_is_handed_over_after_a_confirmed_off(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    """A guard: the usual reload turns the session off, and the next client owns nothing."""
    entry = await setup_steam(options=MAY_START)
    await turn_on(hass)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert not fake.steam_on
    assert not entry.runtime_data.client.started_by_us
    assert entry.entry_id not in hass.data.get(const.STARTED_HERE, set())


async def test_removing_the_entry_forgets_a_session_started_here(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    entry = await setup_steam(options=MAY_START)
    await turn_on(hass)
    fake.answer_writes = False
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.entry_id in hass.data[const.STARTED_HERE]
    await hass.config_entries.async_remove(entry.entry_id)
    assert entry.entry_id not in hass.data[const.STARTED_HERE]
