"""One asyncio UDP session with one SteamLinx module.

How a session runs (DESIGN.md sections 4 and 6):

1. ``connect()``: HELLO, then ping until answered (the module ignores a client
   until it has answered that client's ping), then SFILE, then read the status
   block (0x0100 x 82) and the config block (0x0000 x 18). Only then is the
   client ``connected``.
2. ``run()`` keeps it so: a ping every 3 s, the status block read again every
   5 minutes (bytes that changed without a push are logged and counted), and
   when no ping has been answered for 15 s the client is no longer connected.
   It then connects again after 5 s, backing off to 60 s; never while an off
   of this client is going out (a new connection changes the client id).
3. **Answers reach every client** (DESIGN 4.8): a read is assembled from
   chunks that may answer another client's read (a chunk carries no address),
   so it is accepted only with the length asked for and, for the status block
   of the known layout, its fixed bytes. **A read never overrides a byte that
   a push reported after the read was asked for.** PACKS confirms nothing.
   **Decisions rest on pushes** (DESIGN 4.9): "the steam went off by other
   hands" is believed from a push of 0x0100 = 0 only. **A read that would
   change a byte already known** (the latest push about on/off above all) **is
   believed only when the next read shows the same**: a read answer carries
   no sequence, so a late answer of an older read can arrive as the answer
   to a newer one, and a chunk of another client's read can stand in for a
   lost one of ours. Reads get five tries (DESIGN 4.10).
4. ``write()`` checks the allow-list (``layout.check_write``, with the hard
   caps) before every send, sends, waits up to 2 s for the push that shows
   the value, else reads it back. **A write counts as confirmed once the unit
   shows the value after the send** (a value shown and changed again at once
   still counts). Up to 3 sends. **On is sent exactly once** (DESIGN 6).
5. **Nothing waits to be sent later.** One command of this client goes out at
   a time; another command meanwhile fails at once (``Busy``), and a write
   while not connected fails at once. The exceptions are deliberate: an off
   (``stop_session``) waits for the command going out, above all a start
   sequence (normally 1-3 s), then goes out at once; and a second start while
   a start is running is ignored (logged, never sent).
6. ``start_session()`` is the start sequence, in a task of its own so that a
   caller that gives up does not interrupt it: on (once), then the minutes,
   then the temperature, each confirmed. If a push shows the steam off by
   other hands meanwhile, it stops writing and reports it (``StartStopped``).
   Any other error at all after on was sent, an unconfirmed on included,
   leads to an off (``StartFailed``).
7. **An off is always safe** (``stop_session``, after a failed start, at
   close): it goes out whatever ``connected`` says, as long as there is a
   socket and a module to send to, and is sent again every ``off_interval``
   until the unit shows off, for at most ``off_window``. It is sent first and
   on time: the read-back runs beside the sends, so a read waiting for its
   answer or for another read never delays a repeat, and a push showing off
   ends it at once.
8. **"Ours"** (memory only): this client started the running session, from
   the moment the unit shows our on. It is forgotten whenever the unit is
   seen off, at a disconnect, and after a failed start; when in doubt a
   running session is not ours (DESIGN section 6). A predecessor's session
   can be handed over across a reload (``started_by_us``); it is believed only
   if the first connect finds the steam on. **Once closing has begun, "ours"
   is settled**: a connection lost during the close does not clear it.
9. ``close()`` ends the session. A running start sequence may finish (at most
   ``close_wait``; then it is stopped, which turns the steam off); a session
   that was ours when the close began (or that the running start made ours)
   is turned off; then the client closes. The whole close stays under
   ``close_wait + off_window`` (11 s; Home Assistant allows 20). Sessions
   started at the wall control or by the app are left alone.

With structure files other than ``MrSt_C03.xml``/``MrSt_S03.xml`` the client
reads but refuses every write.

Standard library only; no Home Assistant imports.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
import contextlib
from dataclasses import dataclass, field
import logging
import uuid

from . import layout, wire
from .layout import WriteRefused

LOGGER = logging.getLogger(__name__)


# -- errors -------------------------------------------------------------------------


class Intouch2Error(Exception):
    """Something did not work with the module."""


class ConnectError(Intouch2Error):
    """The module could not be reached or did not answer as expected."""


class WrongModule(ConnectError):
    """Another module (another MAC) answers at this address."""


class NotMrSteam(ConnectError):
    """The module's structure files are not a Mr. Steam pack (a hot tub, say)."""


class NotConnected(Intouch2Error):
    """A command while the module is not connected. Nothing was sent."""


class ReadOnly(Intouch2Error):
    """The byte layout is unknown, so nothing is written. Nothing was sent."""


class ReadFailed(Intouch2Error):
    """A read got no complete answer."""


class WriteFailed(Intouch2Error):
    """A write was not confirmed after all tries."""


class Busy(Intouch2Error):
    """Another command of this client is going out. Nothing was sent, and nothing will be."""


class SteamWentOff(Intouch2Error):
    """A push showed the steam off by other hands while a write for the running session went out.

    Nothing more was sent.
    """


