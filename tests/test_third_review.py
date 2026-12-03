"""The third review (2026-12-02): ownership at shutdown, the off's repeats, and reads.

The rules are in DESIGN sections 4 and 6; the reviewer's scenarios are the tests here; each test failed on the code
before this mend, except the guards (marked as such). The Home Assistant side
(the hand-over across a reload) is in tests/ha/test_third_review.py.

2. "Ours" is decided when shutdown begins: a connection lost during the
   close neither stops the off nor clears "ours" (the next client of a
   reload is still told).
3. The off is sent first and on time, every ``off_interval``: waiting for a
   read-back never delays a repeat, and a push showing off ends it at once.
4. A read that contradicts what is known (above all the latest push about
   on/off) is believed only when a second read agrees: a read answer carries
   no sequence, so a straggler of an older read can arrive as the answer to
   a newer one.
5. Reads get five tries.
6. A chunk of another client's read spliced into the status block is found
   out by the same rule: it contradicts the bytes known there.

A small seeded stress run  closes the file.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import replace
import random
from typing import Any

import pytest

from custom_components.mrsteam_local.intouch2 import layout
from custom_components.mrsteam_local.intouch2.client import (
    Busy,
    ConnectError,
    Intouch2Client,
    Intouch2Error,
    ReadFailed,
    StartFailed,
    StartRefused,
    StartStopped,
    Timing,
    WriteFailed,
)
from custom_components.mrsteam_local.intouch2.layout import WriteRefused
from fake_module import FakeModule

from .conftest import FAST, HOST, MakeClient, wait_for
from .test_second_review import hold_read_answers, real_ratios, time_the_offs

STEAM, MINUTES, TARGET = layout.STEAM, layout.MINUTES, layout.TARGET_TEMPERATURE
OFF_SPACK_END = b"\x01\x00\x00</DATAS></PACKT>"  # SPACK ... address 0x0100, value 0


def leave_reads_unanswered(fake: FakeModule) -> None:
    """From now on the module answers no read; pushes, pings and PACKS still go out."""
    real = fake._answer

    def answer(client: Any, data: bytes) -> None:
        if not data.startswith(b"STATV"):
            real(client, data)

    fake._answer = answer  # type: ignore[method-assign]


def time_the_offs_heard(fake: FakeModule) -> list[float]:
    """When an off reached the module, whether or not it answers (a silent one too)."""
    times: list[float] = []
    real = fake._received
    loop = asyncio.get_running_loop()

    def received(data: bytes, addr: Any) -> None:
        if b"<DATAS>SPACK" in data and data.endswith(OFF_SPACK_END):
            times.append(loop.time())
        real(data, addr)

    fake._received = received  # type: ignore[method-assign]
    return times


# -- 2. "ours" is decided when shutdown begins --------------------------------------------------


@pytest.mark.parametrize("lost_during_close", [False, True])
async def test_a_connection_lost_while_closing_keeps_the_session_ours(
    fake: FakeModule, make_client: MakeClient, lost_during_close: bool
) -> None:
    """The module falls silent; the client counts it lost while the close's off goes out.

    At the real timing shortened ten times (lost after 1.5 s, off window 0.8 s).
    False: closed right after the silence began, long before it counts as
    lost; "ours" held there before this mend too, but the off's repeats came
    only every off_interval + read_timeout (finding 3), so it failed as well.
    """
    timing = real_ratios(0.1)
    client = await make_client(timing=timing)
    assert await client.start_session(12, 760)
    assert client.started_by_us
    loop = asyncio.get_running_loop()
    await wait_for(
        lambda: (
            client._last_ping_answer is not None and loop.time() - client._last_ping_answer < 0.05
        ),
        what="a ping just answered",
    )
    fake.silent = True  # it hears, answers nothing and does nothing
    if lost_during_close:
        # Close 0.4 s before the client counts the module lost: the loss
        # falls in the middle of the close's off window.
        await wait_for(
            lambda: loop.time() - (client._last_ping_answer or 0) > timing.lost_after - 0.4,
            what="close to counting it lost",
        )
    offs = time_the_offs_heard(fake)
    began = loop.time()
    await client.close()
    took = loop.time() - began
    assert offs, "an off went out"
    assert offs[0] - began < 0.05, "the off went out first"
    assert len(offs) >= 6, f"sent again through the whole window ({len(offs)})"
    assert took < 1.5, f"close took {took * 10:.1f} s at real speed"
    assert fake.steam_on, "the silent module did nothing"
    assert client.started_by_us, "still ours: a reload's next client must be told"


# -- 3. the off goes out on time, whatever a read is waiting for ----------------------------------


async def test_off_repeats_go_out_on_time_while_a_read_waits(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """A refresh holds the read lock; the off's repeats must not wait for it."""
    client = await make_client()
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    times = time_the_offs(fake)
    leave_reads_unanswered(fake)
    fake.ignore_writes_to = {STEAM}  # no off is taken
    loop = asyncio.get_running_loop()
    reader = loop.create_task(client.read_status())  # holds the read lock through its tries
    await asyncio.sleep(0.01)
    began = loop.time()
    with pytest.raises(WriteFailed):
        await client.stop_session()
    await asyncio.gather(reader, return_exceptions=True)
    gaps = [later - earlier for earlier, later in zip([began, *times], times, strict=False)]
    assert len(times) >= round(FAST.off_window / FAST.off_interval) - 2, times
    assert max(gaps) < FAST.off_interval + 0.08, f"a repeat was late: {gaps}"


