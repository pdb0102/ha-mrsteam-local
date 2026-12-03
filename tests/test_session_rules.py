"""The rules around a start, against the stand-in module (DESIGN sections 4-8).

These came from the first review (2026-12-02) and the decisions on it.
Each test failed on the first build:

1. Closing during a start lets it finish (bounded), then sends off; a session
   this client started is turned off at close, one started elsewhere is not.
2. No fighting the wall: a write is confirmed once the unit shows the value
   after the send, with or without PACKS; on is never sent again once the
   unit has shown on; off by other hands stops the sequence.
3. An off during a start waits for it, then goes out at once; a second start
   is ignored; nothing waits to be sent later.
4. Hard caps (60 minutes, raw 830) whatever the unit reports; limits that make
   no sense fail closed.
5. A unit that takes only whole °F is found out by reading back.
7. Any error at all after on was sent leads to an off.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import replace
from typing import Any

import pytest

from custom_components.mrsteam_local.intouch2 import client as client_module, layout
from custom_components.mrsteam_local.intouch2.client import Intouch2Client, StartFailed, WriteFailed
from custom_components.mrsteam_local.intouch2.layout import Limits, WriteRefused
from fake_module import FakeModule, FakeWrite

from .conftest import FAST, HOST, MakeClient, check_fake, spack_count, wait_for

STEAM, MINUTES, TARGET = layout.STEAM, layout.MINUTES, layout.TARGET_TEMPERATURE


def _with(**changes: Any) -> client_module.Timing:
    return replace(FAST, **changes)


def written(fake: FakeModule) -> list[tuple[int, int]]:
    return [(w.address, w.value) for w in fake.writes]


def ons(fake: FakeModule) -> int:
    return written(fake).count((STEAM, 1))


def unit_with_limits(
    max_minutes: int = 60, min_temperature: int = 480, max_temperature: int = 880, **kwargs: Any
) -> FakeModule:
    """A stand-in module that reports other limits about itself."""
    module = FakeModule(**kwargs)
    module.memory[0x0113:0x0115] = max_minutes.to_bytes(2, "big")
    module.memory[0x000B:0x000D] = min_temperature.to_bytes(2, "big")
    module.memory[0x000D:0x000F] = max_temperature.to_bytes(2, "big")
    module._pushed_view = bytes(module.memory)
    return module


def wall_off_after_on(fake: FakeModule) -> None:
    """Somebody presses OFF at the wall the moment the unit has taken our on."""

    def hook(write: FakeWrite) -> None:
        if (write.address, write.value) == (STEAM, 1):
            fake.wall_stop()

    fake.after_write = hook


# -- 1. closing ---------------------------------------------------------------------------


async def test_close_during_a_start_lets_it_finish_and_ends_off(fake: FakeModule) -> None:
    """Review finding 1."""
    client = Intouch2Client(HOST, fake.port, expected_mac=fake.mac, timing=FAST)
    await client.connect()
    run = asyncio.get_running_loop().create_task(client.run())
    fake.ignore_writes_to = {MINUTES}
    task = asyncio.get_running_loop().create_task(client.start_session(12, 760))
    await wait_for(lambda: any(w.address == MINUTES for w in fake.writes), what="minutes sent")
    run.cancel()
    await client.close()
    assert not fake.steam_on, "the start was let finish; it failed and turned the steam off"
    assert written(fake)[-1] == (STEAM, 0)
    with pytest.raises(StartFailed):
        await task


@pytest.mark.parametrize("yields", [0, 1, 2, 3])
async def test_a_cancelled_start_then_close_ends_off(
    fake: FakeModule, make_client: MakeClient, yields: int
) -> None:
    """Review finding 1: the caller gives up, the client is closed at once."""
    client = await make_client()
    fake.ignore_writes_to = {MINUTES}
    task = asyncio.get_running_loop().create_task(client.start_session(12, 760))
    await wait_for(lambda: any(w.address == MINUTES for w in fake.writes), what="minutes sent")
    task.cancel()
    for _ in range(yields):
        await asyncio.sleep(0)
    await client.close()
    assert not fake.steam_on
    with contextlib.suppress(asyncio.CancelledError, StartFailed):
        await task


async def test_close_turns_off_a_session_this_client_started(
    fake: FakeModule, make_client: MakeClient
) -> None:
    client = await make_client()
    assert await client.start_session(12, 760) is True
    assert client.started_by_us
    await client.close()
    assert not fake.steam_on
    assert written(fake) == [(STEAM, 1), (MINUTES, 12), (TARGET, 760), (STEAM, 0)]


async def test_close_leaves_a_wall_session_alone(fake: FakeModule, make_client: MakeClient) -> None:
    client = await make_client()
    fake.wall_start(minutes=30)
    await wait_for(lambda: client.snapshot().steam_on)
    assert not client.started_by_us
    await client.close()
    assert fake.steam_on
    assert fake.writes == []


async def test_a_session_that_ended_is_no_longer_ours(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """Started here, stopped at the wall, started again at the wall: left alone at close."""
    client = await make_client()
    assert await client.start_session(12, 760)
    fake.wall_stop()
    await wait_for(lambda: not client.snapshot().steam_on)
    assert not client.started_by_us
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    count = len(fake.writes)
    await client.close()
    assert fake.steam_on
    assert len(fake.writes) == count


async def test_close_stops_a_start_that_runs_too_long(socket_enabled: None) -> None:
    """The wait at close is bounded; the start is then stopped, and that turns it off."""
    fake = FakeModule()
    await fake.start()
    try:
        client = Intouch2Client(
            HOST, fake.port, expected_mac=fake.mac, timing=_with(close_wait=0.3, write_tries=50)
        )
        await client.connect()
        fake.ignore_writes_to = {MINUTES}
        task = asyncio.get_running_loop().create_task(client.start_session(12, 760))
        await wait_for(lambda: any(w.address == MINUTES for w in fake.writes), what="minutes sent")
        loop = asyncio.get_running_loop()
        began = loop.time()
        await client.close()
        assert loop.time() - began < 2, "bounded"
        assert not fake.steam_on, "stopping the start turned the steam off (finding 7)"
        assert written(fake)[-1] == (STEAM, 0)
        with pytest.raises(StartFailed) as failed:
            await task  # the caller hears of a failed start, not of a cancellation
        assert isinstance(failed.value.cause, asyncio.CancelledError)
        assert failed.value.off_confirmed
        check_fake(fake)
    finally:
        await fake.stop()


# -- 2. no fighting the wall -------------------------------------------------------------------


@pytest.mark.parametrize("packs", ["answered", "lost", "never"])
async def test_on_is_never_sent_again_after_the_unit_showed_on(
    fake: FakeModule, make_client: MakeClient, packs: str
) -> None:
    """Review finding 2."""
    client = await make_client()
    if packs == "lost":
        fake.drop_next(b"PACKS")
    elif packs == "never":
        fake.packs_enabled = False
    wall_off_after_on(fake)
    with pytest.raises(client_module.StartStopped) as stopped:
        await client.start_session(12, 760)
    assert stopped.value.step == "minutes"
    # The minutes may have gone out before the push of the OFF arrived (it
    # comes in a datagram of its own); nothing goes out once it has.
    assert written(fake) in ([(STEAM, 1)], [(STEAM, 1), (MINUTES, 12)])
    assert ons(fake) == 1, "on was not sent again"
    assert (STEAM, 0) not in written(fake), "no off: it was off already"
    assert not fake.steam_on
    assert not client.started_by_us


async def test_writes_are_confirmed_without_packs(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """Firmware that never sends PACKS: the push confirms at once; else reading back."""
    fake.packs_enabled = False
    client = await make_client(timing=_with(packs_timeout=1.0))
    loop = asyncio.get_running_loop()
    began = loop.time()
    assert await client.start_session(12, 760) is True
    assert loop.time() - began < 0.9, "confirmed by the pushes, not after waiting for PACKS"
    assert written(fake) == [(STEAM, 1), (MINUTES, 12), (TARGET, 760)]
    fake.pushes_enabled = False
    reads = client.stats.reads
    await client.write(MINUTES, 10)
    assert client.stats.reads == reads + 1, "confirmed by reading back"
    assert spack_count(fake) == 4


async def test_a_unit_that_takes_only_whole_fahrenheit(
    socket_enabled: None, make_client: MakeClient
) -> None:
    """DESIGN section 12: a unit that takes only whole °F is found out by the read-back.

    Since the second review PACKS decides nothing: the write is sent again
    (up to three times) while the unit does not show the value, then fails.
    """
    module = FakeModule(whole_fahrenheit_only=True)
    await module.start()
    try:
        client = await make_client(module=module, temperature_ceiling=830)
        module.wall_start()
        await wait_for(lambda: client.snapshot().steam_on)
        reads = client.stats.reads
        with pytest.raises(WriteFailed, match="783"):
            await client.write(TARGET, 783)  # 43.5 °C, not a whole °F
        assert client.stats.reads > reads, "found out by reading back"
        assert [w.value for w in module.writes if w.address == TARGET] == [783] * 3
        assert module.word(TARGET) == 780
        await client.write(TARGET, 790)  # 111 °F
        assert module.word(TARGET) == 790
        module.wall_stop()
        await wait_for(lambda: not client.snapshot().steam_on)
        with pytest.raises(StartFailed) as failed:
            await client.start_session(12, 783)
        assert failed.value.step == "temperature"
        assert not module.steam_on, "a start that cannot be completed is turned off"
        check_fake(module)
    finally:
        await module.stop()


# -- 3. commands during a start ----------------------------------------------------------------


async def test_a_second_start_while_one_runs_is_ignored(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """Review finding 3."""
    client = await make_client()
    fake.ignore_next_writes = 1  # the first start's on goes unanswered (sent once: it fails)
    loop = asyncio.get_running_loop()
    first = loop.create_task(client.start_session(12, 760))
    await wait_for(lambda: spack_count(fake) >= 1, what="the first on")
    began = loop.time()
    assert await client.start_session(12, 760) is False
    assert loop.time() - began < 0.05, "ignored at once, not held back"
    with pytest.raises(StartFailed):
        await first
    await asyncio.sleep(0.5)
    assert ons(fake) == 1, "the second start was never sent"
    assert not fake.steam_on


async def test_off_during_a_start_waits_for_it_then_goes_out(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """The rule: our own few writes are not interrupted; the off follows at once."""
    fake.delay = 0.03
    client = await make_client()
    start = asyncio.get_running_loop().create_task(client.start_session(12, 760))
    await wait_for(lambda: fake.steam_on, what="on taken")
    await client.stop_session()
    assert await start is True
    assert written(fake) == [(STEAM, 1), (MINUTES, 12), (TARGET, 760), (STEAM, 0)]
    assert not fake.steam_on
    assert not client.started_by_us


async def test_a_write_while_another_goes_out_fails_at_once(
    fake: FakeModule, make_client: MakeClient
) -> None:
    client = await make_client()
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    fake.ignore_writes_to = {MINUTES}
    slow = asyncio.get_running_loop().create_task(client.write(MINUTES, 12))
    await wait_for(lambda: spack_count(fake) == 1, what="the slow write")
    with pytest.raises(client_module.Busy):
        await client.write(TARGET, 760)
    with pytest.raises(WriteFailed):
        await slow
    await asyncio.sleep(0.3)
    assert TARGET not in [w.address for w in fake.writes], "never sent later"


# -- 4. hard caps, and limits that make no sense ---------------------------------------------------


async def test_hard_caps_above_the_units_own_limits(
    socket_enabled: None, make_client: MakeClient
) -> None:
    """Review finding 4: a unit that says 90 minutes and 132 °F gets no more than 60 and 115 °F."""
    module = unit_with_limits(max_minutes=90, max_temperature=1000)
    await module.start()
    try:
        client = await make_client(module=module, minutes_ceiling=90, temperature_ceiling=1000)
        assert client.limits() == Limits(60, 480, 830)
        module.wall_start(minutes=30)
        await wait_for(lambda: client.snapshot().steam_on)
        for address, value in ((MINUTES, 61), (TARGET, 831)):
            with pytest.raises(WriteRefused):
                await client.write(address, value)
        await client.write(MINUTES, 60)
        await client.write(TARGET, 830)
        assert (module.word(MINUTES), module.word(TARGET)) == (60, 830)
    finally:
        await module.stop()


@pytest.mark.parametrize(
    ("max_minutes", "min_temperature", "max_temperature", "refused"),
    [
        (0, 480, 880, MINUTES),
        (0xFFFF, 480, 880, MINUTES),
        (60, 480, 0xFFFF, TARGET),
        (60, 0xFFFF, 880, TARGET),
        (60, 0, 880, TARGET),
        (60, 800, 700, TARGET),
    ],
)
async def test_limits_that_make_no_sense_fail_closed(
    socket_enabled: None,
    make_client: MakeClient,
    max_minutes: int,
    min_temperature: int,
    max_temperature: int,
    refused: int,
) -> None:
    module = unit_with_limits(max_minutes, min_temperature, max_temperature)
    await module.start()
    try:
        client = await make_client(module=module, minutes_ceiling=60, temperature_ceiling=830)
        with pytest.raises(WriteRefused):
            await client.start_session(10, 700)
        module.wall_start(minutes=20, temperature=700)
        await wait_for(lambda: client.snapshot().steam_on)
        with pytest.raises(WriteRefused):
            await client.write(refused, 10 if refused == MINUTES else 700)
        assert spack_count(module) == 0
    finally:
        await module.stop()


async def test_no_limits_before_a_whole_read(fake: FakeModule) -> None:
    client = Intouch2Client(HOST, fake.port, timing=FAST)
    assert client.limits() == Limits(None, None, None)
    await client.close()


# -- 7. any error after on ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error", [RuntimeError("boom"), KeyError("x"), ValueError("bad"), OSError("socket")]
)
async def test_any_error_after_on_turns_off(
    fake: FakeModule,
    make_client: MakeClient,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    """Review finding 7: only three error types led to an off."""
    client = await make_client()
    real = client_module.wire.build_write

    def build_write(*args: Any) -> bytes:
        if args[4] == MINUTES:
            raise error
        return real(*args)

    monkeypatch.setattr(client_module.wire, "build_write", build_write)
    with pytest.raises(StartFailed) as failed:
        await client.start_session(12, 760)
    assert failed.value.step == "minutes"
    assert failed.value.cause is error
    assert failed.value.off_confirmed
    assert written(fake) == [(STEAM, 1), (STEAM, 0)]
    assert not fake.steam_on
