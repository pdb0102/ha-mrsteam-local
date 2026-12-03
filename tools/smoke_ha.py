#!/usr/bin/env python3
"""Walk the integration through one session inside a bare Home Assistant.

The tests run on the Home Assistant version the test plugin brings. This
script needs no test plugin: it starts the core of whatever Home Assistant is
installed for the Python that runs it, loads the integration from
custom_components/, and uses it against the stand-in module on 127.0.0.1:
add it through the dialog, refuse a start while "may start" is off, allow it
in the options, start, change, stop, follow a session started at the wall,
lose and regain the module, make the diagnostics, start again and unload,
which turns that session off (a session Home Assistant started).

So it can check a Home Assistant version the plugin does not offer yet:

    uv venv --python 3.14 /tmp/ha-smoke
    uv pip install --python /tmp/ha-smoke/bin/python homeassistant==2026.11.3
    /tmp/ha-smoke/bin/python tools/smoke_ha.py

It talks to 127.0.0.1 only.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
import os
from pathlib import Path
import shutil
import sys
import tempfile

import homeassistant  # noqa: F401 - first

from homeassistant import auth, bootstrap, config_entries, loader
from homeassistant.auth import auth_store
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    area_registry as ar,
    category_registry as cr,
    device_registry as dr,
    entity,
    entity_registry as er,
    floor_registry as fr,
    frame,
    issue_registry as ir,
    label_registry as lr,
    restore_state as rs,
    translation,
)
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT / "tools"))

from fake_module import ALLOWED, FakeModule

DOMAIN = "mrsteam_local"
STEAM = "switch.steam_shower"
MINUTES = "number.steam_shower_minutes"
TEMPERATURE = "number.steam_shower_target_temperature"
PHASE = "sensor.steam_shower_phase"
LEFT = "sensor.steam_shower_minutes_left"
FIRMWARE = "sensor.steam_shower_firmware"
ROOM = "sensor.steam_shower_room_temperature"


async def wait_for(condition: Callable[[], object], what: str, timeout: float = 10) -> None:
    """Wait until the condition holds."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not condition():
        if loop.time() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.02)


async def bare_home_assistant(config_dir: Path) -> HomeAssistant:
    """Start the core: registries, config entries, no integrations of its own."""
    hass = HomeAssistant(str(config_dir))
    hass.auth = auth.AuthManager(hass, auth_store.AuthStore(hass), {}, {})
    hass.config.skip_pip = True
    hass.config_entries = config_entries.ConfigEntries(hass, {"_": "not empty"})
    await hass.config_entries.async_initialize()
    frame.async_setup(hass)
    entity.async_setup(hass)
    loader.async_setup(hass)
    hass.data[translation.TRANSLATION_FLATTEN_CACHE] = translation._TranslationCache(hass)
    dr.async_setup(hass)
    for registry in (ar, cr, dr, er, fr, ir, lr, rs):
        await registry.async_load(hass)
    hass.data[bootstrap.DATA_REGISTRIES_LOADED] = None
    hass.set_state(CoreState.running)
    return hass


def state(hass: HomeAssistant, entity_id: str) -> str:
    """The state of an entity."""
    found = hass.states.get(entity_id)
    assert found is not None, entity_id
    return found.state