async def test_a_push_of_off_ends_the_off_at_once_while_a_read_waits(
    fake: FakeModule, make_client: MakeClient
) -> None:
    client = await make_client()
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    times = time_the_offs(fake)
    leave_reads_unanswered(fake)
    fake.ignore_next_writes = 1  # the first off is lost; the second is taken and pushed
    loop = asyncio.get_running_loop()
    reader = loop.create_task(client.read_status())
    await asyncio.sleep(0.01)
    began = loop.time()
    await client.stop_session()
    took = loop.time() - began
    await asyncio.gather(reader, return_exceptions=True)
    assert not fake.steam_on
    assert not client.snapshot().steam_on
    assert len(times) == 2
    assert took < 2 * FAST.off_interval + 0.08, f"took {took:.2f} s"


async def test_the_off_is_still_confirmed_by_reading_back(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """A guard: with no pushes at all, the read-back (two reads that agree) confirms the off."""
    client = await make_client()
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    fake.pushes_enabled = False
    await client.stop_session()
    assert not fake.steam_on
    assert not client.snapshot().steam_on


# -- 4. a read against what is known needs a second read ----------------------------------------------


async def test_a_late_answer_of_an_older_read_does_not_undo_the_push_of_on(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """A read asked while off answers late, as the answer to a read after the on."""
    client = await make_client()
    held, release = hold_read_answers(fake)
    with pytest.raises(ReadFailed):
        await client.read_status()  # asked while off; its answers are held back
    stale = list(held[:3])  # one whole answer: chunks 0, 1, 2, steam off
    release()
    real = fake._answer
    assert await client.start_session(12, 750)
    assert client.started_by_us
    assert fake.steam_on
    fake.drop_next(b"STATV", 3)  # the fresh answer is lost ...
    loop = asyncio.get_running_loop()
    task = loop.create_task(client.read_status())
    await asyncio.sleep(0.05)
    for target, data in stale:  # ... and the late one arrives now
        real(target, data)
    await task
    assert client.snapshot().steam_on, "the late answer did not turn the session off"
    assert client.started_by_us
    assert client.stats.reads_doubted == 1
    await client.close()
    assert not fake.steam_on, "the session started here was turned off at close"


async def test_one_read_against_the_push_is_not_enough(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """One read says off after the push of on: not believed; two reads that agree are."""
    client = await make_client()
    assert await client.start_session(12, 760)
    real = fake._answer
    flips = [True]

    def answer(target: Any, data: bytes) -> None:
        if flips and data.startswith(b"STATV\x00"):
            flips.clear()
            data = data[:8] + b"\x00" + data[9:]  # this one answer says 0x0100 = 0
        real(target, data)

    fake._answer = answer  # type: ignore[method-assign]
    await client.read_status()
    assert client.snapshot().steam_on
    assert client.started_by_us
    assert client.stats.reads_doubted == 1
    # A real off that no push tells: two reads agree, and it is believed.
    fake.pushes_enabled = False
    fake.wall_stop()
    await client.read_status()
    assert not client.snapshot().steam_on
    assert not client.started_by_us
    assert client.stats.reads_doubted == 2


async def test_an_error_flag_in_one_read_alone_is_not_believed(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """The error flags decide whether a start may go out: the same rule holds for them."""
    client = await make_client()
    fake.set_errors(0x0004)  # Prr1, pushed
    await wait_for(lambda: client.snapshot().problem, what="the push of the error")
    real = fake._answer
    flips = [True]

    def answer(target: Any, data: bytes) -> None:
        if flips and data.startswith(b"STATV\x00"):
            flips.clear()
            at = 8 + layout.ERRORS - layout.STATUS_START
            data = data[:at] + b"\x00\x00" + data[at + 2 :]  # this one answer says no error
        real(target, data)

    fake._answer = answer  # type: ignore[method-assign]
    await client.read_status()
    assert client.snapshot().problem, "one read alone does not clear the error"
    with pytest.raises(StartRefused):
        await client.start_session(12, 760)


async def test_a_push_between_two_reads_is_not_their_agreement(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """Two stale answers with a push of the byte between them: the second is a new doubt."""
    client = await make_client(run=False)
    stale = bytearray(client.block(0x0100, 82))
    stale[0] = 1  # says on; the unit is off
    assert client._in_doubt(0x0100, bytes(stale), client._message_number)
    client._push([(0x0100, b"\x00\x00")])  # the unit pushes: off
    assert client._in_doubt(0x0100, bytes(stale), client._message_number)
    assert not client._in_doubt(0x0100, bytes(stale), client._message_number), (
        "two reads in a row that agree"
    )


# -- 5. five tries ----------------------------------------------------------------------------------------


def test_reads_get_five_tries() -> None:
    assert Timing().read_tries == 5


async def test_a_read_succeeds_at_its_fifth_try(fake: FakeModule, make_client: MakeClient) -> None:
    client = await make_client(run=False, timing=real_ratios(0.1))
    fake.drop_next(b"STATV", 3 * 4)  # four whole answers lost
    await client.read_status()
    assert client.stats.read_retries == 4


# -- 6. a foreign chunk spliced in -------------------------------------------------------------------------


async def test_a_foreign_chunk_spliced_into_the_status_block_is_found_out(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """Our chunk 1 lost; chunk 1 of another client's read (82 bytes elsewhere) comes in its place.

    The fixed bytes all sit in chunk 0, so they cannot tell. The bytes known
    at those places can.
    """
    client = await make_client(run=False)
    held, release = hold_read_answers(fake)
    loop = asyncio.get_running_loop()
    reading = loop.create_task(client.read_status())
    await wait_for(lambda: len(held) == 3, what="our answer held back")
    ours = list(held)
    held.clear()
    release()  # from now on the module answers as usual
    target = ours[0][0]
    foreign = b"STATV\x01\x02\x27" + bytes(range(1, 40))
    for data in (ours[0][1], foreign, ours[2][1]):
        fake._answer(target, data)
    await reading
    assert client.block(0x0100, 82) == bytes(fake.memory[0x0100:0x0152])
    assert client.stats.reads_doubted == 1


# -- a small seeded stress run  --------------------------------------------------------

STRESS_SEEDS = range(20)
STRESS_TIMING = replace(FAST, lost_after=1.5, resync_interval=0.7, close_wait=0.3)


async def _keep_reading(client: Intouch2Client, stop: asyncio.Event) -> None:
    """Another client reading both blocks all the time (its answers reach ours too)."""
    while not stop.is_set():
        for start, length in (
            (layout.STATUS_START, layout.STATUS_LENGTH),
            (layout.CONFIG_START, layout.CONFIG_LENGTH),
        ):
            with contextlib.suppress(Intouch2Error):
                await client._read_block(start, length, tries=1)
        await asyncio.sleep(0.005)


async def _stress(seed: int) -> list[str]:
    """Loss, lost writes, answers to every client, wall presses, a close at an odd moment."""
    rng = random.Random(seed)
    problems: list[str] = []

    def note(text: str) -> None:
        problems.append(f"seed {seed}: {text}")

    fake = FakeModule(seed=seed)
    await fake.start()
    fake.answers_to_all = True
    loop = asyncio.get_running_loop()
    timing = STRESS_TIMING
    bound = timing.close_wait + timing.off_window + 0.5
    ours = Intouch2Client(HOST, fake.port, expected_mac=fake.mac, timing=timing)
    other = Intouch2Client(HOST, fake.port, expected_mac=fake.mac, timing=timing)
    stop = asyncio.Event()
    tasks: list[asyncio.Task[Any]] = []
    try:
        try:
            await ours.connect()
            await other.connect()
        except ConnectError:
            return problems
        tasks += [
            loop.create_task(ours.run()),
            loop.create_task(other.run()),
            loop.create_task(_keep_reading(other, stop)),
        ]
        fake.loss = rng.choice([0.0, 0.1, 0.3])
        wall = rng.random() < 0.3
        for round_ in range(3):
            if not ours.connected:
                await asyncio.sleep(0.3)
            ons_before = sum(1 for w in fake.writes if (w.address, w.value) == (STEAM, 1))
            if rng.random() < 0.4:
                fake.ignore_next_writes = rng.choice([1, 1, 2, 3])
            walled = wall and not fake.steam_on
            if walled:
                tasks.append(loop.create_task(_press_off_later(fake, rng.uniform(0.0, 0.5))))
            closer = None
            if round_ == 2 and rng.random() < 0.5:
                closer = loop.create_task(_close_later(ours, rng.uniform(0.0, 0.6)))
            try:
                started = await asyncio.wait_for(ours.start_session(12, 750), 30)
                if started and not walled and closer is None:
                    if not fake.steam_on:
                        note("start returned True but the unit is off")
                    if ours.connected and not ours.started_by_us:
                        note("start returned True, connected, but not ours")
            except StartStopped as err:
                if not walled and fake.steam_on:
                    note(f"StartStopped({err.step}) with no wall press, and the unit on")
            except StartFailed as err:
                if err.off_confirmed and fake.steam_on:
                    note(f"StartFailed({err.step}) with its off confirmed, and the unit on")
                if ours.started_by_us and closer is None:
                    note("ours after a failed start")
            except StartRefused, Busy, WriteRefused:
                pass
            except TimeoutError:
                note("a start took more than 30 s")
            ons_after = sum(1 for w in fake.writes if (w.address, w.value) == (STEAM, 1))
            if ons_after - ons_before > 1:
                note(f"on received {ons_after - ons_before} times in one start")
            if closer is not None:
                if await closer > bound:
                    note("close took too long")
                break
            if rng.random() < 0.7:
                try:
                    await asyncio.wait_for(ours.stop_session(), 30)
                    if fake.steam_on:
                        note("stop_session returned, and the unit is on")
                    if ours.started_by_us:
                        note("ours after a confirmed stop")
                except Intouch2Error:
                    pass
                except TimeoutError:
                    note("stop_session hung")
        began = loop.time()
        try:
            await asyncio.wait_for(ours.close(), 30)
        except TimeoutError:
            note("close hung")
        if loop.time() - began > bound:
            note("the final close took too long")
        if fake.violations:
            note(f"violations {fake.violations}")
        for write in fake.writes:
            if write.address == MINUTES and write.value > layout.HARD_MAX_MINUTES:
                note(f"minutes {write.value}")
            if write.address == TARGET and write.value > layout.HARD_MAX_TEMPERATURE:
                note(f"temperature {write.value}")
    finally:
        stop.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await ours.close()
        await other.close()
        await fake.stop()
    return problems


async def _press_off_later(fake: FakeModule, seconds: float) -> None:
    await asyncio.sleep(seconds)
    fake.wall_stop()


async def _close_later(client: Intouch2Client, seconds: float) -> float:
    await asyncio.sleep(seconds)
    loop = asyncio.get_running_loop()
    began = loop.time()
    await client.close()
    return loop.time() - began


async def test_a_small_seeded_stress_run(socket_enabled: None) -> None:
    results = await asyncio.gather(*(_stress(seed) for seed in STRESS_SEEDS))
    assert [problem for found in results for problem in found] == []


# -- the hand-over across a reload: only with the marker, only while the steam is on ------------


async def test_nothing_is_sent_when_the_handed_over_session_already_ended(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """The unit shows off at the first connect: the marker counts for nothing, no off goes out."""
    assert not fake.steam_on
    offs = time_the_offs_heard(fake)
    second = await make_client(started_by_us=True)
    await asyncio.sleep(0.3)
    assert not second.started_by_us
    assert offs == []


async def test_a_wall_session_without_the_marker_is_left_alone(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """No hand-over marker: a running session is not ours and gets no off."""
    fake.wall_start()
    offs = time_the_offs_heard(fake)
    client = await make_client()
    await asyncio.sleep(0.3)
    assert fake.steam_on and not client.started_by_us
    assert offs == []
