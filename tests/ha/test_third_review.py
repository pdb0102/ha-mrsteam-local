"""The third review (2026-12-02) in Home Assistant: the hand-over across a reload.

A session this Home Assistant started, whose off at unload the unit did not
show, is handed to the entry's next client (memory only):

1. only across a reload: never across a disable and a later enable (exp E4);
2. for seconds only (30 s);
3. still believed only if the next client's first connect finds the steam on
   (tests/ha/test_second_review.py);
4. a connection lost while closing does not cost the hand-over ("ours" is
   decided when shutdown begins; the library side is in
   tests/test_third_review.py).
"""

from __future__ import annotations

import time

from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.core import HomeAssistant
import pytest

import custom_components.mrsteam_local as integration
from custom_components.mrsteam_local import const
from fake_module import FakeModule

from .conftest import MAY_START, STEAM, SetupSteam

ON = 0x0100


def writes(fake: FakeModule) -> list[tuple[int, int]]:
    return [(w.address, w.value) for w in fake.writes]


async def turn_on(hass: HomeAssistant) -> None:
    await hass.services.async_call("switch", "turn_on", {"entity_id": STEAM}, blocking=True)


async def test_nothing_is_handed_over_across_a_disable_and_a_later_enable(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    """Disabled during an unanswered off; later a wall session; then enabled."""
    entry = await setup_steam(options=MAY_START)
    await turn_on(hass)
    fake.answer_writes = False  # the off at unload is not taken
    await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    fake.answer_writes = True
    assert entry.entry_id not in hass.data.get(const.STARTED_HERE, {})
    fake.wall_stop()  # our session ends (timer, wall); nobody is told
    fake.wall_start(minutes=30)  # someone starts a session at the wall
    count = len(fake.writes)
    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert not entry.runtime_data.client.started_by_us
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert fake.steam_on, "the wall session was left alone"
    assert len(fake.writes) == count


async def test_a_hand_over_lasts_seconds_only(
    hass: HomeAssistant,
    setup_steam: SetupSteam,
    fake: FakeModule,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unloaded with an unconfirmed off; set up again more than 30 s later: not ours."""
    entry = await setup_steam(options=MAY_START)
    await turn_on(hass)
    fake.answer_writes = False
    assert await hass.config_entries.async_unload(entry.entry_id)
    fake.answer_writes = True
    assert fake.steam_on
    later = time.monotonic() + const.HAND_OVER_SECONDS + 1
    monkeypatch.setattr(integration, "_now", lambda: later, raising=False)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert not entry.runtime_data.client.started_by_us
    count = len(fake.writes)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert fake.steam_on, "left alone: the unit's own timer ends it"
    assert len(fake.writes) == count


async def test_a_hand_over_within_its_seconds_is_kept(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    """A guard: unloaded with an unconfirmed off, set up again at once (a reload, in effect)."""
    entry = await setup_steam(options=MAY_START)
    await turn_on(hass)
    fake.answer_writes = False
    assert await hass.config_entries.async_unload(entry.entry_id)
    fake.answer_writes = True
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.client.started_by_us
    assert entry.entry_id not in hass.data[const.STARTED_HERE], "taken once"
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not fake.steam_on
    assert writes(fake)[-1] == (ON, 0)


async def test_a_silent_module_at_unload_still_hands_the_session_over(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    """The module falls silent; the client counts it lost during the close's off.

    "Ours" was decided when the shutdown began, so the next client is told.
    """
    entry = await setup_steam(options=MAY_START)
    await turn_on(hass)
    fake.silent = True  # it hears, answers nothing and does nothing
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.entry_id in hass.data[const.STARTED_HERE]
    fake.silent = False
    assert fake.steam_on
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.client.started_by_us
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not fake.steam_on
    assert writes(fake)[-1] == (ON, 0)
