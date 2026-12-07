#!/usr/bin/env python3
"""A stand-in SteamLinx module (Gecko in.touch2, Mr. Steam pack) on 127.0.0.1.

Built from DESIGN.md sections 4 and 5 and nothing else. Every test and the
smoke run talk to this, never to a real module. It listens on loopback only.

What it does:

* **Protocol**: HELLO; the ping gate (requests from a client whose ping it has
  not answered are ignored); SFILE → FILES; STATU → STATV chunks of up to 39
  bytes; STATP pushes to clients that keep pinging, acknowledged by STATQ;
  SPACK → PACKS, then the push.
* **A session timeline** on a clock that can run faster than real time
  (``time_scale``) or be moved on by hand (``advance``): filling for 55 s,
  refill blips every 25-30 s, the minute countdown, the reset to 20 min and
  780 at off, the drain held shut after off and released after a delay.
* **Wall-control events**: ``wall_start``, ``wall_stop``, ``wall_aroma``,
  ``wall_chroma``, ``wall_set``, ``wall_button``.
* **The room temperature at the wall control**: 0x0128 (tenths of a °F above
  32) and 0x0116 (the same plus about 5 °F, rounded to a whole °F) hold the
  placeholders 450 and 500, except during a session in which a button has
  been pressed at the control (``wall_start``, ``wall_set``, ``wall_button``,
  and ``wall_aroma`` or ``wall_chroma`` while on): the control is then
  "engaged" (``control_engaged``). While it is, 0x0128 shows ``room_reading``
  (set it with ``set_room_temperature``) and 0x0116 =
  round((0x0128 + 50) / 10) * 10. About a second after an off
  (``room_reset_delay``) both go back to the placeholders; with
  ``room_reset_delay = None`` they keep the last reading instead, as the
  reference unit has also done. A session started by a write shows no new
  reading until someone presses a button: the placeholders, or the reading
  that was kept.
* **The TempoFlex rule**: a remote start that nobody continues at the control
  ends after 10 minutes; remote starts are then refused for 30 minutes,
  unless someone starts at the docked control. A refused start is answered
  with PACKS or with nothing (``refused_start``), since the real one is
  not known.
* **Writes while off** (not known on the real unit): ``writes_while_off`` =
  ``kept`` (kept until the next start), ``reset_at_start`` (shown, then the
  start puts the defaults back) or ``ignored`` (PACKS, nothing changes).
* **Firmware variants** (not known on other units): ``packs_enabled = False``
  (writes work and are pushed, but no PACKS ever comes) and
  ``whole_fahrenheit_only`` (a target temperature that is not a whole °F,
  raw not a multiple of 10, is answered with PACKS and not taken; DESIGN
  section 15).
* **Answers to every client** (``answers_to_all``, as the real module does,
  DESIGN section 4): a read's STATV chunks and a write's PACKS go to every
  client that keeps pinging, each addressed to that client, so a client
  cannot tell whose request they answer. Off by default.
* **Faults**: ``loss`` (a share of all datagrams it sends is lost),
  ``drop_chunk_once``, ``drop_next``, ``delay``, ``pushes_enabled = False``
  (pushes stop silently), unknown structure files, ``answer_writes = False``
  or ``ignore_writes_to`` (writes get no answer and do nothing), ``ignore_next_writes``
  (the next so many writes get no answer and do nothing), ``restart`` (forgets
  its clients, optionally silent for a while), ``silent``.
* **A hook** for tests: ``after_write(write)`` is called after every write the
  module took and answered (to press a wall button at an exact moment).

It records what it received (``writes``, ``received``) and anything that a
client should never send (``violations``): a write outside the five allowed
addresses and ranges, steam = 2, anything into the config block.

Run alone: ``python tools/fake_module.py [port] [time_scale]``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import math
import random
import sys

DEFAULT_MAC = "00:00:5e:00:53:01"
DEFAULT_NAME = "Test Steamer"
FILES = ("MrSt_C03.xml", "MrSt_S03.xml")

# The blocks of the reference unit, as read on 2026-12-02
# (tests/vectors/real-read-2026-12-02.txt).
REAL_STATUS_BLOCK = bytes.fromhex(
    "0000000000001400030c00000b500000000001003c0401f40000150b000d03005a0b0003030000"
    "0101c2" + "00" * 36 + "00000000"
)
REAL_CONFIG_BLOCK = bytes.fromhex("02da000a00030c000f000001e00370010203")

STATUS_START, STATUS_LENGTH = 0x0100, 82
CONFIG_START, CONFIG_LENGTH = 0x0000, 18
CHUNK = 39

STEAM, AROMA, CHROMA, MINUTES, TARGET = 0x0100, 0x0102, 0x0103, 0x0105, 0x0108
FLAGS, HEATER_STATE, ERRORS, MINUTES_LEFT, OUTPUTS = 0x010D, 0x010F, 0x0110, 0x0125, 0x0127
UNIT_MAX_MINUTES, UNIT_MIN_TEMPERATURE, UNIT_MAX_TEMPERATURE = 0x0113, 0x000B, 0x000D
ROOM_ROUNDED, ROOM = 0x0116, 0x0128
WATER, MASTER = 1 << 4, 1 << 6
DRAIN, OUT_AROMA, HEATER, FILL, OUT_CHROMA = 1, 1 << 1, 1 << 2, 1 << 3, 1 << 4
DEFAULT_MINUTES, DEFAULT_TEMPERATURE = 20, 780
# The room temperature words while the wall control has no reading.
ROOM_PLACEHOLDER, ROOM_ROUNDED_PLACEHOLDER = 450, 500
DEFAULT_ROOM_READING = 470  # 79 °F, 26.1 °C

# The fake's own allow-list, kept apart from the library's: address → size.
ALLOWED = {STEAM: 1, AROMA: 1, CHROMA: 1, MINUTES: 2, TARGET: 2}

assert len(REAL_STATUS_BLOCK) == STATUS_LENGTH
assert len(REAL_CONFIG_BLOCK) == CONFIG_LENGTH

# The fake starts from them with the drain released and no water in the
# generator (the real read was taken while AutoFlush was still pending).
STATUS_BLOCK = bytearray(REAL_STATUS_BLOCK)
STATUS_BLOCK[FLAGS - STATUS_START] &= ~WATER & 0xFF
STATUS_BLOCK[OUTPUTS - STATUS_START] &= ~DRAIN & 0xFF
STATUS_BLOCK = bytes(STATUS_BLOCK)
CONFIG_BLOCK = REAL_CONFIG_BLOCK


# -- framing (written apart from the library's wire.py, on purpose) ---------------------

HELLO_REQUEST = b"<HELLO>1</HELLO>"


def _packet(source: bytes, destination: bytes, data: bytes) -> bytes:
    return (
        b"<PACKT><SRCCN>"
        + source
        + b"</SRCCN><DESCN>"
        + destination
        + b"</DESCN><DATAS>"
        + data
        + b"</DATAS></PACKT>"
    )


def _unpack(datagram: bytes) -> tuple[bytes, bytes, bytes] | None:
    """(source, destination, data) of a PACKT, or None."""
    head, tail = b"<PACKT><SRCCN>", b"</DATAS></PACKT>"
    if not datagram.startswith(head) or not datagram.endswith(tail):
        return None
    inner = datagram[len(head) : -len(tail)]
    source, sep1, rest = inner.partition(b"</SRCCN><DESCN>")
    destination, sep2, data = rest.partition(b"</DESCN><DATAS>")
    if not (sep1 and sep2):
        return None
    return source, destination, data


@dataclass
class FakeClient:
    """A client the module knows."""

    client_id: bytes
    addr: tuple[str, int]
    answered: bool = False
    last_ping: float = 0.0


@dataclass
class FakeWrite:
    """One SPACK the module received."""

    client_id: bytes
    address: int
    value: int
    size: int
    outcome: str  # applied, refused, ignored, no_answer, while_off, not_whole_f


@dataclass
class Session:
    """A running steam session."""

    start: float
    remote: bool
    continued: bool
    fill_until: float
    next_blip: float
    blip_until: float = -1.0
    control_used: bool = False  # a button was pressed at the control


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, module: FakeModule) -> None:
        self.module = module

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.module._received(data, addr)


class FakeModule:
    """The stand-in module."""

    def __init__(
        self,
        *,
        mac: str = DEFAULT_MAC,
        name: str = DEFAULT_NAME,
        files: tuple[str, str] = FILES,
        host: str = "127.0.0.1",
        port: int = 0,
        time_scale: float = 1.0,
        tick: float = 0.02,
        seed: int = 1,
        tempoflex: bool = True,
        writes_while_off: str = "kept",
        refused_start: str = "packs",
        autoflush_delay: float = 7200.0,
        fill_seconds: float = 55.0,
        at_temperature_after: float | None = None,
        push_timeout: float = 10.0,
        chroma_reaches_generator: bool = True,
        drain_pending_at_start: bool = False,
        whole_fahrenheit_only: bool = False,
        room_reset_delay: float | None = 1.0,
    ) -> None:
        if host not in ("127.0.0.1", "::1"):
            raise ValueError("the stand-in module listens on loopback only")
        if writes_while_off not in ("kept", "reset_at_start", "ignored"):
            raise ValueError(writes_while_off)
        if refused_start not in ("packs", "silent"):
            raise ValueError(refused_start)
        self.mac = mac
        self.name = name
        self.files = files
        self.host = host
        self.port = port
        self.time_scale = time_scale
        self.tick = tick
        self.tempoflex = tempoflex
        self.writes_while_off = writes_while_off
        self.refused_start = refused_start
        self.autoflush_delay = autoflush_delay
        self.fill_seconds = fill_seconds
        self.at_temperature_after = at_temperature_after
        self.push_timeout = push_timeout
        self.chroma_reaches_generator = chroma_reaches_generator
        self.whole_fahrenheit_only = whole_fahrenheit_only
        self.room_reset_delay = room_reset_delay
        self.room_reading = DEFAULT_ROOM_READING
        self.spa_id = b"SPA" + mac.encode("ascii")

        self.memory = bytearray(0x200)
        self.memory[STATUS_START : STATUS_START + STATUS_LENGTH] = STATUS_BLOCK
        self.memory[CONFIG_START : CONFIG_START + CONFIG_LENGTH] = CONFIG_BLOCK
        self._pushed_view = bytes(self.memory)

        # faults
        self.loss = 0.0
        self.delay = 0.0
        self.pushes_enabled = True
        self.answer_writes = True
        self.packs_enabled = True  # False: firmware that never answers a write with PACKS
        self.ignore_writes_to: set[int] = set()  # writes to these get no answer, no effect
        self.ignore_next_writes = 0  # this many writes from now get no answer, no effect
        self.after_write: Callable[[FakeWrite], None] | None = None
        self.silent = False
        self._drop_chunks: set[int] = set()
        self._drop_next: dict[bytes, int] = {}
        self.packs_payload: bytes | None = None  # None: one byte, the request's sequence
        # True: STATV and PACKS go to every client that keeps pinging (the real module).
        self.answers_to_all = False

        # records
        self.clients: dict[bytes, FakeClient] = {}
        self.received: list[tuple[bytes, bytes]] = []
        self.writes: list[FakeWrite] = []
        self.violations: list[str] = []
        self.acks = 0
        self.pushes_sent = 0
        self.ignored_before_ping = 0
        self.hellos = 0
        self.hello_times: list[float] = []
        self.stops: list[tuple[float, str]] = []

        self.session: Session | None = None
        self.lockout_until: float | None = None
        self._drain_release_at: float | None = None
        self._room_reset_at: float | None = None
        self._rng = random.Random(seed)
        self._transport: asyncio.DatagramTransport | None = None
        self._ticker: asyncio.Task[None] | None = None
        self._offset = 0.0
        self._real_start = 0.0
        self._unsilence: asyncio.TimerHandle | None = None
        self._delayed: set[asyncio.TimerHandle] = set()

        if drain_pending_at_start:
            self.memory[OUTPUTS] |= DRAIN
            self.memory[FLAGS] |= WATER
            self._pushed_view = bytes(self.memory)
            self._drain_release_at = autoflush_delay

    # -- life cycle ----------------------------------------------------------------------

    async def start(self) -> None:
        """Listen on loopback."""
        loop = asyncio.get_running_loop()
        self._real_start = loop.time()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _Protocol(self), local_addr=(self.host, self.port)
        )
        self._transport = transport
        self.port = transport.get_extra_info("sockname")[1]
        self._ticker = loop.create_task(self._tick_loop())

    async def stop(self) -> None:
        """Stop listening."""
        if self._unsilence is not None:
            self._unsilence.cancel()
        for handle in self._delayed:
            handle.cancel()
        self._delayed.clear()
        if self._ticker is not None:
            self._ticker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._ticker
            self._ticker = None
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    async def _tick_loop(self) -> None:
        while True:
            await asyncio.sleep(self.tick)
            self._tick()

    # -- the clock -------------------------------------------------------------------------

    def now(self) -> float:
        """Seconds on the module's clock (runs ``time_scale`` times real time)."""
        loop = asyncio.get_running_loop()
        return self._offset + (loop.time() - self._real_start) * self.time_scale

    def advance(self, seconds: float) -> None:
        """Move the module's clock on, at once."""
        self._offset += seconds
        self._tick()

    # -- memory helpers ----------------------------------------------------------------------

    def byte(self, address: int) -> int:
        """One byte of the module's memory."""
        return self.memory[address]

    def word(self, address: int) -> int:
        """Two bytes, big-endian."""
        return self.memory[address] << 8 | self.memory[address + 1]

    def _set_word(self, address: int, value: int) -> None:
        self.memory[address : address + 2] = value.to_bytes(2, "big")

    @property
    def steam_on(self) -> bool:
        """Steam is running."""
        return self.memory[STEAM] != 0

    @property
    def control_engaged(self) -> bool:
        """A session runs and a button was pressed at the control during it."""
        return self.session is not None and self.session.control_used

    @property
    def locked_out(self) -> bool:
        """Remote starts are refused now (TempoFlex rule)."""
        return self.lockout_until is not None and self.now() < self.lockout_until

    # -- wall control and other outside events -------------------------------------------------

    def wall_start(self, minutes: int | None = None, temperature: int | None = None) -> None:
        """ON at the docked control. Lifts the 30-minute lockout."""
        self.lockout_until = None
        if minutes is not None:
            self._set_word(MINUTES, minutes)
        if temperature is not None:
            self._set_word(TARGET, temperature)
        if not self.steam_on:
            self._start_session(remote=False, keep_values=minutes is not None)
        if self.session is not None:
            self.session.control_used = True  # ON is a press at the control too
        self._tick()

    def wall_stop(self) -> None:
        """OFF at the control."""
        if self.steam_on:
            self._stop_session(self.now(), "wall")
        self._tick()

    def wall_aroma(self) -> None:
        """The AROMA (flower) button: toggles the aroma request while on."""
        if self.steam_on:
            self.memory[AROMA] ^= 1
            self._continue()
        self._tick()

    def wall_chroma(self) -> None:
        """The CHROMA (light) button."""
        if self.steam_on:
            if self.chroma_reaches_generator:
                self.memory[CHROMA] ^= 1
            self._continue()
        self._tick()

    def wall_set(self, minutes: int | None = None, temperature: int | None = None) -> None:
        """Minutes or temperature changed at the control."""
        if minutes is not None:
            self._set_word(MINUTES, minutes)
        if temperature is not None:
            self._set_word(TARGET, temperature)
        self._continue()
        self._tick()

    def wall_button(self) -> None:
        """Any other button except ON/OFF (continues a remote warm-up)."""
        self._continue()
        self._tick()

    def set_room_temperature(self, raw: int) -> None:
        """What the control's sensor measures (tenths of a °F above 32).

        The unit shows it only while the control is engaged.
        """
        self.room_reading = raw
        self._tick()

    def set_errors(self, word: int) -> None:
        """Set the error flags (0x0110-0x0111)."""
        self._set_word(ERRORS, word)
        self._tick()

    def _continue(self) -> None:
        if self.session is not None:
            self.session.continued = True
            self.session.control_used = True

    # -- faults ------------------------------------------------------------------------------------

    def restart(self, silent_for: float = 0.0) -> None:
        """The network module restarts: it forgets every client."""
        self.clients.clear()
        if silent_for > 0:
            self.silent = True
            loop = asyncio.get_running_loop()
            self._unsilence = loop.call_later(silent_for, self._end_silence)

    def _end_silence(self) -> None:
        self.silent = False
        self._unsilence = None

    def drop_chunk_once(self, index: int) -> None:
        """Lose this chunk of the next read."""
        self._drop_chunks.add(index)

    def drop_next(self, verb: bytes, count: int = 1) -> None:
        """Lose the next ``count`` answers that start with this verb."""
        self._drop_next[verb] = self._drop_next.get(verb, 0) + count

    # -- the session timeline ---------------------------------------------------------------------

    def _start_session(self, *, remote: bool, keep_values: bool = False) -> None:
        now = self.now()
        if self.writes_while_off == "reset_at_start" and not keep_values:
            self._set_word(MINUTES, DEFAULT_MINUTES)
            self._set_word(TARGET, DEFAULT_TEMPERATURE)
        self.memory[STEAM] = 1
        self.memory[HEATER_STATE] = 0x08
        self.memory[FLAGS] |= WATER | MASTER
        self.memory[OUTPUTS] = DRAIN | HEATER | FILL
        self._set_word(MINUTES_LEFT, self.word(MINUTES))
        self.session = Session(
            start=now,
            remote=remote,
            continued=False,
            fill_until=now + self.fill_seconds,
            next_blip=now + self.fill_seconds + self._rng.uniform(25, 30),
        )
        self._drain_release_at = None

    def _stop_session(self, at: float, reason: str) -> None:
        self.memory[STEAM] = 0
        self.memory[AROMA] = 0
        self.memory[CHROMA] = 0
        self._set_word(MINUTES, DEFAULT_MINUTES)
        self._set_word(TARGET, DEFAULT_TEMPERATURE)
        self._set_word(MINUTES_LEFT, 0)
        self.memory[HEATER_STATE] = 0
        self.memory[FLAGS] |= WATER
        self.memory[OUTPUTS] = DRAIN
        self._drain_release_at = at + self.autoflush_delay
        self._room_reset_at = None if self.room_reset_delay is None else at + self.room_reset_delay
        if reason == "warm-up":
            self.lockout_until = at + 1800
        self.session = None
        self.stops.append((at, reason))

    def _tick(self) -> None:
        if self._transport is None and self._real_start == 0.0:
            return
        now = self.now()
        session = self.session
        if session is not None:
            end = session.start + self.word(MINUTES) * 60
            stop_at, reason = end, "timer"
            warm_up_end = session.start + 600
            if self.tempoflex and session.remote and not session.continued and warm_up_end < end:
                stop_at, reason = warm_up_end, "warm-up"
            if now >= stop_at:
                self._stop_session(stop_at, reason)
            else:
                self._set_word(MINUTES_LEFT, math.ceil((end - now) / 60))
                while now >= session.next_blip:
                    session.blip_until = session.next_blip + 2
                    session.next_blip += self._rng.uniform(25, 30)
                blip = now < session.blip_until
                filling = now < session.fill_until or blip
                heating = not (
                    self.at_temperature_after is not None
                    and now - session.start >= self.at_temperature_after
                    and not filling
                )
                outputs = DRAIN
                outputs |= FILL if filling else 0
                outputs |= HEATER if heating else 0
                outputs |= OUT_AROMA if self.memory[AROMA] else 0
                outputs |= OUT_CHROMA if self.memory[CHROMA] else 0
                self.memory[OUTPUTS] = outputs
                self.memory[HEATER_STATE] = 0x08 if heating else 0
                if blip:
                    self.memory[FLAGS] &= ~WATER & 0xFF
                else:
                    self.memory[FLAGS] |= WATER
        if (
            self.session is None
            and self._drain_release_at is not None
            and now >= self._drain_release_at
        ):
            self.memory[OUTPUTS] &= ~DRAIN & 0xFF
            self.memory[FLAGS] &= ~WATER & 0xFF
            self._drain_release_at = None
        self._show_room_temperature(now)
        self._flush()

    def _show_room_temperature(self, now: float) -> None:
        if self.control_engaged:
            self._room_reset_at = None
            reading = self.room_reading
            self._set_word(ROOM, reading)
            self._set_word(ROOM_ROUNDED, round((reading + 50) / 10) * 10)
            return
        if self._room_reset_at is None or now < self._room_reset_at:
            return  # the last reading stays: for about a second after off, or for good
        self._room_reset_at = None
        self._set_word(ROOM, ROOM_PLACEHOLDER)
        self._set_word(ROOM_ROUNDED, ROOM_ROUNDED_PLACEHOLDER)

    # -- the datagrams ------------------------------------------------------------------------------

    def _send(self, datagram: bytes, addr: tuple[str, int]) -> None:
        if self._transport is None:
            return
        if self.loss and self._rng.random() < self.loss:
            return
        if self.delay:
            handle = asyncio.get_running_loop().call_later(self.delay, self._sendto, datagram, addr)
            self._delayed.add(handle)
        else:
            self._sendto(datagram, addr)

    def _sendto(self, datagram: bytes, addr: tuple[str, int]) -> None:
        now = asyncio.get_running_loop().time()
        self._delayed = {h for h in self._delayed if h.when() > now}
        if self._transport is not None:
            self._transport.sendto(datagram, addr)

    def _answer(self, client: FakeClient, data: bytes) -> None:
        verb = data[:5]
        if self._drop_next.get(verb, 0) > 0:
            self._drop_next[verb] -= 1
            return
        targets = [client]
        if self.answers_to_all and verb in (b"STATV", b"PACKS"):
            now = asyncio.get_running_loop().time()
            targets += [
                other
                for other in self.clients.values()
                if other is not client
                and other.answered
                and now - other.last_ping <= self.push_timeout
            ]
        for target in targets:
            self._send(_packet(self.spa_id, target.client_id, data), target.addr)

    def _received(self, data: bytes, addr: tuple[str, int]) -> None:
        if data == HELLO_REQUEST:
            if not self.silent:
                self.hellos += 1
                self.hello_times.append(asyncio.get_running_loop().time())
                answer = b"<HELLO>SPA" + self.mac.encode() + b"|" + self.name.encode()
                self._send(answer + b"</HELLO>", addr)
            return
        unpacked = _unpack(data)
        if unpacked is None:
            self.violations.append(f"malformed datagram {data[:40]!r}")
            return
        client_id, destination, payload = unpacked
        if destination != self.spa_id:
            return
        self.received.append((client_id, payload))
        if self.silent:  # it hears, and answers nothing
            return
        verb, body = payload[:5], payload[5:]
        loop = asyncio.get_running_loop()
        if verb == b"APING":
            client = self.clients.get(client_id)
            if client is None:
                client = self.clients[client_id] = FakeClient(client_id, addr)
            client.addr = addr
            client.answered = True
            client.last_ping = loop.time()
            self._answer(client, b"APING\x00")
            return
        client = self.clients.get(client_id)
        if client is None or not client.answered:
            self.ignored_before_ping += 1
            return
        client.addr = addr
        if verb == b"SFILE":
            self._answer(client, ("FILES," + ",".join(self.files)).encode())
        elif verb == b"STATU":
            if len(body) != 5:
                self.violations.append(f"malformed STATU {body!r}")
                return
            start = int.from_bytes(body[1:3], "big")
            length = int.from_bytes(body[3:5], "big")
            self._answer_read(client, start, length)
        elif verb == b"STATQ":
            self.acks += 1
        elif verb == b"SPACK":
            self._write(client, payload)
        else:
            self.violations.append(f"unknown verb {verb!r}")

    def _answer_read(self, client: FakeClient, start: int, length: int) -> None:
        self._tick_values_only()
        data = bytes(self.memory[start : start + length])
        parts = [data[i : i + CHUNK] for i in range(0, len(data), CHUNK)] or [b""]
        for index, part in enumerate(parts):
            next_index = index + 1 if index + 1 < len(parts) else 0
            if index in self._drop_chunks:
                self._drop_chunks.discard(index)
                continue
            self._answer(client, b"STATV" + bytes([index, next_index, len(part)]) + part)

    def _tick_values_only(self) -> None:
        """Bring the timeline up to now before answering a read."""
        if self._transport is not None:
            self._tick()

    def _write(self, client: FakeClient, data: bytes) -> None:
        # SPACK seq type length 46 cfg status address(2) value
        if len(data) < 14 or data[7] != len(data) - 8 or data[8] != 0x46:
            self.violations.append(f"malformed SPACK {data!r}")
            return
        seq = data[5]
        header = (data[6], data[9], data[10])
        address = int.from_bytes(data[11:13], "big")
        size = len(data) - 13
        value = int.from_bytes(data[13:], "big")
        if header != (0x0D, 3, 3):
            self.violations.append(f"SPACK with type and versions {header}")
        if address < CONFIG_START + CONFIG_LENGTH:
            self.violations.append(f"write into the config block at {address:#06x}")
        elif ALLOWED.get(address) != size:
            self.violations.append(f"write to {address:#06x} ({size} bytes)")
        elif address in (STEAM, AROMA, CHROMA) and value not in (0, 1):
            self.violations.append(f"write {value} to {address:#06x}")

        if self.ignore_next_writes > 0:
            self.ignore_next_writes -= 1
            self.writes.append(FakeWrite(client.client_id, address, value, size, "no_answer"))
            return
        if not self.answer_writes or address in self.ignore_writes_to:
            self.writes.append(FakeWrite(client.client_id, address, value, size, "no_answer"))
            return
        packs = self.packs_payload if self.packs_payload is not None else bytes([seq])
        outcome = self._apply_write(address, value)
        write = FakeWrite(client.client_id, address, value, size, outcome)
        self.writes.append(write)
        if outcome == "refused" and self.refused_start == "silent":
            return
        if self.packs_enabled:
            self._answer(client, b"PACKS" + packs)
        self._tick()
        if self.after_write is not None:
            self.after_write(write)

    def _apply_write(self, address: int, value: int) -> str:
        if address not in ALLOWED:
            return "ignored"
        if address == STEAM:
            if value == 1 and not self.steam_on:
                if self.tempoflex and self.locked_out:
                    return "refused"
                self._start_session(remote=True)
            elif value == 0 and self.steam_on:
                self._stop_session(self.now(), "remote")
            return "applied"
        if address in (AROMA, CHROMA):
            if not self.steam_on:
                return "ignored"
            self.memory[address] = value
            return "applied"
        if address == TARGET and self.whole_fahrenheit_only and value % 10:
            return "not_whole_f"
        if not self.steam_on:
            if self.writes_while_off == "ignored":
                return "while_off"
            self._set_word(address, value)
            return "while_off"
        self._set_word(address, value)
        return "applied"

    def _flush(self) -> None:
        """Push what changed since the last push to the clients that keep pinging."""
        current = bytes(self.memory)
        changed = [a for a in range(len(current)) if current[a] != self._pushed_view[a]]
        self._pushed_view = current
        if not changed or not self.pushes_enabled or self.silent or self._transport is None:
            return
        entries: list[tuple[int, bytes]] = []
        covered = -1
        for address in changed:
            if address <= covered:
                continue
            entries.append((address, current[address : address + 2]))
            covered = address + 1
        now = asyncio.get_running_loop().time()
        for client in list(self.clients.values()):
            if not client.answered or now - client.last_ping > self.push_timeout:
                continue
            for i in range(0, len(entries), 16):
                self.pushes_sent += 1
                part = entries[i : i + 16]
                data = b"STATP" + bytes([len(part)])
                data += b"".join(address.to_bytes(2, "big") + two for address, two in part)
                self._answer(client, data)


async def _main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    scale = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0
    module = FakeModule(port=port, time_scale=scale)
    await module.start()
    print(f"stand-in module {module.name} ({module.mac}) on 127.0.0.1:{module.port}")
    try:
        await asyncio.Event().wait()
    finally:
        await module.stop()


if __name__ == "__main__":
    asyncio.run(_main())