async def session(hass: HomeAssistant, fake: FakeModule) -> None:
    """One session with the stand-in module."""
    from custom_components.mrsteam_local import const

    flows = hass.config_entries.flow
    result = await flows.async_init(DOMAIN, context={"source": "user"})
    assert result["step_id"] == "user", result
    result = await flows.async_configure(result["flow_id"], {"host": f"127.0.0.1:{fake.port}"})
    assert result["step_id"] == "name", result
    print(f"dialog: found {result['description_placeholders']['module_name']!r}")
    result = await flows.async_configure(result["flow_id"], {"name": "Steam Shower"})
    assert result["type"].value == "create_entry", result
    entry = result["result"]
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.LOADED, entry.state
    print(f"added through the dialog: {entry.title}")

    states = {s.entity_id: s.state for s in hass.states.async_all()}
    for name, value in sorted(states.items()):
        print(f"  {name:48s} {value}")
    assert len(states) == 10, "ten enabled at install; aroma and chroma disabled"
    assert states[STEAM] == "off"
    assert states[ROOM] == "unknown", "no room temperature without a session"
    assert states[FIRMWARE] == "MrSteam 90 v11.0"
    device = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)[0]
    print(f"device: {device.manufacturer}, {device.model}, software {device.sw_version}")

    try:
        await hass.services.async_call("switch", "turn_on", {"entity_id": STEAM}, blocking=True)
    except ServiceValidationError as err:
        print(f"start refused while 'may start' is off: {err}")
    else:
        raise AssertionError("a start was not refused")
    assert fake.writes == []

    options = hass.config_entries.options
    result = await options.async_init(entry.entry_id)
    result = await options.async_configure(
        result["flow_id"], {"max_minutes": 12, "max_temperature": 43.3, "may_start": True}
    )
    assert result["type"].value == "create_entry", result
    await hass.async_block_till_done()
    print(f"options: {dict(entry.options)}")

    await hass.services.async_call("switch", "turn_on", {"entity_id": STEAM}, blocking=True)
    writes = [(w.address, w.value) for w in fake.writes]
    assert writes == [(0x0100, 1), (0x0105, 12), (0x0108, 780)], writes
    await wait_for(lambda: state(hass, STEAM) == "on", "steam on")
    print(f"started from Home Assistant: writes {writes}, phase {state(hass, PHASE)}")
    fake.advance(60)
    await wait_for(lambda: state(hass, PHASE) == "heating", "heating")
    await hass.services.async_call(
        "number", "set_value", {"entity_id": MINUTES, "value": 8}, blocking=True
    )
    await wait_for(lambda: state(hass, MINUTES) == "8", "8 minutes")
    try:
        await hass.services.async_call(
            "number", "set_value", {"entity_id": MINUTES, "value": 20}, blocking=True
        )
    except ServiceValidationError:
        print("above the ceiling: refused")
    else:
        raise AssertionError("20 minutes were not refused")
    await hass.services.async_call("switch", "turn_off", {"entity_id": STEAM}, blocking=True)
    await wait_for(lambda: state(hass, PHASE) == "drain_pending", "drain pending")
    print(f"stopped: phase {state(hass, PHASE)}, minutes shown {state(hass, MINUTES)}")

    fake.set_room_temperature(523)  # 84.3 °F, 29.1 °C
    fake.wall_start(minutes=30)
    await wait_for(lambda: state(hass, MINUTES) == "30", "a wall session shown")
    await wait_for(lambda: state(hass, ROOM) != "unknown", "a room temperature")
    print(f"room temperature during the wall session: {float(state(hass, ROOM)):.1f}")
    fake.wall_stop()
    await wait_for(lambda: state(hass, STEAM) == "off", "wall stop")
    fake.advance(1)
    await wait_for(lambda: state(hass, ROOM) == "unknown", "no room temperature after off")
    print("a session at the wall control: shown, not policed")

    fake.silent = True
    await wait_for(lambda: state(hass, STEAM) == "unavailable", "unavailable")
    await hass.services.async_call("switch", "turn_on", {"entity_id": STEAM}, blocking=True)
    count = len(fake.writes)
    fake.silent = False
    await wait_for(lambda: state(hass, STEAM) == "off", "back")
    await asyncio.sleep(0.5)
    assert len(fake.writes) == count, "a command while unavailable was sent later"
    print("lost and found again; nothing queued")

    from custom_components.mrsteam_local.diagnostics import async_get_config_entry_diagnostics

    diagnostics = str(await async_get_config_entry_diagnostics(hass, entry)).lower()
    assert "00:00:5e:00:53:01" not in diagnostics
    assert "127.0.0.1" not in diagnostics
    print("diagnostics: MAC and host redacted")

    const.DEFAULT_PORT = fake.port
    result = await flows.async_init(
        DOMAIN,
        context={"source": "dhcp"},
        data=DhcpServiceInfo(ip="127.0.0.1", hostname="intouch2", macaddress="00005e005301"),
    )
    assert result["reason"] == "already_configured", result
    print("DHCP discovery of the same module: already configured")

    try:
        fake.answer_writes = False
        await hass.services.async_call("switch", "turn_on", {"entity_id": STEAM}, blocking=True)
    except HomeAssistantError as err:
        print(f"a start the unit does not confirm: {err}")
    finally:
        fake.answer_writes = True
    assert not fake.steam_on

    await hass.services.async_call("switch", "turn_on", {"entity_id": STEAM}, blocking=True)
    assert fake.steam_on
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not fake.steam_on, "unloading left a session Home Assistant started running"
    assert (fake.writes[-1].address, fake.writes[-1].value) == (0x0100, 0)
    count = len(fake.received)
    await asyncio.sleep(0.4)
    assert len(fake.received) == count, "still pinging after unload"
    print("unload turns off the session Home Assistant started, and ends the session")

    assert fake.violations == [], fake.violations
    for write in fake.writes:
        assert ALLOWED.get(write.address) == write.size, write
    print(f"writes the module saw: {sorted({hex(w.address) for w in fake.writes})}")


async def main() -> None:
    """Set everything up, run the session, take everything down."""
    config_dir = Path(tempfile.mkdtemp(prefix="ha-smoke-"))
    os.symlink(PROJECT / "custom_components", config_dir / "custom_components")
    sys.path.insert(0, str(config_dir))

    from custom_components.mrsteam_local import const

    # Short waits, as in the tests.
    const.TIMING = replace(
        const.TIMING,
        hello_timeout=0.2,
        ping_gate=1.0,
        ping_gate_interval=0.05,
        files_timeout=0.2,
        read_timeout=0.2,
        ping_interval=0.1,
        lost_after=0.5,
        reconnect_delays=(0.1, 0.2, 0.4),
        packs_timeout=0.2,
        off_interval=0.1,
        off_window=0.8,
        close_wait=2.0,
    )

    fake = FakeModule()
    await fake.start()
    hass = await bare_home_assistant(config_dir)
    print(f"Home Assistant {HA_VERSION}, Python {sys.version.split()[0]}")
    try:
        await session(hass, fake)
        print(f"ALL GOOD on Home Assistant {HA_VERSION}")
    finally:
        await hass.async_stop(force=True)
        await fake.stop()
        shutil.rmtree(config_dir, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