class StartRefused(Intouch2Error):
    """A start that was not attempted. Nothing was sent.

    ``reason``: ``not_connected``, ``read_only`` or ``unit_problem``.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class StartStopped(Intouch2Error):
    """The steam went off by other hands during the start sequence.

    A push showed the steam off after the unit had shown our on: the wall
    control or the app turned it off. The sequence stopped writing; no off
    was sent, as none was needed. ``step``: ``minutes`` or ``temperature``,
    the write that was next or going out.
    """

    def __init__(self, step: str) -> None:
        super().__init__(f"the steam went off by other hands during the start ({step})")
        self.step = step


class StartFailed(Intouch2Error):
    """A start that failed after on was sent; off was written afterwards.

    ``step``: ``on``, ``minutes`` or ``temperature``, the write that failed
    (``on``: the unit did not show on; it was sent once).
    ``off_confirmed``: whether the unit showed the off that followed.
    """

    def __init__(self, step: str, cause: BaseException, off_confirmed: bool) -> None:
        super().__init__(f"start failed at {step}: {cause}")
        self.step = step
        self.cause = cause
        self.off_confirmed = off_confirmed


# -- settings and records ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Timing:
    """All waiting times, in seconds. The tests shrink them."""

    hello_timeout: float = 1.0  # per HELLO try
    hello_tries: int = 3
    ping_gate: float = 6.0  # how long to ping before giving up at connect
    ping_gate_interval: float = 0.5
    files_timeout: float = 2.0
    files_tries: int = 3
    read_timeout: float = 2.0  # per read try
    # DESIGN 4.10: on the reference unit 15 % of reads failed when asked every
    # 1.4 s, about 1.6 % at one every 10 s; never more than two in a row.
    read_tries: int = 5
    ping_interval: float = 3.0
    lost_after: float = 15.0
    resync_interval: float = 300.0
    reconnect_delays: tuple[float, ...] = (5.0, 10.0, 20.0, 40.0, 60.0)
    # After a write: how long to wait for the push that shows it (DESIGN 4.6,
    # "up to 2 s for PACKS"; PACKS itself confirms nothing), then read back.
    packs_timeout: float = 2.0
    write_tries: int = 3
    # An off is sent again until the unit shows off, for at most off_window;
    # after each send it waits off_interval for the push, then reads back.
    off_interval: float = 1.0
    off_window: float = 8.0
    # At close: how long a running start sequence may still take before it is
    # stopped (which turns the steam off). With off_window this keeps the
    # whole close under 15 s; Home Assistant gives its shutdown jobs 20 s.
    close_wait: float = 3.0


@dataclass(frozen=True, slots=True)
class ModuleInfo:
    """Who answered: from HELLO and SFILE."""

    mac: str
    name: str
    files: tuple[str, ...]

    @property
    def is_mrsteam(self) -> bool:
        """A Mr. Steam pack (not a hot tub)."""
        return layout.is_mrsteam(self.files)

    @property
    def known_layout(self) -> bool:
        """The byte layout this library knows."""
        return layout.is_known_layout(self.files)


@dataclass(slots=True)
class Stats:
    """Counters for diagnostics."""

    connects: int = 0
    losses: int = 0
    pushes: int = 0
    reads: int = 0
    read_retries: int = 0
    reads_doubted: int = 0  # whole reads against what was known, held until a second agreed
    resyncs: int = 0
    silent_changes: int = 0
    writes_sent: int = 0
    writes_confirmed: int = 0
    writes_failed: int = 0
    writes_refused: int = 0
    packs: int = 0  # counted only: PACKS confirms nothing
    starts_ignored: int = 0
    foreign_datagrams: int = 0
    malformed_datagrams: int = 0
    last_silent_change: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _Watch:
    """A write going out, and whether the unit has shown its value since the first send."""

    address: int
    size: int
    value: int
    mark: int  # message number when it was first sent
    seen: bool = False
    starts_session: bool = False  # our on: once shown, the session is ours


class _PendingRead:
    """The chunks of one read, assembled only from one whole answer that fits.

    Answers reach every client (DESIGN 4.8), so chunks of other clients' reads
    arrive here too, and a chunk carries no address. The module sends one
    answer's chunks one after the other: chunk 0 begins a chain, and each
    further chunk must be the one the chain names next. A chain that ends is
    this read only with exactly the length asked for and ``accept`` (the
    status block's fixed bytes); otherwise it answered another client, and
    the next chain is awaited. Chunks of different chains are never mixed.
    """

    def __init__(self, length: int, accept: Callable[[bytes], bool]) -> None:
        self.length = length
        self._accept = accept
        self._chain: list[wire.Chunk] = []
        self._size = 0
        self.received: list[int] = []  # chunk indexes as they came (for the log)
        self.result: bytes | None = None
        self.incomplete = False  # our last chunk came and one before it is missing

    def add(self, chunk: wire.Chunk) -> None:
        if self.result is not None:
            return
        self.received.append(chunk.index)
        if chunk.index == 0:
            self._chain, self._size = [], 0
        elif not self._chain or chunk.index != self._chain[-1].next_index:
            # It does not follow: a chunk before it was lost, or this answer
            # began before the read was asked.
            self._chain, self._size = [], 0
            if (
                chunk.next_index == 0
                # the last chunk of a read of this length, as the module cuts it
                and chunk.index * wire.CHUNK_SIZE + len(chunk.data) == self.length
            ):
                self.incomplete = True
            return
        self._chain.append(chunk)
        self._size += len(chunk.data)
        if self._size > self.length:
            self._chain, self._size = [], 0  # longer than this read: another client's
            return
        if chunk.next_index != 0:
            return
        data = b"".join(part.data for part in self._chain)
        self._chain, self._size = [], 0
        if len(data) == self.length and self._accept(data):
            self.result = data


def _any_length(data: bytes) -> bool:
    return True


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, client: Intouch2Client) -> None:
        self._client = client

    def datagram_received(self, data: bytes, addr: tuple[str | int, ...]) -> None:
        self._client._received(data)  # noqa: SLF001 - the protocol is the client's own part

    def error_received(self, exc: Exception) -> None:
        LOGGER.debug("UDP error from %s: %s", self._client.host, exc)


# -- the probe used by the set-up dialog ------------------------------------------------------


async def probe(host: str, port: int = wire.PORT, *, timing: Timing | None = None) -> ModuleInfo:
    """HELLO, ping, SFILE: who answers at this address. Reads and writes nothing."""
    client = Intouch2Client(host, port, timing=timing)
    try:
        return await client.handshake()
    finally:
        await client.close()


# -- the client ------------------------------------------------------------------------------------


class Intouch2Client:
    """One session with one module."""

    def __init__(
        self,
        host: str,
        port: int = wire.PORT,
        *,
        expected_mac: str | None = None,
        minutes_ceiling: int = layout.DEFAULT_MINUTES_CEILING,
        temperature_ceiling: int = layout.DEFAULT_TEMPERATURE_CEILING,
        timing: Timing | None = None,
        started_by_us: bool = False,
    ) -> None:
        """``started_by_us``: a predecessor of this client (before a reload) started
        the session that may still be running and could not turn it off. Believed
        only if the first connect finds the steam on (memory only).
        """
        self.host = host
        self.port = port
        self.expected_mac = wire.normalize_mac(expected_mac) if expected_mac else None
        self.timing = timing or Timing()
        self.minutes_ceiling = minutes_ceiling
        self.temperature_ceiling = temperature_ceiling
        self.module: ModuleInfo | None = None
        self.connected = False
        self.stats = Stats()

        self._transport: asyncio.DatagramTransport | None = None
        self._client_id = b""
        self._spa_id: bytes | None = None
        self._hello: wire.Hello | None = None
        self._files: tuple[str, ...] | None = None
        self._seq = 0
        self._memory: dict[int, int] = {}
        # Message numbers count pushes received, reads asked and writes sent.
        self._message_number = 0
        self._told: dict[int, int] = {}  # address → number of the push or read that last told it
        self._pushed: dict[int, int] = {}  # address → number of the last push for it
        self._steam_push: tuple[int, int] | None = (
            None  # (number, value) of the last push of 0x0100
        )
        # The bytes the last whole read would have changed (address → value):
        # believed only if the next read shows the same (DESIGN 4.9).
        self._doubted: dict[int, int] = {}
        self._status_known = False
        self._config_known = False
        # The room temperature words count as a reading only once they have
        # been seen to change while the steam is on (DESIGN section 6): the
        # unit can keep the last reading of a session that ended.
        self._room_live = False
        self._room_at_rest: int | None = None  # the words while off or not connected
        self._ping_answers = 0
        self._last_ping_answer: float | None = None
        self._resync_soon = False
        self._read: _PendingRead | None = None
        self._read_lock = asyncio.Lock()
        self._waiters: list[asyncio.Future[None]] = []
        self._listeners: list[Callable[[], None]] = []
        self._tasks: set[asyncio.Task[object]] = set()
        self._closed = False
        self._closing = False
        self._ours_at_close = False  # "ours" when close() was first called
        self._close_task: asyncio.Task[None] | None = None
        # One command at a time: the slot is taken while a write, an off or a
        # start sequence goes out, and given back when it ends.
        self._busy: asyncio.Future[None] | None = None
        self._sequence: asyncio.Task[bool] | None = None
        self._sequence_offing = False  # the sequence failed and its off is going out
        self._watches: list[_Watch] = []
        # This client started the session that is running (memory only).
        self._session_ours = False
        self._inherited_ours = started_by_us

    # -- what is known ----------------------------------------------------------------------

    @property
    def writable(self) -> bool:
        """Writes are possible at all: the byte layout is the known one."""
        return self.module is not None and self.module.known_layout

    @property
    def status_known(self) -> bool:
        """The status block has been read at least once."""
        return self._status_known

    def snapshot(self) -> layout.Status:
        """The blocks as last told by the module, decoded."""
        return layout.decode(
            self._memory, config_known=self._config_known, room_live=self._room_live
        )

    def block(self, start: int, length: int) -> bytes:
        """Raw bytes as last told by the module (for diagnostics)."""
        return bytes(self._memory.get(start + i, 0) for i in range(length))

    @property
    def started_by_us(self) -> bool:
        """The running session was started by this client, as far as it can tell (rule 2)."""
        return self._session_ours

    def unit_limits(self) -> layout.Limits:
        """The unit's own limits, as it reports them.

        None where not read whole yet, or where they make no sense (0, 0xFFFF,
        a minimum above the maximum): then nothing depending on them is written.
        """
        status = self.snapshot()
        minutes = status.unit_max_minutes
        minutes_max = minutes if self._status_known and layout.plausible_limit(minutes) else None
        low, high = status.unit_min_temperature, status.unit_max_temperature
        if (
            self._config_known
            and low is not None
            and high is not None
            and layout.plausible_limit(low)
            and layout.plausible_limit(high)
            and low <= high
        ):
            return layout.Limits(minutes_max, low, high)
        return layout.Limits(minutes_max, None, None)

    def limits(self) -> layout.Limits:
        """The ranges in force: Home Assistant's ceilings, capped by the unit's own and the hard caps."""
        unit = self.unit_limits()
        minutes_max = (
            None
            if unit.minutes_max is None
            else min(self.minutes_ceiling, unit.minutes_max, layout.HARD_MAX_MINUTES)
        )
        if unit.temperature_max is None:
            return layout.Limits(minutes_max, None, None)
        temperature_max = min(
            self.temperature_ceiling, unit.temperature_max, layout.HARD_MAX_TEMPERATURE
        )
        return layout.Limits(minutes_max, unit.temperature_min, temperature_max)

    def set_ceilings(self, minutes: int, temperature: int) -> None:
        """Home Assistant's ceilings: most minutes, highest temperature (raw)."""
        self.minutes_ceiling = minutes
        self.temperature_ceiling = temperature

    def add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call ``listener()`` whenever a byte or the connection changes."""
        self._listeners.append(listener)

        def remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return remove

    # -- life cycle -------------------------------------------------------------------------------

    async def handshake(self) -> ModuleInfo:
        """HELLO, the ping gate and SFILE. Raises ConnectError."""
        await self._open()
        self._client_id = b"IOS" + str(uuid.uuid4()).encode("ascii")
        if self.expected_mac is None:
            # Whoever answers here. A client that knows its module keeps its
            # address, so that an off can still go out while it reconnects.
            self._spa_id = None
        self._hello = None
        self._files = None
        loop = asyncio.get_running_loop()

        for _ in range(self.timing.hello_tries):
            self._send_raw(wire.build_hello())
            if await self._wait_for(lambda: self._hello is not None, self.timing.hello_timeout):
                break
        hello = self._hello
        if hello is None:
            raise ConnectError(f"no answer to HELLO from {self.host}")
        if self.expected_mac is not None and hello.mac != self.expected_mac:
            raise WrongModule(f"{self.host} is another module")
        self._spa_id = hello.spa_id

        answers = self._ping_answers
        deadline = loop.time() + self.timing.ping_gate
        while self._ping_answers == answers:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise ConnectError(f"{self.host} answers no ping")
            self._send(wire.build_ping())
            await self._wait_for(
                lambda: self._ping_answers > answers,
                min(self.timing.ping_gate_interval, remaining),
            )

        for _ in range(self.timing.files_tries):
            self._send(wire.build_files_request(self._next_seq()))
            if await self._wait_for(lambda: self._files is not None, self.timing.files_timeout):
                break
        if self._files is None:
            raise ConnectError(f"{self.host} names no structure files")
        self.module = ModuleInfo(mac=hello.mac, name=hello.name, files=self._files)
        return self.module

    async def connect(self) -> ModuleInfo:
        """Handshake, then read both blocks. Raises ConnectError."""
        self._set_connected(False)
        # A handed-over session counts at the first connect only (rule 2).
        inherited, self._inherited_ours = self._inherited_ours, False
        module = await self.handshake()
        if not module.is_mrsteam:
            raise NotMrSteam(f"structure files {module.files} are not a Mr. Steam pack")
        if not module.known_layout:
            LOGGER.warning(
                "The module at %s names structure files %s; this integration knows %s. "
                "It will only read",
                self.host,
                ",".join(module.files),
                ",".join(layout.KNOWN_FILES),
            )
        try:
            await self._read_block(layout.STATUS_START, layout.STATUS_LENGTH)
            self._status_known = True
            await self._read_block(layout.CONFIG_START, layout.CONFIG_LENGTH)
            self._config_known = True
        except ReadFailed as err:
            raise ConnectError(f"{self.host} did not answer a read") from err
        self._last_ping_answer = asyncio.get_running_loop().time()
        self.stats.connects += 1
        if inherited and module.known_layout and self.snapshot().steam_on:
            self._session_ours = True
            LOGGER.info(
                "%s is still running the session started here before the reload; "
                "it is turned off at the next close",
                self.host,
            )
        self._set_connected(True)
        return module

    async def run(self) -> None:
        """Stay connected until closed or cancelled: keep alive, resync, reconnect."""
        delays = self.timing.reconnect_delays
        failures = 0
        while not self._closed:
            if self.connected:
                await self._keep_alive()
                failures = 0
            else:
                if self._closing:
                    return  # no new connection while closing
                # An off of this client may be going out while it is not
                # connected; a new connection would change the client id.
                await self._command_done()
                try:
                    await self.connect()
                except (ConnectError, NotConnected) as err:  # NotConnected: closed meanwhile
                    LOGGER.debug("Connecting to %s failed: %s", self.host, err)
                else:
                    failures = 0
                    continue
            if self._closed or self._closing:
                break
            delay = delays[min(failures, len(delays) - 1)]
            failures += 1
            await asyncio.sleep(delay)

    async def close(self) -> None:
        """End the session, first turning off a session that this client started.

        A running start sequence may finish (at most ``timing.close_wait``; it
        is then stopped, which turns the steam off). Then, if the running
        session is ours (rule 2), off is sent, and sent again until the unit
        shows it (at most ``timing.off_window``), whatever ``connected`` says.
        Sessions started at the wall control or by the app are left alone.
        Then the client closes; listeners are not called. Calling it again, or
        meanwhile, waits for the same close.

        "Ours" is decided when the close begins (DESIGN 6): a connection lost
        during the close neither clears it nor stops the off, so that after a
        close whose off the unit did not show, ``started_by_us`` still says
        so (for the next client of a reload).
        """
        if self._close_task is None:
            self._closing = True
            self._ours_at_close = self._session_ours
            self._close_task = asyncio.get_running_loop().create_task(self._close())
        await asyncio.shield(self._close_task)

    async def _close(self) -> None:
        self._closing = True
        try:
            if not self._closed:
                # A resync gives way: the off reads back too.
                for task in list(self._tasks):
                    task.cancel()
                await self._end_own_session()
        finally:
            self._closed = True
            self._listeners.clear()
            self.connected = False
            tasks = list(self._tasks)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if self._transport is not None:
                self._transport.close()
                self._transport = None
            self._notify()

    async def _end_own_session(self) -> None:
        """At close: let our start finish (bounded), then turn our session off (bounded)."""
        loop = asyncio.get_running_loop()
        timing = self.timing
        end = loop.time() + timing.close_wait + timing.off_window
        ours = self._ours_at_close  # decided when the close began
        sequence = self._sequence
        if sequence is not None:
            LOGGER.debug("Closing: waiting for the start of %s to end", self.host)
            _, pending = await asyncio.wait({sequence}, timeout=timing.close_wait)
            if pending:
                if not self._sequence_offing:
                    LOGGER.warning(
                        "The start of %s was still running %g s into closing; stopping it, "
                        "which turns the steam off",
                        self.host,
                        timing.close_wait,
                    )
                    sequence.cancel()
                # Its off is going out now, and is itself bounded by off_window.
                _, pending = await asyncio.wait(
                    {sequence}, timeout=max(0.0, end - loop.time()) + 0.1
                )
                if pending:
                    LOGGER.warning("The start of %s did not end in time; closing", self.host)
                    sequence.cancel()
            # The running start decides for the session it started: ours once
            # the unit showed our on; not after it failed (its own off went
            # out) or the wall turned it off. A lost connection does not
            # count while closing (_set_connected).
            ours = self._session_ours
        if not ours:
            return
        LOGGER.info("Closing: turning off the session that was started here on %s", self.host)
        try:
            await self._off_until_shown(max(0.0, min(timing.off_window, end - loop.time())))
        except (Intouch2Error, WriteRefused) as err:
            LOGGER.warning(
                "Could not turn %s off while closing (%s); the unit's own timer ends the session",
                self.host,
                err,
            )

    # -- reading ------------------------------------------------------------------------------------

    async def read_status(self) -> layout.Status:
        """Read the status block now."""
        if self._closed or self._closing or not self.connected:
            raise NotConnected("not connected")
        await self._read_block(layout.STATUS_START, layout.STATUS_LENGTH)
        return self.snapshot()

    def _read_accepts(self, start: int, length: int) -> Callable[[bytes], bool]:
        """What an assembled read must show besides its length (DESIGN 4.8)."""
        if (start, length) == (layout.STATUS_START, layout.STATUS_LENGTH) and self.writable:
            return layout.status_block_fits
        # Another block, or a layout whose fixed bytes are not known (read only).
        return _any_length

    async def _read_block(
        self,
        start: int,
        length: int,
        tries: int | None = None,
        *,
        deadline: float | None = None,
        abort: Callable[[], bool] | None = None,
    ) -> bytes:
        """Read a block; accept it only when every chunk arrived, it fits, and it is believed.

        Bytes that a push reported after the read was first asked for keep
        the pushed value. A read that would change bytes already known is
        believed only when the next read shows the same (``_in_doubt``); that
        next read may be one more than ``tries``. ``deadline`` (loop time)
        bounds the whole read, the wait for another read included; ``abort``
        stops waiting.
        """
        loop = asyncio.get_running_loop()
        timeout = None if deadline is None else max(0.0, deadline - loop.time())
        try:
            await asyncio.wait_for(self._read_lock.acquire(), timeout)
        except TimeoutError as err:
            raise ReadFailed(f"no time left to read {start:#06x} x {length}") from err
        try:
            accept = self._read_accepts(start, length)
            asked: int | None = None
            tries_left = tries or self.timing.read_tries
            second_look = True  # one read more for a read in doubt
            while tries_left > 0:
                seconds = self.timing.read_timeout
                if deadline is not None:
                    seconds = min(seconds, deadline - loop.time())
                if seconds <= 0 or (abort is not None and abort()):
                    break
                pending = _PendingRead(length, accept)
                self._read = pending
                self._message_number += 1
                if asked is None:
                    asked = self._message_number
                self._send(wire.build_read(self._next_seq(), start, length))
                await self._wait_for(
                    lambda pending=pending: (
                        pending.result is not None
                        or pending.incomplete
                        or (abort is not None and abort())
                    ),
                    seconds,
                )
                self._read = None
                result = pending.result
                if result is not None and not self._in_doubt(start, result, asked):
                    self.stats.reads += 1
                    changed = self._apply(start, result, number=asked, pushed=False)
                    self._follow_room()
                    self._check_watches()
                    if changed:
                        self._call_listeners()
                    self._notify()  # a waiter may be waiting for what this read showed
                    return result
                if result is not None:
                    self.stats.reads_doubted += 1
                    LOGGER.debug(
                        "Read of %#06x x %d would change %s; believed only if the next read agrees",
                        start,
                        length,
                        ", ".join(f"{a:#06x}={v:02x}" for a, v in self._doubted.items()),
                    )
                    if second_look:
                        second_look = False
                        continue
                else:
                    self.stats.read_retries += 1
                    LOGGER.debug(
                        "Read of %#06x x %d incomplete (chunks %s); asking again",
                        start,
                        length,
                        pending.received,
                    )
                tries_left -= 1
        finally:
            self._read = None
            self._read_lock.release()
        raise ReadFailed(f"no complete answer for {start:#06x} x {length}")

    def _in_doubt(self, start: int, data: bytes, asked: int) -> bool:
        """Whether a whole read must wait for the next read to agree (DESIGN 4.9).

        A read answer carries no sequence: a late answer of an older read
        (ours, or another client's) can arrive as the answer to this one, and
        a chunk of another client's read can stand in for a lost one of ours
        (the fixed bytes all sit in chunk 0, so they cannot tell). Either shows
        bytes that contradict what is known. So a read that would change a
        byte already known, the latest push about on/off above all, is
        believed only when the next read shows the same changes. Bytes that a
        push told after the read was asked are left out: the push wins anyway.
        A read that changes nothing known is believed at once.
        """
        changes = {
            address: value
            for address, value in enumerate(data, start)
            if self._pushed.get(address, -1) <= asked and self._memory.get(address, value) != value
        }
        doubted, self._doubted = self._doubted, {}
        if not changes or changes.items() <= doubted.items():
            return False
        self._doubted = changes
        return True

    async def _resync(self) -> None:
        """Read the status block again; log bytes that changed without a push."""
        start, length = layout.STATUS_START, layout.STATUS_LENGTH
        before = self.block(start, length)
        mark = self._message_number
        try:
            data = await self._read_block(start, length)
        except ReadFailed:
            LOGGER.debug("Resync read of %s failed", self.host)
            return
        self.stats.resyncs += 1
        silent = [
            f"{start + i:#06x}: {before[i]:02x}->{data[i]:02x}"
            for i in range(length)
            if before[i] != data[i] and self._pushed.get(start + i, -1) <= mark
        ]
        if silent:
            self.stats.silent_changes += 1
            self.stats.last_silent_change = silent
            LOGGER.info(
                "Bytes of %s changed without a push (seen at resync): %s",
                self.host,
                ", ".join(silent),
            )

    # -- keeping alive --------------------------------------------------------------------------------

    async def _keep_alive(self) -> None:
        """Ping, resync; return when the module has stopped answering."""
        loop = asyncio.get_running_loop()
        timing = self.timing
        next_ping = loop.time()
        next_resync = loop.time() + timing.resync_interval
        resync: asyncio.Task[object] | None = None
        try:
            while self.connected and not self._closed:
                now = loop.time()
                last = self._last_ping_answer if self._last_ping_answer is not None else now
                if now - last >= timing.lost_after:
                    LOGGER.info("%s has not answered a ping for %g s", self.host, timing.lost_after)
                    self._set_connected(False)
                    return
                if now >= next_ping:
                    self._send(wire.build_ping())
                    next_ping = now + timing.ping_interval
                if (
                    not self._closing
                    and (now >= next_resync or self._resync_soon)
                    and (resync is None or resync.done())
                ):
                    self._resync_soon = False
                    resync = self._spawn(self._resync())
                    next_resync = now + timing.resync_interval
                wake = min(next_ping, next_resync, last + timing.lost_after)
                await asyncio.sleep(max(0.0, wake - loop.time()))
        finally:
            if resync is not None and not resync.done():
                resync.cancel()

    # -- writing --------------------------------------------------------------------------------------------

    def _check_write(self, address: int, value: int) -> int:
        """Everything that must hold before a write is sent; returns its size."""
        if self._closed or not self.connected:
            raise NotConnected("the module is not connected")
        if not self.writable:
            raise ReadOnly("unknown byte layout: this module is only read")
        size = layout.check_write(address, value, self.limits())
        if address in layout.WRITABLE_ONLY_WHILE_ON and not self.snapshot().steam_on:
            raise WriteRefused(f"{address:#06x} is written only while the steam is on")
        return size

    def _check_write_counted(self, address: int, value: int) -> int:
        try:
            return self._check_write(address, value)
        except WriteRefused:
            self.stats.writes_refused += 1
            raise

    def _check_off(self) -> int:
        """What must hold before an off is sent: a socket and a module, whatever ``connected`` says."""
        if self._closed or self._transport is None or self._spa_id is None:
            raise NotConnected("no connection to the module")
        if not self.writable:
            raise ReadOnly("unknown byte layout: this module is only read")
        try:
            return layout.check_write(layout.STEAM, 0, self.limits())
        except WriteRefused:
            self.stats.writes_refused += 1
            raise

    def _value(self, address: int, size: int) -> int:
        if size == 1:
            return self._memory.get(address, -1)
        return self._memory.get(address, 0) << 8 | self._memory.get(address + 1, 0)

    def _told_after(self, address: int, size: int, mark: int) -> bool:
        """The module told one of these bytes after ``mark``.

        The module pushes the bytes that changed (with the byte after each),
        so a two-byte value whose high byte stays the same comes with only
        its low byte. The caller also checks that the whole value matches.
        """
        return any(self._told.get(address + i, -1) > mark for i in range(size))

    def _check_watches(self) -> None:
        """After every push or read: note each write whose value the unit now shows.

        Noted at once, before anything else is handled: a value shown and then
        changed again by the next datagram (OFF at the wall right after our on)
        still counts as shown. Our on, once shown, makes the session ours.
        """
        for watch in self._watches:
            if (
                not watch.seen
                and self._told_after(watch.address, watch.size, watch.mark)
                and self._value(watch.address, watch.size) == watch.value
            ):
                watch.seen = True
                if watch.starts_session:
                    self._session_ours = True

    def _turned_off_since(self, mark: int) -> bool:
        """A push showed the steam off after ``mark``: off by other hands (DESIGN 4.9).

        Believed from a push of 0x0100 = 0 only, never from a read alone.
        """
        push = self._steam_push
        return push is not None and push[0] > mark and push[1] == 0

    def _settled(self, watch: _Watch, while_on: bool) -> bool:
        """True when confirmed; raises when the write can no longer be confirmed."""
        if watch.seen:
            self.stats.writes_confirmed += 1
            return True
        if self._closed or not self.connected:
            self.stats.writes_failed += 1
            raise NotConnected("the connection was lost during the write")
        if while_on and self._turned_off_since(watch.mark):
            raise SteamWentOff(f"the steam went off while {watch.address:#06x} was written")
        return False

    def _take(self) -> None:
        """Take the slot for one command, or fail at once."""
        if self._busy is not None:
            raise Busy("another command is going out")
        self._busy = asyncio.get_running_loop().create_future()

    def _give(self) -> None:
        busy, self._busy = self._busy, None
        if busy is not None and not busy.done():
            busy.set_result(None)

    async def _command_done(self) -> None:
        """Wait until no command of this client is going out."""
        while self._busy is not None:
            await asyncio.shield(self._busy)

    async def write(self, address: int, value: int) -> None:
        """Write one allowed value and confirm it. Raises on refusal or failure.

        Fails at once (``Busy``, nothing sent) while another command of this
        client goes out: nothing waits to be sent later.
        """
        self._check_write_counted(address, value)
        if self._closing:
            raise NotConnected("the client is closing")
        self._take()
        try:
            await self._write_now(address, value)
        finally:
            self._give()

    def _send_write(self, address: int, value: int, size: int) -> None:
        self._send(
            wire.build_write(
                self._next_seq(),
                layout.PACK_TYPE,
                layout.CONFIG_VERSION,
                layout.STATUS_VERSION,
                address,
                value.to_bytes(size, "big"),
            )
        )
        self.stats.writes_sent += 1

    async def _write_now(self, address: int, value: int) -> None:
        """Send one write and confirm it. The caller holds the slot.

        Sent again (up to ``write_tries``) while the unit does not show the
        value; PACKS plays no part. On goes to ``_write_on`` (sent once).
        """
        if (address, value) == (layout.STEAM, 1):
            await self._write_on()
            return
        timing = self.timing
        size = self._check_write_counted(address, value)
        while_on = address in layout.WRITABLE_ONLY_WHILE_ON
        watch = _Watch(address, size, value, self._message_number)

        def stop_waiting() -> bool:
            return (
                watch.seen
                or self._closed
                or not self.connected
                or (while_on and self._turned_off_since(watch.mark))
            )

        self._watches.append(watch)
        try:
            for attempt in range(timing.write_tries):
                if attempt:
                    size = self._check_write_counted(address, value)
                self._send_write(address, value, size)
                await self._wait_for(stop_waiting, timing.packs_timeout)
                if self._settled(watch, while_on):
                    return
                with contextlib.suppress(ReadFailed):
                    await self._read_block(
                        layout.STATUS_START, layout.STATUS_LENGTH, tries=1, abort=stop_waiting
                    )
                if self._settled(watch, while_on):
                    return
                LOGGER.debug(
                    "Write %#06x=%d not confirmed (reads %d)",
                    address,
                    value,
                    self._value(address, size),
                )
        finally:
            self._watches.remove(watch)
        self.stats.writes_failed += 1
        raise WriteFailed(
            f"{address:#06x} = {value} was not confirmed; "
            f"the unit shows {self._value(address, size)}"
        )

    async def _write_on(self) -> int:
        """Send on, exactly once, and confirm it; returns the message number it was sent at.

        Raises WriteFailed (or NotConnected) when the unit does not show on;
        the caller then turns off. A push of off in the meantime does not make
        it send again (no fighting the wall control).
        """
        timing = self.timing
        size = self._check_write_counted(layout.STEAM, 1)
        watch = _Watch(layout.STEAM, size, 1, self._message_number, starts_session=True)

        def stop_waiting() -> bool:
            return watch.seen or self._closed or not self.connected

        self._watches.append(watch)
        try:
            self._send_write(layout.STEAM, 1, size)
            await self._wait_for(stop_waiting, timing.packs_timeout)
            if not stop_waiting():
                with contextlib.suppress(ReadFailed):
                    await self._read_block(
                        layout.STATUS_START, layout.STATUS_LENGTH, abort=stop_waiting
                    )
        finally:
            self._watches.remove(watch)
        if watch.seen:
            self.stats.writes_confirmed += 1
            return watch.mark
        self.stats.writes_failed += 1
        if self._closed or not self.connected:
            raise NotConnected("the connection was lost before the unit showed on")
        raise WriteFailed(
            f"on was sent once and not shown; the unit shows {self._value(layout.STEAM, 1)}"
        )

    async def _off_until_shown(self, window: float | None = None) -> None:
        """Send off, and again every ``off_interval``, until the unit shows off; at most ``window`` s.

        An off is always safe (DESIGN 6): it goes out whatever ``connected``
        says, while there is a socket and a module. Each send goes with a ping
        (a restarted module ignores a client whose ping it has not answered).
        **The off is sent first and on time**, every ``off_interval``. When no
        push has shown it within half an interval, a read-back runs beside
        the sends, so neither a read waiting for its answer nor one waiting
        for another read (a refresh) ever delays a repeat; a push, or a
        read-back, showing off ends the loop at once. PACKS plays no part.
        Raises WriteFailed when the unit has not shown off in time.
        """
        timing = self.timing
        size = self._check_off()
        loop = asyncio.get_running_loop()
        window = timing.off_window if window is None else window
        deadline = loop.time() + window
        watch = _Watch(layout.STEAM, size, 0, self._message_number)

        def shown() -> bool:
            return watch.seen

        sends = 0
        reading: asyncio.Task[object] | None = None
        self._watches.append(watch)
        try:
            while not watch.seen and not self._closed:
                now = loop.time()
                if now >= deadline:
                    break
                self._send(wire.build_ping())
                self._send_write(layout.STEAM, 0, size)
                sends += 1
                next_send = min(now + timing.off_interval, deadline)
                half = min(now + timing.off_interval / 2, deadline)
                if await self._wait_for(shown, half - loop.time()):
                    break
                if reading is None or reading.done():
                    # No push showed it: read back, beside the sends.
                    reading = self._spawn(self._read_back(deadline, shown))
                await self._wait_for(shown, next_send - loop.time())
        finally:
            self._watches.remove(watch)
            if reading is not None:
                reading.cancel()
        if watch.seen:
            self.stats.writes_confirmed += 1
            return
        self.stats.writes_failed += 1
        raise WriteFailed(
            f"off was sent {sends} times in {window:g} s and the unit did not show it"
        )

    async def _read_back(self, deadline: float, done: Callable[[], bool]) -> None:
        """An off's read-back: the status block once (and its second look), beside the sends."""
        with contextlib.suppress(Intouch2Error):
            await self._read_block(
                layout.STATUS_START, layout.STATUS_LENGTH, tries=1, deadline=deadline, abort=done
            )

    async def start_session(self, minutes: int, temperature: int) -> bool:
        """Start the steam with these minutes and this temperature (raw).

        Returns True when this call started it. Returns False, writing nothing,
        when the steam is already on, or when a start of this client is already
        running (that second start is logged and ignored; it is never sent).
        Raises StartRefused (nothing sent), WriteRefused (a value outside the
        allow-list; nothing sent), Busy (another command is going out; nothing
        sent), StartStopped (a push showed the steam off by other hands during
        the sequence; nothing more was sent) or StartFailed (off was written
        after it).

        The sequence runs in a task of its own: a caller that gives up does not
        interrupt it, and ``close()`` can wait for it.
        """
        if self._closed or self._closing or not self.connected:
            raise StartRefused("not_connected")
        if not self.writable:
            raise StartRefused("read_only")
        if self._sequence is not None:
            self.stats.starts_ignored += 1
            LOGGER.info(
                "A start of %s is already running; this second start is ignored (not queued)",
                self.host,
            )
            return False
        status = self.snapshot()
        if status.problem:
            raise StartRefused("unit_problem")
        if status.steam_on:
            return False
        limits = self.limits()
        layout.check_write(layout.MINUTES, minutes, limits)
        layout.check_write(layout.TARGET_TEMPERATURE, temperature, limits)
        self._take()
        self._sequence_offing = False
        task = asyncio.get_running_loop().create_task(
            self._start_sequence(minutes, temperature), name=f"start of {self.host}"
        )
        self._sequence = task
        task.add_done_callback(self._sequence_ended)
        return await asyncio.shield(task)

    def _sequence_ended(self, task: asyncio.Task[bool]) -> None:
        if self._sequence is task:
            self._sequence = None
            self._sequence_offing = False
        self._give()
        if not task.cancelled():
            task.exception()  # retrieved here: the caller may have given up waiting

    def _raise_if_turned_off(self, mark: int) -> None:
        if self._turned_off_since(mark):
            raise SteamWentOff("a push showed the steam off during the start")

    async def _start_sequence(self, minutes: int, temperature: int) -> bool:
        """On (once), minutes, temperature, each confirmed. Holds the slot (see start_session)."""
        if self.snapshot().steam_on:
            # Turned on elsewhere between the call and this task's first step.
            return False
        step = "on"
        sent = self.stats.writes_sent
        try:
            mark = await self._write_on()  # the session is ours once the unit shows on
            step = "minutes"
            self._raise_if_turned_off(mark)
            await self._write_now(layout.MINUTES, minutes)
            step = "temperature"
            self._raise_if_turned_off(mark)
            await self._write_now(layout.TARGET_TEMPERATURE, temperature)
            self._raise_if_turned_off(mark)
        except SteamWentOff as err:
            # A push showed off (the wall or the app): stop writing, and say
            # so. No off is sent: it is off.
            self._session_ours = False
            LOGGER.info(
                "%s was turned off by other hands during the start (at %s); nothing more is sent",
                self.host,
                step,
            )
            raise StartStopped(step) from err
        except BaseException as err:
            if self.stats.writes_sent == sent:
                # Nothing went out: there is nothing to undo.
                if isinstance(err, NotConnected):
                    raise StartRefused("not_connected") from err
                if isinstance(err, ReadOnly):
                    raise StartRefused("read_only") from err
                raise
            # Any error at all once on was sent, an unconfirmed on and a
            # cancellation included: the unit may be on with its own defaults,
            # so off (DESIGN section 6). close() does not stop this part.
            self._sequence_offing = True
            off = await self._off_after_failed_start()
            # When in doubt, a running session is not ours (DESIGN section 6);
            # a confirmed off has made it so already.
            self._session_ours = False
            if isinstance(err, (KeyboardInterrupt, SystemExit)):
                raise
            # Only close() cancels this task (a start that ran too long). The
            # caller waiting for it hears of a failed start, not of a
            # cancellation it did not ask for.
            raise StartFailed(step, err, off) from err
        return True

    async def stop_session(self) -> None:
        """Turn the steam off.

        If a command of this client is going out, above all a start sequence
        (normally 1-3 s), the off waits for it to end and then goes out at
        once; the sequence is not interrupted (DESIGN section 6). The off
        goes out whatever ``connected`` says (an off is always safe), and is
        sent again until the unit shows off, at most ``off_window``; then it
        raises WriteFailed. Without a socket it fails at once.
        """
        self._check_off()
        await self._command_done()
        self._check_off()
        self._take()
        try:
            await self._off_until_shown()
        finally:
            self._give()

    async def _off_after_failed_start(self) -> bool:
        """Write off after a start that did not complete. True when the unit showed it."""
        try:
            await self._off_until_shown()
        except Exception as err:  # noqa: BLE001 - whatever stops the off, the unit's timer ends it
            LOGGER.warning(
                "Could not turn %s off after a failed start (%s); the unit's own timer ends "
                "the session",
                self.host,
                err,
            )
            return False
        return True

    # -- the datagrams ------------------------------------------------------------------------------------

    async def _open(self) -> None:
        if self._closed:
            raise ConnectError("the client is closed")
        if self._transport is not None:
            return
        loop = asyncio.get_running_loop()
        try:
            transport, _ = await loop.create_datagram_endpoint(
                lambda: _Protocol(self), remote_addr=(self.host, self.port)
            )
        except OSError as err:
            raise ConnectError(f"cannot reach {self.host}: {err}") from err
        self._transport = transport

    def _next_seq(self) -> int:
        self._seq = self._seq % 255 + 1
        return self._seq

    def _send_raw(self, datagram: bytes) -> None:
        if self._transport is None:
            raise NotConnected("no transport")
        self._transport.sendto(datagram)

    def _send(self, data: bytes) -> None:
        if self._spa_id is None:
            raise NotConnected("no module")
        self._send_raw(wire.build_packet(self._client_id, self._spa_id, data))

    def _received(self, datagram: bytes) -> None:
        if self._closed:
            return
        try:
            self._handle(datagram)
        finally:
            self._notify()

    def _handle(self, datagram: bytes) -> None:
        if datagram.startswith(b"<HELLO>"):
            try:
                hello = wire.parse_hello(datagram)
            except wire.WireError:
                self.stats.malformed_datagrams += 1
                return
            if self._hello is None:
                self._hello = hello
            return
        try:
            packet = wire.parse_packet(datagram)
        except wire.WireError:
            self.stats.malformed_datagrams += 1
            return
        if self._spa_id is None or packet.source != self._spa_id:
            self.stats.foreign_datagrams += 1
            return
        if packet.destination != self._client_id:
            # For another client (or for this one before a reconnect).
            self.stats.foreign_datagrams += 1
            return
        verb = packet.verb
        try:
            if verb == wire.PING:
                self._ping_answered()
            elif verb == wire.FILES_ANSWER:
                self._files = wire.parse_files(packet.data)
            elif verb == wire.READ_ANSWER:
                chunk = wire.parse_chunk(packet.data)
                if self._read is not None:
                    self._read.add(chunk)
            elif verb == wire.PUSH:
                self._send(wire.build_push_ack(self._next_seq()))
                self._push(wire.parse_push(packet.data))
            elif verb == wire.WRITE_ANSWER:
                # Not matched to a write, and it may answer another client's:
                # counted, nothing more (DESIGN 4.8).
                self.stats.packs += 1
            else:
                LOGGER.debug("Unknown message from %s: %r", self.host, packet.data[:40])
        except wire.WireError as err:
            self.stats.malformed_datagrams += 1
            LOGGER.debug("Malformed %r from %s: %s", verb, self.host, err)

    def _ping_answered(self) -> None:
        now = asyncio.get_running_loop().time()
        last = self._last_ping_answer
        if self.connected and last is not None and now - last > 2.5 * self.timing.ping_interval:
            # Pings went unanswered for a while: pushes may have been lost.
            self._resync_soon = True
        self._ping_answers += 1
        self._last_ping_answer = now

    def _push(self, entries: list[tuple[int, bytes]]) -> None:
        self.stats.pushes += 1
        self._message_number += 1
        changed = False
        for address, two in entries:
            changed |= self._apply(address, two, number=self._message_number, pushed=True)
        self._follow_room()
        self._check_watches()
        if changed:
            self._call_listeners()

    def _apply(self, start: int, data: bytes, *, number: int, pushed: bool) -> bool:
        """Store bytes the module told; returns whether any changed.

        ``number``: the push's message number, or the number at which the read
        was first asked. A read does not override a byte that a push told
        after the read was asked for (DESIGN 4.8): the push is newer.
        """
        changed = False
        for i, value in enumerate(data):
            address = start + i
            if not pushed and self._pushed.get(address, -1) > number:
                continue
            if self._memory.get(address) != value:
                changed = True
                self._memory[address] = value
            if address == layout.STEAM and value == 0 and self._session_ours:
                # Seen off (whoever ended it): the session is no longer ours.
                self._session_ours = False
            self._told[address] = number
            if pushed:
                self._pushed[address] = number
                # A read in doubt about this byte is answered by the push: a
                # later read showing the same is a new doubt, not agreement.
                self._doubted.pop(address, None)
                if address == layout.STEAM:
                    self._steam_push = (number, value)
        return changed

    def _follow_room(self) -> None:
        """Whether the room temperature words hold a reading of the running session.

        Called after every push or read that was stored, and when the
        connection comes or goes. While the steam is off, or the module is
        not answering, there is no reading, and the words are remembered as
        they are. While it is on, they count from the first time they differ
        from that, until the steam goes off or the module is lost.
        """
        status = layout.decode(self._memory)
        if not (self.connected and status.steam_on):
            self._room_live = False
            self._room_at_rest = status.room_temperature
        elif status.room_temperature != self._room_at_rest:
            self._room_live = True

    # -- small helpers ------------------------------------------------------------------------------------

    def _set_connected(self, connected: bool) -> None:
        if self.connected == connected:
            return
        self.connected = connected
        if not connected:
            self.stats.losses += 1
            if self._session_ours and not self._closing:
                # When in doubt, a running session is not ours (DESIGN section 6).
                # Not once closing has begun: "ours" was decided then, and the
                # close's off is going out (DESIGN 6).
                LOGGER.info(
                    "Lost %s: the session started here is no longer taken as ours", self.host
                )
                self._session_ours = False
        self._follow_room()
        self._notify()
        self._call_listeners()

    def _call_listeners(self) -> None:
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:
                LOGGER.exception("Listener failed")

    def _notify(self) -> None:
        waiters, self._waiters = self._waiters, []
        for waiter in waiters:
            if not waiter.done():
                waiter.set_result(None)

    async def _wait_for(self, condition: Callable[[], bool], seconds: float) -> bool:
        """Wait until ``condition()`` holds, re-checked after every datagram."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        while not condition():
            remaining = deadline - loop.time()
            if remaining <= 0 or self._closed:
                return condition()
            waiter: asyncio.Future[None] = loop.create_future()
            self._waiters.append(waiter)
            try:
                await asyncio.wait_for(waiter, remaining)
            except TimeoutError:
                return condition()
        return True

    def _spawn(self, coroutine: Coroutine[object, object, object]) -> asyncio.Task[object]:
        task: asyncio.Task[object] = asyncio.get_running_loop().create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task
