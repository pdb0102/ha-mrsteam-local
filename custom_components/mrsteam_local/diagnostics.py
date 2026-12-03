"""Diagnostics: what an owner of another firmware can send us.

The MAC and the host are redacted. The raw status and config blocks are
included: they hold no address, MAC or serial.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .coordinator import MrSteamConfigEntry
from .intouch2 import layout

TO_REDACT = {CONF_HOST, "mac", "unique_id"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: MrSteamConfigEntry
) -> dict[str, Any]:
    """Everything needed to read another unit's bytes."""
    coordinator = entry.runtime_data
    client = coordinator.client
    status = client.snapshot()
    module = client.module
    return {
        "entry": {
            "title": entry.title,
            "unique_id": REDACTED,
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "module": {
            "mac": REDACTED,
            "name": module.name if module else None,
            "structure_files": list(module.files) if module else None,
            "known_layout": module.known_layout if module else None,
        },
        "connected": client.connected,
        "session_started_here": client.started_by_us,
        "status_block": client.block(layout.STATUS_START, layout.STATUS_LENGTH).hex(" "),
        "config_block": client.block(layout.CONFIG_START, layout.CONFIG_LENGTH).hex(" "),
        "decoded": {
            "firmware": status.firmware,
            "versions": status.versions.hex(" "),
            "steam": status.steam,
            "aroma": status.aroma,
            "chroma": status.chroma,
            "minutes": status.minutes,
            "target_temperature": status.target_temperature,
            "minutes_left": status.minutes_left,
            "flags": f"0x{status.flags:02x}",
            "outputs": f"0x{status.outputs:02x}",
            "errors": f"0x{status.errors:04x}",
            "error_names": status.error_names,
            "phase": status.phase,
            "unit_max_minutes": status.unit_max_minutes,
            "unit_min_temperature": status.unit_min_temperature,
            "unit_max_temperature": status.unit_max_temperature,
        },
        "limits": asdict(client.limits()),
        "next_session": {
            "minutes": coordinator.next_minutes,
            "temperature": coordinator.next_temperature,
        },
        "tempoflex_lockout_seconds_left": coordinator.lockout_seconds_left,
        "stats": asdict(client.stats),
    }
