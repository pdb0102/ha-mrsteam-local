"""Keeps the state of one steam shower and carries out commands.

The library's client (``intouch2/client.py``) holds the session with the
module: it pushes every change here, and the entities are told at once.

**Starting** (``async_turn_on``, DESIGN section 6):

1. "May start" must be on, or the start is refused.
2. The client refuses when the module is not connected, its structure files
   are unknown, or an error flag is set.
3. The client writes on (exactly once), then the minutes, then the
   temperature, each confirmed; if any error at all happens after on, an
   unconfirmed on included, it writes off again. If a push shows the steam
   off at the wall meanwhile, it stops writing and says so.

Around a start (DESIGN section 6): an off waits for the running start, then
goes out at once; a second on is ignored; other commands meanwhile fail at
once. An off goes out whatever the client believes about the connection.
**Restart, reload, unload**: a session this Home Assistant started (the
client remembers it, in memory only, and forgets it whenever the unit is seen
off, at a disconnect and after a failed start) is turned off before the
client closes, after a running start has finished (bounded; the whole close
stays under 15 s); sessions started at the wall control or by the app are
left alone. If that off is not confirmed at a reload, the next client of the
entry is told (``__init__.py``; for 30 s, never across a disable and a later
enable). A restart reaches the client through a
shutdown job, which Home Assistant runs while everything still works.

The minutes and temperature are this integration's values for the next
session, held here while the steam is off and kept across restarts. They
never exceed the ceilings: Home Assistant's options, capped by the unit's
own limits. The library's allow-list enforces the same ceilings again.

**No queued commands**: every command goes out at once or fails at once.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_MAX_MINUTES,
    CONF_MAX_TEMPERATURE_RAW,
    CONF_MAY_START,
    DEFAULT_MAX_MINUTES,
    DEFAULT_MAX_TEMPERATURE_RAW,
    DEFAULT_MAY_START,
    DOMAIN,
    LOGGER,
    TEMPOFLEX_END_WINDOW,
    TEMPOFLEX_LOCKOUT,
    TEMPOFLEX_WARM_UP,
)
from .intouch2 import layout
from .intouch2.client import (
    Busy,
    Intouch2Client,
    Intouch2Error,
    NotConnected,
    ReadOnly,
    StartFailed,
    StartRefused,
    StartStopped,
)
from .intouch2.layout import Status, WriteRefused

type MrSteamConfigEntry = ConfigEntry[MrSteamCoordinator]

# The clock for the TempoFlex rule (replaced in tests).
_now = time.monotonic

STEP_NAMES = {"on": "start", "minutes": "session minutes", "temperature": "target temperature"}


async def _cancel_and_wait(task: asyncio.Task[Any]) -> None:
    """Cancel a task and wait until it has really ended."""
    while not task.done():
        task.cancel()
        await asyncio.wait([task], timeout=1.0)


class MrSteamCoordinator(DataUpdateCoordinator[Status]):
    """The state of one steam shower, pushed by its module."""

    config_entry: MrSteamConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: MrSteamConfigEntry,
        client: Intouch2Client,
        store: Store[dict[str, int]],
    ) -> None:
        """Set up around a client that is already connected."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=None,  # the module pushes; the client resyncs
        )
        self.client = client
        self.mac: str = entry.unique_id or ""
        self.data = client.snapshot()
        self._store = store
        self._next_minutes = layout.UNIT_DEFAULT_MINUTES
        self._next_temperature = layout.UNIT_DEFAULT_TEMPERATURE
        self._run_task: asyncio.Task[None] | None = None
        self._remove_listener: Any = None
        # The TempoFlex rule (DESIGN section 6)
        self._was_on = self.data.steam_on
        self._our_start_at: float | None = None
        self._our_stop = False
        self._minutes_while_on = 0
        self.lockout_until: float | None = None
        self.apply_options()

    # -- options -----------------------------------------------------------------------

    @property
    def may_start(self) -> bool:
        """Home Assistant may start the steam shower."""
        return bool(self.config_entry.options.get(CONF_MAY_START, DEFAULT_MAY_START))

    @property
    def option_max_minutes(self) -> int:
        """The minutes ceiling as set in the options."""
        return int(self.config_entry.options.get(CONF_MAX_MINUTES, DEFAULT_MAX_MINUTES))

    @property
    def option_max_temperature(self) -> int:
        """The temperature ceiling as set in the options, raw."""
        return int(
            self.config_entry.options.get(CONF_MAX_TEMPERATURE_RAW, DEFAULT_MAX_TEMPERATURE_RAW)
        )

    @callback
    def apply_options(self) -> None:
        """Hand the ceilings to the library, which enforces them (and the hard caps) on every write."""
        self.client.set_ceilings(self.option_max_minutes, self.option_max_temperature)

    @property
    def minutes_max(self) -> int:
        """The minutes ceiling in force (options, capped by the unit)."""
        return self.client.limits().minutes_max or 0

    @property
    def temperature_min(self) -> int:
        """The unit's lowest temperature, raw."""
        return self.client.limits().temperature_min or 0

    @property
    def temperature_max(self) -> int:
        """The temperature ceiling in force, raw (options, capped by the unit)."""
        return self.client.limits().temperature_max or 0

    # -- values for the next session ---------------------------------------------------------

    async def async_load(self) -> None:
        """Read the next session's values; at first the lower of ceiling and unit default."""
        stored = await self._store.async_load() or {}
        self._next_minutes = int(
            stored.get("minutes", min(self.option_max_minutes, layout.UNIT_DEFAULT_MINUTES))
        )
        self._next_temperature = int(
            stored.get(
                "temperature",
                min(self.option_max_temperature, layout.UNIT_DEFAULT_TEMPERATURE),
            )
        )

    @property
    def next_minutes(self) -> int:
        """Minutes for the next session, within the ceiling."""
        return max(layout.MIN_MINUTES, min(self._next_minutes, self.minutes_max))

    @property
    def next_temperature(self) -> int:
        """Target temperature (raw) for the next session, within the ceiling."""
        return max(self.temperature_min, min(self._next_temperature, self.temperature_max))

    async def _save(self) -> None:
        await self._store.async_save(
            {"minutes": self._next_minutes, "temperature": self._next_temperature}
        )

    # -- life cycle -----------------------------------------------------------------------------

    @callback
    def async_start(self) -> None:
        """Follow the module's pushes and keep the session alive."""
        self._remove_listener = self.client.add_listener(self._client_changed)
        if self._run_task is None:
            self._run_task = self.config_entry.async_create_background_task(
                self.hass, self.client.run(), name=f"{DOMAIN} session {self.config_entry.title}"
            )
        # A restart does not unload the entry: Home Assistant's shutdown jobs
        # run first, while the session task still keeps the module answering.
        self.config_entry.async_on_unload(
            self.hass.async_add_shutdown_job(
                HassJob(self.client.close, f"{DOMAIN} end session {self.config_entry.title}")
            )
        )

    async def async_shutdown(self) -> None:
        """End the session with the module (unload, reload).

        The client is closed first, while the session task still keeps the
        module answering: it turns off a session this Home Assistant started,
        after a running start has finished (DESIGN section 6).
        """
        if self._remove_listener is not None:
            self._remove_listener()
            self._remove_listener = None
        await self.client.close()
        if (task := self._run_task) is not None:
            self._run_task = None
            await _cancel_and_wait(task)
        await super().async_shutdown()

    async def _async_update_data(self) -> Status:
        """Only used for a manual refresh: read the status block."""
        try:
            return await self.client.read_status()
        except Intouch2Error as err:
            raise UpdateFailed(f"Cannot read the steam shower: {err}") from err

    @property
    def available(self) -> bool:
        """The module answers."""
        return self.client.connected

    @callback
    def _client_changed(self) -> None:
        status = self.client.snapshot()
        self._follow_session(status)
        self.async_set_updated_data(status)

    @callback
    def _follow_session(self, status: Status) -> None:
        """Note the end of a session that this integration started (TempoFlex rule)."""
        if status.steam_on:
            self._minutes_while_on = status.minutes
        elif self._was_on and self._our_start_at is not None:
            elapsed = _now() - self._our_start_at
            low, high = TEMPOFLEX_END_WINDOW
            if (
                not self._our_stop
                and low <= elapsed <= high
                and self._minutes_while_on * 60 > TEMPOFLEX_WARM_UP
            ):
                self.lockout_until = _now() + TEMPOFLEX_LOCKOUT
                LOGGER.info(
                    "%s ended %d s after Home Assistant started it, with time left: taken for "
                    "the TempoFlex's end of an untouched warm-up. Remote starts are likely "
                    "refused for 30 minutes",
                    self.config_entry.title,
                    elapsed,
                )
            self._our_start_at = None
            self._our_stop = False
        self._was_on = status.steam_on

    @property
    def in_tempoflex_lockout(self) -> bool:
        """Within 30 minutes after an untouched warm-up that this integration started."""
        return self.lockout_until is not None and _now() < self.lockout_until

    @property
    def lockout_seconds_left(self) -> int:
        """Seconds of the likely TempoFlex lockout still to run (0 if none)."""
        if self.lockout_until is None:
            return 0
        return max(0, round(self.lockout_until - _now()))

    # -- commands ------------------------------------------------------------------------------------

    async def async_turn_on(self) -> None:
        """Start the steam with the next session's values (DESIGN section 6)."""
        if not self.may_start:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="may_start_off",
                translation_placeholders={"name": self.config_entry.title},
            )
        try:
            # False: already on, or a start is already running (then this one
            # is ignored, logged by the client, and never sent).
            started = await self.client.start_session(self.next_minutes, self.next_temperature)
        except Busy as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="busy") from err
        except StartRefused as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=f"start_refused_{err.reason}",
                translation_placeholders={"flags": self._error_text()},
            ) from err
        except WriteRefused as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="value_refused",
                translation_placeholders={"error": str(err)},
            ) from err
        except StartStopped as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="start_stopped_elsewhere"
            ) from err
        except StartFailed as err:
            if err.step == "on" and self.in_tempoflex_lockout:
                key = "start_refused_tempoflex"
            elif err.off_confirmed:
                key = "start_failed"
            else:
                key = "start_failed_off_unconfirmed"
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=key,
                translation_placeholders={"step": STEP_NAMES[err.step]},
            ) from err
        if started:
            self._our_start_at = _now()
            self._our_stop = False
            self.lockout_until = None

    async def async_turn_off(self) -> None:
        """Stop the steam. Not subject to "may start".

        During a start from here it waits for the start to end (normally 1-3 s),
        then goes out at once. It goes out whatever the client believes about
        the connection, and is sent again until the unit shows off (bounded).
        """
        self._our_stop = True
        await self._command(self.client.stop_session())

    async def async_set_minutes(self, minutes: int) -> None:
        """While on: change the session. While off: the next session's minutes."""
        if self.data.steam_on:
            await self._command(self.client.write(layout.MINUTES, minutes))
            return
        if not layout.MIN_MINUTES <= minutes <= self.minutes_max:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="value_refused",
                translation_placeholders={
                    "error": f"minutes {minutes} outside {layout.MIN_MINUTES}..{self.minutes_max}"
                },
            )
        self._next_minutes = minutes
        await self._save()
        self.async_update_listeners()

    async def async_set_temperature(self, raw: int) -> None:
        """While on: change the session. While off: the next session's temperature."""
        if self.data.steam_on:
            await self._command(self.client.write(layout.TARGET_TEMPERATURE, raw))
            return
        if not self.temperature_min <= raw <= self.temperature_max:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="value_refused",
                translation_placeholders={
                    "error": f"temperature {raw} outside "
                    f"{self.temperature_min}..{self.temperature_max}"
                },
            )
        self._next_temperature = raw
        await self._save()
        self.async_update_listeners()

    async def async_set_request(self, address: int, on: bool) -> None:
        """Aroma or chroma: only while the steam is on."""
        if not self.data.steam_on:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="steam_off")
        await self._command(self.client.write(address, 1 if on else 0))

    async def _command(self, write: Any) -> None:
        """Send one command now, or fail now. Nothing is kept for later."""
        try:
            await write
        except NotConnected as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="not_connected"
            ) from err
        except ReadOnly as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="start_refused_read_only"
            ) from err
        except Busy as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="busy") from err
        except WriteRefused as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="value_refused",
                translation_placeholders={"error": str(err)},
            ) from err
        except Intouch2Error as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    def _error_text(self) -> str:
        names = self.data.error_names
        return ", ".join(names) if names else "none"
