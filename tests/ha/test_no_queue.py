"""No queued commands (DESIGN section 4, step 7).

A command while the module is unavailable fails at once, and nothing is ever
sent later. Home Assistant itself does not call a service on an unavailable
entity; a command that does reach the integration while the module is not
connected raises at once. The exception is an off (DESIGN section 6, second
review): an off is always safe, so it goes out at once whatever the client
believes about the connection, is sent again for a bounded time, and is
then reported as failed; it is never sent later either.
"""

from __future__ import annotations

import asyncio

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
import pytest

from fake_module import FakeModule

from ..conftest import FAST, spack_count, wait_for
from .conftest import MAY_START, MINUTES, STEAM, TEMPERATURE, SetupSteam, state, wait_state


async def test_nothing_is_sent_later(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    entry = await setup_steam(options=MAY_START)
    coordinator = entry.runtime_data
    fake.silent = True
    await wait_state(hass, STEAM, STATE_UNAVAILABLE)
    for service, data in (
        ("switch.turn_on", {"entity_id": STEAM}),
        ("switch.turn_off", {"entity_id": STEAM}),
        ("number.set_value", {"entity_id": MINUTES, "value": 5}),
        ("number.set_value", {"entity_id": TEMPERATURE, "value": 30}),
    ):
        domain, name = service.split(".")
        await hass.services.async_call(domain, name, data, blocking=True)
    assert coordinator.next_minutes == 15, "not even the next session's value changed"
    fake.silent = False
    await wait_state(hass, STEAM, STATE_OFF)
    await asyncio.sleep(0.5)  # several pings and pushes later
    assert spack_count(fake) == 0
    assert not fake.steam_on


async def test_a_command_while_not_connected_fails_at_once(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    entry = await setup_steam(options=MAY_START)
    coordinator = entry.runtime_data
    fake.wall_start()
    await wait_state(hass, STEAM, STATE_ON)
    fake.silent = True
    await wait_for(lambda: not coordinator.client.connected, what="lost")
    loop = asyncio.get_running_loop()
    for command in (
        coordinator.async_turn_on,
        lambda: coordinator.async_set_minutes(5),
        lambda: coordinator.async_set_request(0x0102, True),
    ):
        started = loop.time()
        with pytest.raises(HomeAssistantError):
            await command()
        assert loop.time() - started < 0.05, "failed at once, no waiting"
    assert spack_count(fake) == 0
    # An off goes out now, whatever the client believes; unconfirmed, it fails
    # after its bound.
    started = loop.time()
    with pytest.raises(HomeAssistantError) as failed:
        await coordinator.async_turn_off()
    assert failed.value.translation_key == "write_failed"
    assert loop.time() - started < FAST.off_window + 0.3
    sent = spack_count(fake)
    assert sent >= 1, "the off went out at once"
    fake.silent = False
    await wait_for(lambda: coordinator.client.connected, what="back")
    await asyncio.sleep(0.5)
    assert spack_count(fake) == sent, "nothing was sent later"
    assert fake.steam_on, "the silent unit took nothing; the off was not sent later"


async def test_a_failed_command_is_not_repeated_after_reconnecting(
    hass: HomeAssistant, setup_steam: SetupSteam, fake: FakeModule
) -> None:
    entry = await setup_steam(options=MAY_START)
    coordinator = entry.runtime_data
    fake.wall_start()
    await wait_state(hass, STEAM, STATE_ON)
    fake.silent = True  # the entity is still available for lost_after
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("switch", "turn_off", {"entity_id": STEAM}, blocking=True)
    sent = spack_count(fake)
    assert 1 <= sent <= round(FAST.off_window / FAST.off_interval)  # sent again, bounded
    fake.silent = False
    await wait_for(lambda: coordinator.client.connected, what="back")
    await asyncio.sleep(0.5)
    assert spack_count(fake) == sent
    assert state(hass, STEAM) == STATE_ON
