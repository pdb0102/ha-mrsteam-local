"""The stand-in module on its own, spoken to with raw datagrams.

It must behave as DESIGN.md sections 4, 5 and 10 say, or the client tests
prove nothing.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from fake_module import (
    CONFIG_BLOCK,
    REAL_CONFIG_BLOCK,
    REAL_STATUS_BLOCK,
    STATUS_BLOCK,
    FakeModule,
    _packet,
    _unpack,
)

from .conftest import HOST, wait_for

ME = b"IOS00000000-0000-0000-0000-000000000001"
STEAM, AROMA, CHROMA, MINUTES, TARGET = 0x0100, 0x0102, 0x0103, 0x0105, 0x0108
FLAGS, MINUTES_LEFT, OUTPUTS = 0x010D, 0x0125, 0x0127


class Raw(asyncio.DatagramProtocol):
    """A bare UDP peer of the stand-in module."""

    def __init__(self) -> None:
        self.inbox: list[bytes] = []
        self.transport: asyncio.DatagramTransport | None = None

    def datagram_received(self, data: bytes, addr: object) -> None:
        """Keep it."""
        self.inbox.append(data)

    def data(self) -> list[bytes]:
        """The DATAS of every PACKT received."""
        return [unpacked[2] for d in self.inbox if (unpacked := _unpack(d)) is not None]

    def send(self, module: FakeModule, data: bytes) -> None:
        """Send one PACKT."""
        assert self.transport is not None
        self.transport.sendto(_packet(ME, module.spa_id, data))

    async def ask(
        self, module: FakeModule, data: bytes, verb: bytes, count: int = 1
    ) -> list[bytes]:
        """Send, and wait for `count` answers starting with `verb`."""
        self.inbox.clear()
        self.send(module, data)
        await wait_for(lambda: sum(1 for d in self.data() if d.startswith(verb)) >= count, 2)
        return [d for d in self.data() if d.startswith(verb)]


@pytest.fixture
async def raw(fake: FakeModule) -> AsyncIterator[Raw]:
    """A raw peer connected to the stand-in module."""
    loop = asyncio.get_running_loop()
    transport, protocol = await loop.create_datagram_endpoint(Raw, remote_addr=(HOST, fake.port))
    protocol.transport = transport
    yield protocol
    transport.close()


def spack(address: int, value: int, size: int, seq: int = 1) -> bytes:
    body = bytes([0x46, 3, 3]) + address.to_bytes(2, "big") + value.to_bytes(size, "big")
    return b"SPACK" + bytes([seq, 0x0D, len(body)]) + body


def test_initial_blocks_are_the_real_ones() -> None:
    assert len(REAL_STATUS_BLOCK) == 82
    assert REAL_CONFIG_BLOCK == CONFIG_BLOCK
    differ = [i for i in range(82) if REAL_STATUS_BLOCK[i] != STATUS_BLOCK[i]]
    # only the water flag and the drain bit: the fake starts drained
    assert [0x0100 + i for i in differ] == [FLAGS, OUTPUTS]


def test_loopback_only() -> None:
    with pytest.raises(ValueError, match="loopback"):
        FakeModule(host="192.0.2.1")


async def test_hello(fake: FakeModule, raw: Raw) -> None:
    assert raw.transport is not None
    raw.transport.sendto(b"<HELLO>1</HELLO>")
    await wait_for(lambda: raw.inbox)
    assert raw.inbox[0] == b"<HELLO>SPA00:00:5e:00:53:01|Test Steamer</HELLO>"


async def test_ping_gate(fake: FakeModule, raw: Raw) -> None:
    raw.send(fake, b"SFILE\x01")
    await asyncio.sleep(0.1)
    assert raw.data() == []
    assert fake.ignored_before_ping == 1
    assert await raw.ask(fake, b"APING", b"APING") == [b"APING\x00"]
    assert await raw.ask(fake, b"SFILE\x02", b"FILES") == [b"FILES,MrSt_C03.xml,MrSt_S03.xml"]


async def test_chunked_reads(fake: FakeModule, raw: Raw) -> None:
    await raw.ask(fake, b"APING", b"APING")
    chunks = await raw.ask(fake, b"STATU\x02\x01\x00\x00\x52", b"STATV", 3)
    assert [(c[5], c[6], c[7], len(c) - 8) for c in chunks] == [
        (0, 1, 39, 39),
        (1, 2, 39, 39),
        (2, 0, 4, 4),
    ]
    assert b"".join(c[8:] for c in chunks) == STATUS_BLOCK
    (config,) = await raw.ask(fake, b"STATU\x03\x00\x00\x00\x12", b"STATV")
    assert (config[5], config[6], config[7]) == (0, 0, 18)
    assert config[8:] == CONFIG_BLOCK


async def test_lost_chunk(fake: FakeModule, raw: Raw) -> None:
    await raw.ask(fake, b"APING", b"APING")
    fake.drop_chunk_once(0)
    chunks = await raw.ask(fake, b"STATU\x02\x01\x00\x00\x52", b"STATV", 2)
    assert [c[5] for c in chunks] == [1, 2]


async def test_write_answer_then_push(fake: FakeModule, raw: Raw) -> None:
    await raw.ask(fake, b"APING", b"APING")
    raw.inbox.clear()
    raw.send(fake, spack(STEAM, 1, 1, seq=9))
    await wait_for(lambda: any(d.startswith(b"STATP") for d in raw.data()))
    data = raw.data()
    assert data[0] == b"PACKS\x09"
    push = next(d for d in data if d.startswith(b"STATP"))
    entries = {int.from_bytes(push[6 + 4 * i : 8 + 4 * i], "big") for i in range(push[5])}
    assert STEAM in entries
    raw.send(fake, b"STATQ\x0a")
    await wait_for(lambda: fake.acks == 1)
    assert fake.steam_on
    assert fake.writes[-1].outcome == "applied"


async def test_pushes_only_to_clients_that_keep_pinging(fake: FakeModule, raw: Raw) -> None:
    fake.push_timeout = 0.2
    await raw.ask(fake, b"APING", b"APING")
    await asyncio.sleep(0.3)
    raw.inbox.clear()
    fake.wall_start()
    await asyncio.sleep(0.1)
    assert raw.data() == []


async def test_violations_are_recorded(fake: FakeModule, raw: Raw) -> None:
    await raw.ask(fake, b"APING", b"APING")
    for data in (
        spack(STEAM, 2, 1),
        spack(0x000B, 0, 2),
        spack(0x0101, 1, 1),
        spack(MINUTES, 5, 1),
    ):
        raw.send(fake, data)
    await wait_for(lambda: len(fake.violations) == 4)
    fake.violations.clear()  # keep the fixture's own check quiet
    fake.writes.clear()


# -- the session timeline ----------------------------------------------------------------------


async def test_session_timeline(fake: FakeModule) -> None:
    fake.wall_start(minutes=20)
    assert fake.memory[OUTPUTS] == 0x0D  # drain shut, heater, fill
    assert fake.memory[FLAGS] & 0x10
    assert fake.word(MINUTES_LEFT) == 20
    fake.advance(56)
    assert fake.memory[OUTPUTS] & 0x08 == 0, "filling is over after about 55 s"
    assert fake.memory[OUTPUTS] & 0x04
    blips = 0
    was = False
    for _ in range(120):  # one minute in half seconds
        fake.advance(0.5)
        now = bool(fake.memory[OUTPUTS] & 0x08)
        if now and not was:
            blips += 1
            assert not fake.memory[FLAGS] & 0x10, "the water flag drops during a refill"
        was = now
    assert blips == 2, "a refill blip every 25-30 s"
    assert fake.word(MINUTES_LEFT) == 19  # 116 s in: 18 min 4 s left, shown rounded up
    fake.advance(1200 - 116 - 1)
    assert fake.steam_on
    assert fake.word(MINUTES_LEFT) == 1
    fake.advance(1)
    assert not fake.steam_on
    assert fake.stops[-1][1] == "timer"
    assert (fake.word(MINUTES), fake.word(TARGET)) == (20, 780), "defaults at off"
    assert fake.word(MINUTES_LEFT) == 0
    assert fake.memory[OUTPUTS] == 0x01, "drain held shut after off"
    fake.advance(7199)
    assert fake.memory[OUTPUTS] == 0x01
    fake.advance(2)
    assert fake.memory[OUTPUTS] == 0x00, "AutoFlush lets go"
    assert not fake.memory[FLAGS] & 0x10


async def test_time_can_run_faster(socket_enabled: None) -> None:
    module = FakeModule(time_scale=600)
    await module.start()
    try:
        module.wall_start(minutes=2)
        await wait_for(lambda: not module.steam_on, timeout=2, what="two minutes at 600x")
    finally:
        await module.stop()


async def test_at_temperature_phase(socket_enabled: None) -> None:
    module = FakeModule(at_temperature_after=120)
    await module.start()
    try:
        module.wall_start()
        module.advance(121)
        if module.memory[OUTPUTS] & 0x08:  # in a refill blip
            module.advance(3)
        assert module.memory[OUTPUTS] & 0x0C == 0
    finally:
        await module.stop()


async def test_wall_buttons(fake: FakeModule) -> None:
    fake.wall_aroma()
    assert fake.memory[AROMA] == 0, "nothing while off"
    fake.wall_start()
    fake.wall_aroma()
    fake.wall_chroma()
    assert (fake.memory[AROMA], fake.memory[CHROMA]) == (1, 1)
    assert fake.memory[OUTPUTS] & 0x12 == 0x12
    fake.wall_stop()
    assert (fake.memory[AROMA], fake.memory[CHROMA]) == (0, 0)
    assert fake.stops[-1][1] == "wall"


async def test_chroma_on_a_tempoflex(socket_enabled: None) -> None:
    module = FakeModule(chroma_reaches_generator=False)
    await module.start()
    try:
        module.wall_start()
        module.wall_chroma()
        assert module.memory[CHROMA] == 0
    finally:
        await module.stop()


# -- the TempoFlex rule -------------------------------------------------------------------------


async def test_tempoflex_rule(fake: FakeModule, raw: Raw) -> None:
    await raw.ask(fake, b"APING", b"APING")
    await raw.ask(fake, spack(STEAM, 1, 1), b"PACKS")
    fake.advance(599)
    assert fake.steam_on
    fake.advance(2)
    assert not fake.steam_on
    assert fake.stops[-1][1] == "warm-up"
    assert fake.locked_out
    await raw.ask(fake, spack(STEAM, 1, 1), b"PACKS")
    assert not fake.steam_on
    assert fake.writes[-1].outcome == "refused"
    fake.advance(1800)
    assert not fake.locked_out


async def test_tempoflex_refusal_without_answer(socket_enabled: None) -> None:
    module = FakeModule(refused_start="silent")
    await module.start()
    try:
        module.lockout_until = module.now() + 1800
        loop = asyncio.get_running_loop()
        transport, peer = await loop.create_datagram_endpoint(Raw, remote_addr=(HOST, module.port))
        peer.transport = transport
        await peer.ask(module, b"APING", b"APING")
        peer.inbox.clear()
        peer.send(module, spack(STEAM, 1, 1))
        await asyncio.sleep(0.1)
        assert peer.data() == []
        assert module.writes[-1].outcome == "refused"
        transport.close()
    finally:
        await module.stop()


async def test_docked_start_lifts_the_lockout(fake: FakeModule) -> None:
    fake.lockout_until = fake.now() + 1800
    fake.wall_start()
    assert fake.steam_on
    assert not fake.locked_out
    fake.advance(700)
    assert fake.steam_on, "a start at the control has no 10-minute limit"


async def test_a_button_continues_a_remote_start(fake: FakeModule, raw: Raw) -> None:
    await raw.ask(fake, b"APING", b"APING")
    await raw.ask(fake, spack(STEAM, 1, 1), b"PACKS")
    fake.advance(120)
    fake.wall_button()
    fake.advance(600)
    assert fake.steam_on


# -- writes while off ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "while_off", "after_start"),
    [("kept", 9, 9), ("reset_at_start", 9, 20), ("ignored", 20, 20)],
)
async def test_writes_while_off(
    socket_enabled: None, mode: str, while_off: int, after_start: int
) -> None:
    module = FakeModule(writes_while_off=mode)
    await module.start()
    loop = asyncio.get_running_loop()
    transport, peer = await loop.create_datagram_endpoint(Raw, remote_addr=(HOST, module.port))
    peer.transport = transport
    try:
        await peer.ask(module, b"APING", b"APING")
        await peer.ask(module, spack(MINUTES, 9, 2), b"PACKS")
        assert module.word(MINUTES) == while_off
        await peer.ask(module, spack(STEAM, 1, 1), b"PACKS")
        assert module.word(MINUTES) == after_start
    finally:
        transport.close()
        await module.stop()


# -- faults -----------------------------------------------------------------------------------------


async def test_restart_forgets_clients(fake: FakeModule, raw: Raw) -> None:
    await raw.ask(fake, b"APING", b"APING")
    fake.restart()
    raw.send(fake, b"SFILE\x01")
    await asyncio.sleep(0.1)
    assert fake.ignored_before_ping == 1


async def test_silence(fake: FakeModule, raw: Raw) -> None:
    fake.restart(silent_for=0.2)
    raw.send(fake, b"APING")
    await asyncio.sleep(0.1)
    assert raw.data() == []
    await asyncio.sleep(0.2)
    assert await raw.ask(fake, b"APING", b"APING")


async def test_writes_without_answer(fake: FakeModule, raw: Raw) -> None:
    await raw.ask(fake, b"APING", b"APING")
    fake.answer_writes = False
    raw.inbox.clear()
    raw.send(fake, spack(STEAM, 1, 1))
    await asyncio.sleep(0.1)
    assert raw.data() == []
    assert not fake.steam_on


async def test_total_loss(fake: FakeModule, raw: Raw) -> None:
    fake.loss = 1.0
    raw.send(fake, b"APING")
    await asyncio.sleep(0.1)
    assert raw.inbox == []


async def test_writes_without_packs(fake: FakeModule, raw: Raw) -> None:
    """Firmware that never sends PACKS: the write is taken and pushed all the same."""
    await raw.ask(fake, b"APING", b"APING")
    fake.packs_enabled = False
    pushes = await raw.ask(fake, spack(STEAM, 1, 1), b"STATP")
    assert pushes
    assert fake.steam_on
    assert not [d for d in raw.data() if d.startswith(b"PACKS")]


async def test_whole_fahrenheit_only(socket_enabled: None) -> None:
    module = FakeModule(whole_fahrenheit_only=True)
    await module.start()
    loop = asyncio.get_running_loop()
    transport, peer = await loop.create_datagram_endpoint(Raw, remote_addr=(HOST, module.port))
    peer.transport = transport
    try:
        await peer.ask(module, b"APING", b"APING")
        await peer.ask(module, spack(STEAM, 1, 1), b"PACKS")
        await peer.ask(module, spack(TARGET, 783, 2), b"PACKS")
        assert module.word(TARGET) == 780, "43.5 °C is not a whole °F: not taken"
        assert module.writes[-1].outcome == "not_whole_f"
        await peer.ask(module, spack(TARGET, 790, 2), b"PACKS")
        assert module.word(TARGET) == 790
    finally:
        transport.close()
        await module.stop()


async def test_ignore_next_writes_and_the_hook(fake: FakeModule, raw: Raw) -> None:
    await raw.ask(fake, b"APING", b"APING")
    seen: list[tuple[int, int]] = []
    fake.after_write = lambda write: seen.append((write.address, write.value))
    fake.ignore_next_writes = 1
    raw.send(fake, spack(STEAM, 1, 1))
    await asyncio.sleep(0.1)
    assert not fake.steam_on
    assert fake.writes[-1].outcome == "no_answer"
    await raw.ask(fake, spack(STEAM, 1, 1), b"PACKS")
    assert fake.steam_on
    assert seen == [(STEAM, 1)], "the hook runs only for writes the module took"


# -- the room temperature at the wall control -------------------------------------------------------

ROOM_ROUNDED, ROOM = 0x0116, 0x0128
PLACEHOLDERS = (450, 500)


def room(module: FakeModule) -> tuple[int, int]:
    """The two room temperature words: 0x0128, then 0x0116."""
    return module.word(ROOM), module.word(ROOM_ROUNDED)


def pushed_onto(memory: bytes, raw: Raw) -> bytearray:
    """`memory` with every STATP entry the peer received applied to it."""
    result = bytearray(memory)
    for data in raw.data():
        if data.startswith(b"STATP"):
            for i in range(data[5]):
                entry = data[6 + 4 * i : 10 + 4 * i]
                address = int.from_bytes(entry[:2], "big")
                result[address : address + 2] = entry[2:]
    return result


async def test_room_temperature_placeholders_by_default(fake: FakeModule) -> None:
    assert room(fake) == PLACEHOLDERS
    fake.set_room_temperature(523)
    fake.wall_button()
    assert room(fake) == PLACEHOLDERS, "no session: no reading"


async def test_room_temperature_needs_a_press_during_the_session(
    fake: FakeModule, raw: Raw
) -> None:
    await raw.ask(fake, b"APING", b"APING")
    fake.wall_button()  # before the session: does not count
    await raw.ask(fake, spack(STEAM, 1, 1), b"PACKS")
    fake.advance(300)
    assert fake.steam_on
    assert not fake.control_engaged
    assert room(fake) == PLACEHOLDERS, "a start by a write alone shows no reading"
    fake.wall_set(temperature=790)
    assert fake.control_engaged
    assert room(fake) == (470, 520)


@pytest.mark.parametrize("press", ["wall_start", "wall_set", "wall_button", "wall_aroma"])
async def test_any_button_engages_the_control(fake: FakeModule, raw: Raw, press: str) -> None:
    await raw.ask(fake, b"APING", b"APING")
    await raw.ask(fake, spack(STEAM, 1, 1), b"PACKS")
    assert room(fake) == PLACEHOLDERS
    getattr(fake, press)()
    assert fake.control_engaged
    assert room(fake) == (470, 520)


@pytest.mark.parametrize(
    ("reading", "rounded"), [(470, 520), (486, 540), (523, 570), (551, 600), (450, 500)]
)
async def test_the_rounded_word_follows_the_reading(
    fake: FakeModule, reading: int, rounded: int
) -> None:
    fake.wall_start()
    fake.set_room_temperature(reading)
    assert room(fake) == (reading, rounded)


async def test_room_temperature_changes_are_pushed(fake: FakeModule, raw: Raw) -> None:
    await raw.ask(fake, b"APING", b"APING")
    fake.wall_start()
    await asyncio.sleep(0.1)
    before = bytes(fake.memory)
    raw.inbox.clear()
    fake.set_room_temperature(486)
    await wait_for(lambda: any(d.startswith(b"STATP") for d in raw.data()))
    after = pushed_onto(before, raw)
    assert int.from_bytes(after[ROOM : ROOM + 2], "big") == 486
    assert int.from_bytes(after[ROOM_ROUNDED : ROOM_ROUNDED + 2], "big") == 540


async def test_placeholders_about_a_second_after_off(fake: FakeModule, raw: Raw) -> None:
    await raw.ask(fake, b"APING", b"APING")
    fake.wall_start()
    fake.set_room_temperature(551)
    assert room(fake) == (551, 600)
    fake.wall_stop()
    assert room(fake) == (551, 600), "kept for about a second"
    fake.advance(0.5)
    assert room(fake) == (551, 600)
    before = bytes(fake.memory)
    raw.inbox.clear()
    fake.advance(0.6)
    assert room(fake) == PLACEHOLDERS
    await wait_for(lambda: any(d.startswith(b"STATP") for d in raw.data()))
    after = pushed_onto(before, raw)
    assert int.from_bytes(after[ROOM : ROOM + 2], "big") == 450
    assert int.from_bytes(after[ROOM_ROUNDED : ROOM_ROUNDED + 2], "big") == 500
    # The next session starts without a reading again.
    await raw.ask(fake, spack(STEAM, 1, 1), b"PACKS")
    fake.advance(5)
    assert room(fake) == PLACEHOLDERS


async def test_placeholders_after_the_timer_ends_the_session(fake: FakeModule) -> None:
    fake.wall_start(minutes=10)
    fake.set_room_temperature(523)
    assert room(fake) == (523, 570)
    fake.advance(600 + 2)
    assert not fake.steam_on
    assert room(fake) == PLACEHOLDERS


async def test_a_unit_that_keeps_the_last_reading_after_off(fake: FakeModule, raw: Raw) -> None:
    # The reference unit did both: placeholders one second after one off, and
    # the last reading kept for over an hour after the next.
    fake.room_reset_delay = None
    await raw.ask(fake, b"APING", b"APING")
    fake.wall_start()
    fake.set_room_temperature(487)
    fake.wall_stop()
    fake.advance(3600)
    assert room(fake) == (487, 540), "the reading of the session that ended"
    # The next session, started by a write: still that old reading.
    fake.set_room_temperature(470)
    await raw.ask(fake, spack(STEAM, 1, 1), b"PACKS")
    fake.advance(60)
    assert fake.steam_on
    assert room(fake) == (487, 540)
    fake.wall_button()
    assert room(fake) == (470, 520), "live again once someone uses the control"
