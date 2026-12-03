"""The second review (2026-12-02): starts, ownership and shutdown under loss and odd timing.

The rules are in DESIGN sections 4 and 6; the reviewer's scenarios are the tests here. Each test failed on the code
before this mend, except the guards (marked as such):

1. A read answer never overrides bytes that a push reported after the read
   was asked for; "off by other hands" is believed from a push of 0x0100 = 0
   only.
2. "Ours" is forgotten whenever the unit is seen off, at a disconnect, and
   after a failed start whose off was not confirmed; when in doubt a running
   session is not ours and is left alone.
3. An off goes out whatever ``connected`` says, while there is a socket, and
   is sent again until the unit shows off, within a bound.
4. On is sent exactly once per start; unconfirmed, the start has failed and
   an off follows.
5. PACKS confirms nothing; only the unit showing the value does.
6. At close the off goes out first and early, and the whole close stays
   under 15 s.
7. "Ours" can be handed over across a reload (the Home Assistant side is in
   tests/ha/test_second_review.py); still under rule 2.
8. An assembled status block is accepted only with its fixed bytes; answers
   reach every client (the stand-in module can now do that too).
"""

from __future__ import annotations

import asyncio
from dataclasses import fields, replace
from typing import Any

import pytest

from custom_components.mrsteam_local.intouch2 import client as client_module, layout
from custom_components.mrsteam_local.intouch2.client import StartFailed, Timing, WriteFailed
from fake_module import FakeModule, FakeWrite

from .conftest import MakeClient, wait_for

STEAM, MINUTES, TARGET = layout.STEAM, layout.MINUTES, layout.TARGET_TEMPERATURE


def written(fake: FakeModule) -> list[tuple[int, int]]:
    return [(w.address, w.value) for w in fake.writes]


def ons(fake: FakeModule) -> int:
    return written(fake).count((STEAM, 1))


def offs(fake: FakeModule) -> list[FakeWrite]:
    return [w for w in fake.writes if (w.address, w.value) == (STEAM, 0)]


def real_ratios(factor: float = 0.1) -> Timing:
    """The real waiting times, all shortened by the same factor (numbers of tries unchanged)."""
    real = Timing()
    changes: dict[str, Any] = {}
    for item in fields(Timing):
        value = getattr(real, item.name)
        if isinstance(value, float):
            changes[item.name] = value * factor
        elif isinstance(value, tuple):
            changes[item.name] = tuple(part * factor for part in value)
    return replace(real, **changes)


def hold_read_answers(fake: FakeModule) -> tuple[list[tuple[Any, bytes]], Any]:
    """Hold the module's read answers back until ``release()`` is called."""
    held: list[tuple[Any, bytes]] = []
    real = fake._answer

    def answer(client: Any, data: bytes) -> None:
        if data.startswith(b"STATV"):
            held.append((client, data))
        else:
            real(client, data)

    def release() -> None:
        fake._answer = real  # type: ignore[method-assign]
        for client, data in held:
            real(client, data)
        held.clear()

    fake._answer = answer  # type: ignore[method-assign]
    return held, release


def time_the_offs(fake: FakeModule) -> list[float]:
    """When the module received each off (loop time)."""
    times: list[float] = []
    real = fake._write
    loop = asyncio.get_running_loop()

    def write(client: Any, data: bytes) -> None:
        real(client, data)
        if fake.writes and (fake.writes[-1].address, fake.writes[-1].value) == (STEAM, 0):
            times.append(loop.time())

    fake._write = write  # type: ignore[method-assign]
    return times


# -- 1. a read never overrides a newer push; off by other hands only from a push -----------------


