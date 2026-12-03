"""Mr. Steam (local): a steam generator's SteamLinx module, on the local network.

The module is a Gecko in.touch2 board; it speaks UDP on port 10022 with no
login. ``intouch2/`` is a small library for it (no Home Assistant imports);
this package is the Home Assistant part. Not made or supported by Mr. Steam
or Gecko Alliance.

What may be written is decided in ``intouch2/layout.py`` (the allow-list) and
enforced in ``intouch2/client.py``; the start sequence is in
``intouch2/client.py`` (``start_session``) and ``coordinator.py``.
"""

from __future__ import annotations

import time

from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store

from . import const
from .const import (
    CONF_MAX_MINUTES,
    CONF_MAX_TEMPERATURE_RAW,
    DEFAULT_MAX_MINUTES,
    DEFAULT_MAX_TEMPERATURE_RAW,
    DEFAULT_PORT,
    DOMAIN,
    HAND_OVER_SECONDS,
    PLATFORMS,
    STARTED_HERE,
    STORE_VERSION,
)
from .coordinator import MrSteamConfigEntry, MrSteamCoordinator
from .intouch2 import layout
from .intouch2.client import ConnectError, Intouch2Client, NotMrSteam, WrongModule

# The clock for the hand-over across a reload (replaced in tests).
_now = time.monotonic


def _store(hass: HomeAssistant, entry: MrSteamConfigEntry) -> Store[dict[str, int]]:
    return Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}")


def _issue_id(entry: MrSteamConfigEntry) -> str:
    return f"unknown_layout_{entry.entry_id}"


async def async_setup_entry(hass: HomeAssistant, entry: MrSteamConfigEntry) -> bool:
    """Connect to the module, then add the entities."""
    if entry.unique_id is None:
        raise ConfigEntryError("This entry has no MAC address; remove it and add the module again")
    options = entry.options
    # A session that the previous client of this entry started and could not
    # turn off when it closed for a reload (DESIGN section 6). Taken once and
    # honoured for HAND_OVER_SECONDS only: if this setup fails or comes later,
    # it is forgotten (when in doubt, not ours). The client believes it only
    # if its first connect finds the steam on.
    handed_at = hass.data.setdefault(STARTED_HERE, {}).pop(entry.entry_id, None)
    handed_over = handed_at is not None and _now() - handed_at <= HAND_OVER_SECONDS
    client = Intouch2Client(
        entry.data[CONF_HOST],
        entry.data.get(CONF_PORT, DEFAULT_PORT),
        expected_mac=entry.unique_id,
        minutes_ceiling=int(options.get(CONF_MAX_MINUTES, DEFAULT_MAX_MINUTES)),
        temperature_ceiling=int(options.get(CONF_MAX_TEMPERATURE_RAW, DEFAULT_MAX_TEMPERATURE_RAW)),
        timing=const.TIMING,
        started_by_us=handed_over,
    )
    try:
        module = await client.connect()
    except WrongModule as err:
        await client.close()
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="wrong_module",
            translation_placeholders={"host": entry.data[CONF_HOST]},
        ) from err
    except NotMrSteam as err:
        await client.close()
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="not_mrsteam") from err
    except ConnectError as err:
        await client.close()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"host": entry.data[CONF_HOST]},
        ) from err

    if module.known_layout:
        ir.async_delete_issue(hass, DOMAIN, _issue_id(entry))
    else:
        # Read only; ask the owner for a diagnostics dump (DESIGN section 4).
        ir.async_create_issue(
            hass,
            DOMAIN,
            _issue_id(entry),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="unknown_layout",
            translation_placeholders={
                "name": entry.title,
                "files": ", ".join(module.files),
                "known": ", ".join(layout.KNOWN_FILES),
            },
        )

    coordinator = MrSteamCoordinator(hass, entry, client, _store(hass, entry))
    try:
        await coordinator.async_load()
        entry.runtime_data = coordinator
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await client.close()
        raise
    coordinator.async_start()
    entry.async_on_unload(entry.add_update_listener(_entry_updated))
    return True


async def _entry_updated(hass: HomeAssistant, entry: MrSteamConfigEntry) -> None:
    """The entry changed.

    A new address (DHCP discovery, or the dialog run again): reconnect by
    reloading, which goes through unloading and so turns off a session this
    Home Assistant started; if that off is not confirmed (the module no
    longer answers at the old address), the new client is told that the
    session is ours. New ceilings or "may start": in force at once, without
    reconnecting.
    """
    coordinator = entry.runtime_data
    client = coordinator.client
    address = (entry.data[CONF_HOST], entry.data.get(CONF_PORT, DEFAULT_PORT))
    if address != (client.host, client.port):
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return
    coordinator.apply_options()
    coordinator.async_update_listeners()


async def async_unload_entry(hass: HomeAssistant, entry: MrSteamConfigEntry) -> bool:
    """Remove the entities and end the session.

    Closing turns off a session this Home Assistant started. If the unit did
    not show that off, the session is still ours: remembered for the next
    client of this entry, in memory only, for a reload only. Never when the
    entry is being disabled (its next setup is a later enable, after which a
    running session may be anyone's), and the next setup honours it for
    HAND_OVER_SECONDS only (DESIGN section 6).
    """
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        coordinator = entry.runtime_data
        await coordinator.async_shutdown()
        started_here = hass.data.setdefault(STARTED_HERE, {})
        if coordinator.client.started_by_us and entry.disabled_by is None:
            started_here[entry.entry_id] = _now()
        else:
            started_here.pop(entry.entry_id, None)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: MrSteamConfigEntry) -> None:
    """Forget the next session's values, any notice, and a session started here."""
    await _store(hass, entry).async_remove()
    ir.async_delete_issue(hass, DOMAIN, _issue_id(entry))
    hass.data.get(STARTED_HERE, {}).pop(entry.entry_id, None)