async def test_a_read_older_than_the_push_of_on_does_not_undo_it(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """A read asked before the on (a resync, a refresh) lands after the push of on."""
    client = await make_client()
    held, release = hold_read_answers(fake)
    reader = asyncio.get_running_loop().create_task(client.read_status())
    await wait_for(lambda: len(held) == 3, what="the read answered and held back")

    def after(write: FakeWrite) -> None:
        if (write.address, write.value) == (STEAM, 1):
            release()  # the old answer (steam 0) arrives after PACKS and the push of on

    fake.after_write = after
    assert await client.start_session(12, 760) is True
    await reader
    assert client.snapshot().steam_on, "the old read did not set the steam back to off"
    assert client.started_by_us
    assert written(fake) == [(STEAM, 1), (MINUTES, 12), (TARGET, 760)]
    assert fake.steam_on
    assert (fake.word(MINUTES), fake.word(TARGET)) == (12, 760)


async def test_a_read_alone_showing_off_is_not_off_by_other_hands(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """A read (no push) says off during a start: the start fails and turns off; never "stopped"."""
    client = await make_client()
    fake.ignore_writes_to = {MINUTES}  # the minutes are read back
    real = fake._answer
    armed: list[bool] = []

    def answer(target: Any, data: bytes) -> None:
        if armed and data.startswith(b"STATV\x00"):
            armed.clear()
            data = data[:8] + b"\x00" + data[9:]  # 0x0100 reads 0, while the unit is on
        real(target, data)

    fake._answer = answer  # type: ignore[method-assign]

    def arm(write: FakeWrite) -> None:
        if (write.address, write.value) == (STEAM, 1):
            armed.append(True)

    fake.after_write = arm
    with pytest.raises(StartFailed) as failed:
        await client.start_session(12, 760)
    assert failed.value.step == "minutes"
    assert failed.value.off_confirmed
    assert written(fake)[-1] == (STEAM, 0), "an off followed"
    assert not fake.steam_on
    assert not client.started_by_us


# -- 2. "ours" is forgotten when in doubt ----------------------------------------------------------


async def test_after_a_failed_start_with_no_confirmed_off_a_wall_session_is_left_alone(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """The module falls silent; later someone starts at the wall; close leaves it alone."""
    client = await make_client()
    fake.silent = True  # it hears, answers nothing and does nothing
    with pytest.raises(StartFailed) as failed:
        await client.start_session(12, 760)
    assert not failed.value.off_confirmed
    assert not client.started_by_us
    fake.silent = False
    await wait_for(lambda: client.connected, what="connected again")
    fake.wall_start(minutes=30)
    await wait_for(lambda: client.snapshot().steam_on, what="the wall session")
    sent = [data for _, data in fake.received if data.startswith(b"SPACK")]
    await client.close()
    assert fake.steam_on, "the wall session was left alone"
    assert [data for _, data in fake.received if data.startswith(b"SPACK")] == sent


async def test_after_a_disconnect_a_running_session_is_not_ours(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """Our session ends unseen while disconnected; a wall session runs at reconnect."""
    client = await make_client()
    assert await client.start_session(12, 760)
    assert client.started_by_us
    fake.silent = True
    await wait_for(lambda: not client.connected, what="lost")
    assert not client.started_by_us, "when in doubt, not ours"
    fake.wall_stop()
    fake.wall_start(minutes=30)
    fake.silent = False
    await wait_for(lambda: client.connected, what="connected again")
    count = len(fake.writes)
    await client.close()
    assert fake.steam_on
    assert len(fake.writes) == count


# -- 3. an off goes out whatever "connected" says ---------------------------------------------------


async def test_the_off_after_a_failed_start_goes_out_while_believed_lost(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """The module hears and acts, but none of its answers arrive."""
    client = await make_client()
    fake.loss = 1.0
    with pytest.raises(StartFailed) as failed:
        await client.start_session(12, 760)
    assert failed.value.step == "on"
    assert not failed.value.off_confirmed
    assert not client.connected
    assert ons(fake) == 1
    assert offs(fake), "the off went out although the client believed the connection lost"
    assert not fake.steam_on
    assert not client.started_by_us


async def test_stop_while_believed_lost_still_sends_off(
    fake: FakeModule, make_client: MakeClient
) -> None:
    client = await make_client()
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    fake.loss = 1.0
    await wait_for(lambda: not client.connected, what="lost")
    with pytest.raises(WriteFailed):
        await client.stop_session()  # not confirmed: no answer arrives
    assert offs(fake)
    assert not fake.steam_on, "the off reached the unit"


# -- 4. on exactly once -------------------------------------------------------------------------------


async def test_on_is_sent_once_when_its_push_is_lost_and_the_wall_says_off(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """No PACKS, the push of on lost, OFF at the wall within the wait."""
    client = await make_client()
    fake.packs_enabled = False
    fake.drop_next(b"STATP", 1)

    def after(write: FakeWrite) -> None:
        if (write.address, write.value) == (STEAM, 1):
            asyncio.get_running_loop().call_later(0.05, fake.wall_stop)

    fake.after_write = after
    with pytest.raises(StartFailed) as failed:
        await client.start_session(12, 760)
    assert failed.value.step == "on"
    assert ons(fake) == 1, "on was not sent again after OFF at the wall"
    assert written(fake)[-1] == (STEAM, 0)
    assert not fake.steam_on
    assert not client.started_by_us


# -- 5. PACKS confirms nothing ----------------------------------------------------------------------------


async def test_a_late_packs_does_not_count_for_an_off(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """A PACKS of an earlier write arrives while the off is lost; the off is sent again."""
    client = await make_client()
    assert await client.start_session(12, 760)
    fake.ignore_next_writes = 1  # the first off is lost
    me = next(iter(fake.clients.values()))
    asyncio.get_running_loop().call_later(0.05, fake._answer, me, b"PACKS\x09")
    await client.stop_session()
    assert not fake.steam_on
    assert [w.outcome for w in offs(fake)] == ["no_answer", "applied"]
    assert not client.started_by_us


async def test_a_foreign_packs_does_not_stop_a_write_from_being_sent_again(
    fake: FakeModule, make_client: MakeClient
) -> None:
    client = await make_client()
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    fake.ignore_next_writes = 1
    me = next(iter(fake.clients.values()))
    asyncio.get_running_loop().call_later(0.05, fake._answer, me, b"PACKS\x09")
    await client.write(MINUTES, 12)
    assert fake.word(MINUTES) == 12
    assert [w.outcome for w in fake.writes] == ["no_answer", "applied"]


# -- 6. close: the off first and early, all of it under 15 s ---------------------------------------------


async def test_close_during_a_start_that_gets_no_answers_stays_under_15_s(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """At the real timing shortened ten times: 1.5 s here is 15 s."""
    timing = real_ratios(0.1)
    client = await make_client(timing=timing)
    times = time_the_offs(fake)
    fake.ignore_writes_to = {MINUTES}
    fake.drop_next(b"STATV", 10_000)  # every read answer is lost from now on
    loop = asyncio.get_running_loop()
    start = loop.create_task(client.start_session(12, 760))
    await wait_for(lambda: any(w.address == MINUTES for w in fake.writes), what="minutes sent")
    fake.answer_writes = False  # it takes and answers no write any more
    began = loop.time()
    await client.close()
    took = loop.time() - began
    assert took < 1.5, f"close took {took * 10:.1f} s at real speed"
    assert times, "an off went out"
    assert times[0] - began < timing.close_wait + 0.1, "the off went out early"
    with pytest.raises(StartFailed):
        await start


async def test_close_with_a_module_that_answers_pings_but_no_writes(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """(A guard) at real ratios, the off goes out at once and is sent again within the bound."""
    timing = real_ratios(0.1)
    client = await make_client(timing=timing)
    times = time_the_offs(fake)
    assert await client.start_session(12, 760)
    fake.answer_writes = False
    loop = asyncio.get_running_loop()
    began = loop.time()
    await client.close()
    took = loop.time() - began
    assert took < 1.5, f"close took {took * 10:.1f} s at real speed"
    assert times[0] - began < 0.05, "the off went out first"
    assert len(times) > 1, "sent again while the unit did not show off"
    assert fake.steam_on, "the unit takes no writes: its own timer ends the session"


# -- 7. a session handed over (the library side) --------------------------------------------------------


@pytest.mark.parametrize("steam_on", [True, False])
async def test_a_handed_over_session_is_believed_only_while_the_steam_is_on(
    fake: FakeModule, make_client: MakeClient, steam_on: bool
) -> None:
    if steam_on:
        fake.wall_start()
    client = await make_client(started_by_us=True)
    assert client.started_by_us is steam_on
    await client.close()
    assert not fake.steam_on
    assert written(fake) == ([(STEAM, 0)] if steam_on else [])


async def test_a_handed_over_session_is_forgotten_when_seen_off(
    fake: FakeModule, make_client: MakeClient
) -> None:
    fake.wall_start()
    client = await make_client(started_by_us=True)
    assert client.started_by_us
    fake.wall_stop()
    await wait_for(lambda: not client.snapshot().steam_on)
    assert not client.started_by_us
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    await client.close()
    assert fake.steam_on
    assert fake.writes == []


# -- 8. answers reach every client; the status block's fixed bytes -------------------------------------------


@pytest.mark.parametrize("to_all", [False, True])
async def test_the_stand_in_can_send_read_answers_to_every_client(
    fake: FakeModule, make_client: MakeClient, to_all: bool
) -> None:
    fake.answers_to_all = to_all
    first = await make_client(run=False)
    second = await make_client(run=False)
    sent: list[bytes] = []
    real = fake._send

    def send(datagram: bytes, addr: Any) -> None:
        sent.append(datagram)
        real(datagram, addr)

    fake._send = send  # type: ignore[method-assign]
    await first.read_status()
    to_second = [d for d in sent if b"<DESCN>" + second._client_id + b"</DESCN><DATAS>STATV" in d]
    assert len(to_second) == (3 if to_all else 0), "each chunk, addressed to the other client"


async def test_another_clients_read_of_the_same_length_is_not_taken_for_the_status_block(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """Seen on the real unit: another client's read answer was taken for one's own."""
    fake.answers_to_all = True
    first = await make_client(run=False)
    second = await make_client(run=False)
    loop = asyncio.get_running_loop()
    real_answer_read = fake._answer_read

    def answer_read(client: Any, start: int, length: int) -> None:
        if client.client_id == first._client_id and start == layout.STATUS_START:
            loop.call_later(0.05, real_answer_read, client, start, length)
        else:
            real_answer_read(client, start, length)

    fake._answer_read = answer_read  # type: ignore[method-assign]

    def asked() -> int:
        return sum(
            1 for cid, d in fake.received if cid == first._client_id and d.startswith(b"STATU")
        )

    before = asked()
    reading = loop.create_task(first.read_status())
    await wait_for(lambda: asked() > before, what="the status read asked")
    # Another client reads 82 bytes from 0x0000 at the same moment; its answer
    # reaches the first client before the first client's own.
    other = await second._read_block(0x0000, 82)
    assert other == bytes(fake.memory[0:82])
    await reading
    assert first.block(0x0100, 82) == bytes(fake.memory[0x0100:0x0152])
    assert first.snapshot().steam == 0
    assert first.snapshot().firmware == "MrSteam 90 v11.0"


async def test_two_clients_read_different_blocks_at_the_same_moment(
    fake: FakeModule, make_client: MakeClient
) -> None:
    fake.answers_to_all = True
    first = await make_client(run=False)
    second = await make_client(run=False)
    status = bytes(fake.memory[0x0100:0x0152])
    config = bytes(fake.memory[0:18])
    for _ in range(5):
        got = await asyncio.gather(
            first._read_block(0x0100, 82),
            second._read_block(0x0000, 18),
        )
        assert got == [status, config]
        got = await asyncio.gather(
            first._read_block(0x0000, 18),
            second._read_block(0x0100, 82),
        )
        assert got == [config, status]
    for client in (first, second):
        assert client.block(0x0100, 82) == status
        assert client.block(0x0000, 18) == config
        assert client.stats.read_retries == 0, "another client's chunks cost no retry"


async def test_answers_to_every_client_with_a_running_session(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """A guard: two clients with the module's real habit; a start, writes and reads still work."""
    fake.answers_to_all = True
    first = await make_client()
    second = await make_client()
    assert await first.start_session(12, 760)
    await wait_for(lambda: second.snapshot().steam_on)
    await second.write(TARGET, 740)
    await first.read_status()
    assert first.snapshot().target_temperature == 740
    assert first.started_by_us
    assert not second.started_by_us
    await second.close()
    assert fake.steam_on, "not the second client's session"
    await first.close()
    assert not fake.steam_on


def test_default_close_stays_under_15_seconds() -> None:
    timing = client_module.Timing()
    assert timing.close_wait + timing.off_window < 15


async def test_the_fixed_bytes_are_checked_only_for_the_known_layout(
    socket_enabled: None, make_client: MakeClient
) -> None:
    """A guard: a module with other structure files is only read; its bytes may sit elsewhere."""
    newer = FakeModule(files=("MrSt_C04.xml", "MrSt_S04.xml"))
    newer.memory[0x011D] = 0x0E
    newer._pushed_view = bytes(newer.memory)
    await newer.start()
    try:
        client = await make_client(module=newer, run=False)
        assert client.connected
        assert client.block(0x0100, 82) == bytes(newer.memory[0x0100:0x0152])
    finally:
        await newer.stop()


def test_status_block_fits() -> None:
    from fake_module import STATUS_BLOCK

    assert layout.status_block_fits(STATUS_BLOCK)
    for offset, value in ((0x1D, 0x0E), (0x23, 4), (0x24, 4)):
        changed = bytearray(STATUS_BLOCK)
        changed[offset] = value
        assert not layout.status_block_fits(bytes(changed))
    assert not layout.status_block_fits(STATUS_BLOCK[:81])
