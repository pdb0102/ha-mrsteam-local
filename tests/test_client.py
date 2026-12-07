"""The client against the stand-in module: sessions, reads, pushes, writes, starts."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from custom_components.mrsteam_local.intouch2 import client as client_module, layout, wire
from custom_components.mrsteam_local.intouch2.client import (
    ConnectError,
    Intouch2Client,
    NotConnected,
    NotMrSteam,
    ReadOnly,
    StartFailed,
    StartRefused,
    WriteFailed,
    WrongModule,
    probe,
)
from custom_components.mrsteam_local.intouch2.layout import WriteRefused
from fake_module import FakeModule, _packet

from .conftest import FAST, HOST, MAC, MakeClient, check_fake, spack_count, wait_for

STEAM, AROMA, CHROMA = layout.STEAM, layout.AROMA, layout.CHROMA
MINUTES, TARGET = layout.MINUTES, layout.TARGET_TEMPERATURE


def _with(**changes: Any) -> client_module.Timing:
    return replace(FAST, **changes)


def written(fake: FakeModule) -> list[tuple[int, int]]:
    return [(w.address, w.value) for w in fake.writes]


# -- connecting -----------------------------------------------------------------------


async def test_connect_reads_both_blocks(fake: FakeModule, make_client: MakeClient) -> None:
    client = await make_client(run=False)
    assert client.connected
    assert client.module is not None
    assert client.module.mac == MAC
    assert client.module.name == "Test Steamer"
    assert client.writable
    assert client.block(0x0100, 82) == bytes(fake.memory[0x0100:0x0152])
    assert client.block(0x0000, 18) == bytes(fake.memory[0:18])
    status = client.snapshot()
    assert status.firmware == "MrSteam 90 v11.0"
    assert status.phase == "off"
    assert client.limits() == layout.Limits(15, 480, 780)
    verbs = [data[:5] for _, data in fake.received]
    assert verbs[:2] == [b"APING", b"SFILE"], "the ping gate comes first"
    assert verbs.count(b"STATU") == 2


async def test_probe(fake: FakeModule) -> None:
    info = await probe(HOST, fake.port, timing=FAST)
    assert info.mac == MAC
    assert info.files == ("MrSt_C03.xml", "MrSt_S03.xml")
    assert info.is_mrsteam
    assert info.known_layout
    assert not any(data.startswith((b"STATU", b"SPACK")) for _, data in fake.received)


async def test_probe_of_a_hot_tub(socket_enabled: None) -> None:
    tub = FakeModule(files=("inYJ_C21.xml", "inYJ_S21.xml"))
    await tub.start()
    try:
        info = await probe(HOST, tub.port, timing=FAST)
        assert not info.is_mrsteam
        client = Intouch2Client(HOST, tub.port, timing=FAST)
        with pytest.raises(NotMrSteam):
            await client.connect()
        await client.close()
    finally:
        await tub.stop()


async def test_nobody_answers(unused_udp_port: int) -> None:
    with pytest.raises(ConnectError):
        await probe(HOST, unused_udp_port, timing=FAST)


async def test_wrong_module(fake: FakeModule, make_client: MakeClient) -> None:
    with pytest.raises(WrongModule):
        await make_client(run=False, expected_mac="00:00:5e:00:53:99")
    assert spack_count(fake) == 0


async def test_unknown_layout_only_reads(socket_enabled: None, make_client: MakeClient) -> None:
    newer = FakeModule(files=("MrSt_C04.xml", "MrSt_S04.xml"))
    await newer.start()
    try:
        client = await make_client(run=False, module=newer)
        assert client.connected
        assert not client.writable
        with pytest.raises(ReadOnly):
            await client.write(STEAM, 0)
        with pytest.raises(StartRefused) as refused:
            await client.start_session(10, 700)
        assert refused.value.reason == "read_only"
        assert spack_count(newer) == 0
    finally:
        await newer.stop()


# -- reading -------------------------------------------------------------------------------


@pytest.mark.parametrize("lost", [0, 1, 2])
async def test_a_lost_chunk_is_read_again(
    fake: FakeModule, make_client: MakeClient, lost: int
) -> None:
    client = await make_client(run=False)
    fake.memory[0x0130] = 0x77  # something to see in chunk 1
    fake.drop_chunk_once(lost)
    await client.read_status()
    assert client.block(0x0100, 82) == bytes(fake.memory[0x0100:0x0152])
    assert client.stats.read_retries == 1


async def test_a_lost_first_chunk_never_misplaces_the_rest(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """The naive reader once put chunks 1 and 2 at 0x0100."""
    client = await make_client(run=False)
    before = client.block(0x0100, 82)
    fake.drop_chunk_once(0)
    fake.drop_chunk_once(1)  # both lost on the first try; the second try is whole
    await client.read_status()
    assert client.block(0x0100, 82) == before


async def test_read_fails_after_its_tries(fake: FakeModule, make_client: MakeClient) -> None:
    client = await make_client(run=False)
    fake.drop_next(b"STATV", 100)
    with pytest.raises(client_module.ReadFailed):
        await client.read_status()
    assert sum(1 for _, d in fake.received if d.startswith(b"STATU")) == 2 + FAST.read_tries


# -- pushes -----------------------------------------------------------------------------------


async def test_pushes_are_applied_and_acknowledged(
    fake: FakeModule, make_client: MakeClient
) -> None:
    client = await make_client()
    calls = []
    client.add_listener(lambda: calls.append(1))
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on, what="the push of the start")
    assert client.snapshot().phase == "filling"
    assert client.snapshot().minutes_left == 20
    await wait_for(lambda: fake.acks == client.stats.pushes, what="a STATQ for every STATP")
    assert calls


async def test_datagrams_for_another_client_are_ignored(
    fake: FakeModule, make_client: MakeClient
) -> None:
    client = await make_client()
    me = next(c for c in fake.clients.values())
    push = b"STATP\x01\x01\x00\x01\x00"
    fake._send(_packet(fake.spa_id, b"IOSsomebody-else", push), me.addr)
    fake._send(_packet(b"SPA00:00:5e:00:53:99", me.client_id, push), me.addr)
    await wait_for(lambda: client.stats.foreign_datagrams >= 2, what="both ignored")
    assert not client.snapshot().steam_on


async def test_several_clients_see_each_others_writes(
    fake: FakeModule, make_client: MakeClient
) -> None:
    first = await make_client()
    second = await make_client()
    fake.wall_start()
    await wait_for(lambda: first.snapshot().steam_on and second.snapshot().steam_on)
    await first.write(MINUTES, 12)
    await wait_for(lambda: second.snapshot().minutes == 12, what="the push to the other client")
    assert len(fake.clients) == 2


# -- writes -----------------------------------------------------------------------------------


async def test_write_confirmed_by_push(fake: FakeModule, make_client: MakeClient) -> None:
    client = await make_client()
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    reads = client.stats.reads
    await client.write(MINUTES, 10)
    assert fake.word(MINUTES) == 10
    assert client.snapshot().minutes == 10
    assert client.stats.reads == reads, "no read-back was needed"
    assert spack_count(fake) == 1


async def test_write_confirmed_by_read_back(fake: FakeModule, make_client: MakeClient) -> None:
    client = await make_client()
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    fake.pushes_enabled = False
    reads = client.stats.reads
    await client.write(TARGET, 700)
    assert fake.word(TARGET) == 700
    assert client.stats.reads == reads + 1
    assert spack_count(fake) == 1


async def test_lost_packs_is_not_a_failure(fake: FakeModule, make_client: MakeClient) -> None:
    client = await make_client()
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    fake.drop_next(b"PACKS")
    await client.write(MINUTES, 9)
    assert spack_count(fake) == 1


@pytest.mark.parametrize("payload", [b"", b"\x00\x13garbage", b"\xff"])
async def test_packs_payload_does_not_matter(
    fake: FakeModule, make_client: MakeClient, payload: bytes
) -> None:
    fake.packs_payload = payload
    client = await make_client()
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    await client.write(MINUTES, 11)
    assert spack_count(fake) == 1


async def test_unanswered_write_fails_after_three_tries(
    fake: FakeModule, make_client: MakeClient
) -> None:
    client = await make_client()
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    fake.answer_writes = False
    with pytest.raises(WriteFailed):
        await client.write(MINUTES, 8)
    assert spack_count(fake) == 3
    assert client.stats.writes_failed == 1


async def test_refused_writes_never_reach_the_module(
    fake: FakeModule, make_client: MakeClient
) -> None:
    client = await make_client()
    for address in range(0x0200):
        if address in layout.WRITABLE:
            continue
        with pytest.raises(WriteRefused):
            await client.write(address, 0)
    with pytest.raises(WriteRefused):
        await client.write(STEAM, 2)
    # off: minutes, temperature, aroma and chroma are refused
    for address, value in ((MINUTES, 10), (TARGET, 700), (AROMA, 1), (CHROMA, 1)):
        with pytest.raises(WriteRefused, match="only while the steam is on"):
            await client.write(address, value)
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    for address, value in ((MINUTES, 16), (MINUTES, 1), (TARGET, 790), (TARGET, 470)):
        with pytest.raises(WriteRefused):
            await client.write(address, value)
    assert spack_count(fake) == 0


async def test_ceilings_are_capped_by_the_unit(fake: FakeModule, make_client: MakeClient) -> None:
    client = await make_client(minutes_ceiling=90, temperature_ceiling=1000)
    # the unit's own 60 minutes; the hard cap of 830 below the unit's 880
    assert client.limits() == layout.Limits(60, 480, 830)
    client.set_ceilings(30, 800)
    assert client.limits() == layout.Limits(30, 480, 800)
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    with pytest.raises(WriteRefused):
        await client.write(MINUTES, 31)
    await client.write(MINUTES, 30)


async def test_no_write_while_not_connected(fake: FakeModule, make_client: MakeClient) -> None:
    client = await make_client(connect=False, run=False)
    with pytest.raises(NotConnected):
        await client.write(STEAM, 0)
    with pytest.raises(StartRefused) as refused:
        await client.start_session(10, 700)
    assert refused.value.reason == "not_connected"
    assert fake.received == []


async def test_aroma_and_chroma_while_on(fake: FakeModule, make_client: MakeClient) -> None:
    client = await make_client()
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    await client.write(AROMA, 1)
    await client.write(CHROMA, 1)
    assert (fake.byte(AROMA), fake.byte(CHROMA)) == (1, 1)
    await client.write(AROMA, 0)
    assert fake.byte(AROMA) == 0


# -- losing and finding the module ---------------------------------------------------------------


async def test_lost_and_found_again(fake: FakeModule, make_client: MakeClient) -> None:
    client = await make_client()
    states: list[bool] = []
    client.add_listener(lambda: states.append(client.connected))
    fake.silent = True
    await wait_for(lambda: not client.connected, what="lost after lost_after")
    with pytest.raises(NotConnected):
        await client.write(STEAM, 0)
    fake.silent = False
    await wait_for(lambda: client.connected, what="connected again")
    assert client.stats.connects == 2
    assert client.stats.losses == 1
    assert False in states
    assert states[-1] is True
    assert spack_count(fake) == 0, "nothing asked while lost is sent later"


async def test_reconnect_backs_off(monkeypatch: pytest.MonkeyPatch, fake: FakeModule) -> None:
    client = Intouch2Client(HOST, fake.port, timing=FAST)
    slept: list[float] = []

    async def failing_connect() -> None:
        raise ConnectError("not there")

    real_sleep = asyncio.sleep

    async def sleep(delay: float) -> None:
        slept.append(delay)
        if len(slept) >= 6:
            client._closed = True
        await real_sleep(0)

    monkeypatch.setattr(client, "connect", failing_connect)
    monkeypatch.setattr(client_module.asyncio, "sleep", sleep)
    await client.run()
    assert slept == [0.1, 0.2, 0.4, 0.4, 0.4, 0.4]
    await client.close()


async def test_after_a_loss_the_first_wait_is_the_shortest(
    monkeypatch: pytest.MonkeyPatch, fake: FakeModule
) -> None:
    client = Intouch2Client(HOST, fake.port, timing=FAST)
    client.connected = True
    slept: list[float] = []

    async def lose() -> None:
        client.connected = False

    async def failing_connect() -> None:
        raise ConnectError("not there")

    real_sleep = asyncio.sleep

    async def sleep(delay: float) -> None:
        slept.append(delay)
        if len(slept) >= 3:
            client._closed = True
        await real_sleep(0)

    monkeypatch.setattr(client, "_keep_alive", lose)
    monkeypatch.setattr(client, "connect", failing_connect)
    monkeypatch.setattr(client_module.asyncio, "sleep", sleep)
    await client.run()
    assert slept == [0.1, 0.2, 0.4]
    await client.close()


async def test_module_restart_forgets_clients(fake: FakeModule, make_client: MakeClient) -> None:
    """An instant restart is not noticed; the next ping makes the client known
    again, and the change pushed to nobody is found by the periodic resync.
    """
    client = await make_client(timing=_with(resync_interval=0.5))
    fake.restart()
    fake.wall_start()  # pushed to nobody: the module knows no client now
    await wait_for(lambda: len(fake.clients) == 1, what="the next ping")
    await wait_for(lambda: client.snapshot().steam_on, what="found by the resync")
    assert client.stats.silent_changes == 1
    await client.write(MINUTES, 7)
    assert fake.word(MINUTES) == 7


async def test_short_silence_triggers_a_resync(fake: FakeModule, make_client: MakeClient) -> None:
    client = await make_client()
    fake.restart(silent_for=0.35)  # shorter than lost_after
    fake.wall_start()  # the push is lost in the silence
    await wait_for(lambda: client.snapshot().steam_on, what="caught up by the resync")
    assert client.connected
    assert client.stats.losses == 0
    assert client.stats.silent_changes == 1


async def test_resync_finds_silent_changes(fake: FakeModule, make_client: MakeClient) -> None:
    client = await make_client(timing=_with(resync_interval=0.3))
    fake.pushes_enabled = False
    fake.wall_start()
    await asyncio.sleep(0.1)
    assert not client.snapshot().steam_on
    await wait_for(lambda: client.snapshot().steam_on, what="the resync read")
    assert client.stats.resyncs >= 1
    assert client.stats.silent_changes == 1
    assert any(entry.startswith("0x0100") for entry in client.stats.last_silent_change)


async def test_lossy_network(fake: FakeModule, make_client: MakeClient) -> None:
    fake.loss = 0.2
    client = await make_client(timing=_with(write_tries=6, read_tries=6))
    fake.loss = 0.0
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    fake.loss = 0.2
    for minutes in (5, 6, 7, 8):
        await client.write(MINUTES, minutes)
        assert fake.word(MINUTES) == minutes


async def test_delay_within_the_waits(fake: FakeModule, make_client: MakeClient) -> None:
    fake.delay = 0.05
    client = await make_client()
    fake.wall_start()
    await wait_for(lambda: client.snapshot().steam_on)
    await client.write(MINUTES, 6)
    assert fake.word(MINUTES) == 6


# -- the start sequence --------------------------------------------------------------------------


async def test_start_session(fake: FakeModule, make_client: MakeClient) -> None:
    client = await make_client()
    assert await client.start_session(12, 760) is True
    assert written(fake) == [(STEAM, 1), (MINUTES, 12), (TARGET, 760)]
    assert fake.steam_on
    assert (fake.word(MINUTES), fake.word(TARGET)) == (12, 760)


async def test_start_when_already_on_writes_nothing(
    fake: FakeModule, make_client: MakeClient
) -> None:
    client = await make_client()
    fake.wall_start(minutes=30)
    await wait_for(lambda: client.snapshot().steam_on)
    assert await client.start_session(12, 760) is False
    assert spack_count(fake) == 0
    assert fake.word(MINUTES) == 30


async def test_start_refused_on_an_error_flag(fake: FakeModule, make_client: MakeClient) -> None:
    client = await make_client()
    fake.set_errors(0x0004)
    await wait_for(lambda: client.snapshot().problem)
    with pytest.raises(StartRefused) as refused:
        await client.start_session(12, 760)
    assert refused.value.reason == "unit_problem"
    assert spack_count(fake) == 0


@pytest.mark.parametrize(("minutes", "temperature"), [(16, 700), (1, 700), (10, 790), (10, 470)])
async def test_start_outside_the_ceilings_sends_nothing(
    fake: FakeModule, make_client: MakeClient, minutes: int, temperature: int
) -> None:
    client = await make_client()
    with pytest.raises(WriteRefused):
        await client.start_session(minutes, temperature)
    assert spack_count(fake) == 0


async def test_start_not_confirmed_turns_off(fake: FakeModule, make_client: MakeClient) -> None:
    client = await make_client()
    fake.answer_writes = False
    with pytest.raises(StartFailed) as failed:
        await client.start_session(12, 760)
    assert failed.value.step == "on"
    assert failed.value.off_confirmed  # read back: the unit is off
    assert [(w.address, w.value) for w in fake.writes] == [(STEAM, 1), (STEAM, 0)]  # on once
    assert not fake.steam_on


@pytest.mark.parametrize(("failing", "step"), [(MINUTES, "minutes"), (TARGET, "temperature")])
async def test_start_failing_later_turns_off(
    fake: FakeModule, make_client: MakeClient, failing: int, step: str
) -> None:
    client = await make_client()
    fake.ignore_writes_to = {failing}
    with pytest.raises(StartFailed) as failed:
        await client.start_session(12, 760)
    assert failed.value.step == step
    assert failed.value.off_confirmed
    assert not fake.steam_on
    assert written(fake)[-1] == (STEAM, 0)
    assert [w.address for w in fake.writes].count(failing) == 3


async def test_start_cancelled_half_way_turns_off(
    fake: FakeModule, make_client: MakeClient
) -> None:
    """The caller gives up: the sequence is not interrupted; it fails here, and that turns off."""
    client = await make_client()
    fake.ignore_writes_to = {MINUTES}
    task = asyncio.get_running_loop().create_task(client.start_session(12, 760))
    await wait_for(lambda: any(w.address == MINUTES for w in fake.writes), what="minutes sent")
    assert fake.steam_on
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await wait_for(lambda: not fake.steam_on, what="off after the cancel")


async def test_unit_turned_off_half_way(fake: FakeModule, make_client: MakeClient) -> None:
    """Off at the wall while the minutes are being written: nothing more is written."""
    client = await make_client()
    fake.ignore_writes_to = {MINUTES}
    task = asyncio.get_running_loop().create_task(client.start_session(12, 760))
    await wait_for(lambda: any(w.address == MINUTES for w in fake.writes), what="minutes sent")
    fake.wall_stop()
    with pytest.raises(client_module.StartStopped) as stopped:
        await task
    assert stopped.value.step == "minutes"
    assert [w.address for w in fake.writes].count(MINUTES) < 3
    assert TARGET not in [w.address for w in fake.writes]
    assert (STEAM, 0) not in written(fake), "no off: it was off already"


# -- the TempoFlex rule ------------------------------------------------------------------------------


@pytest.mark.parametrize("refused_start", ["packs", "silent"])
async def test_tempoflex_lockout(
    socket_enabled: None, make_client: MakeClient, refused_start: str
) -> None:
    module = FakeModule(refused_start=refused_start)
    await module.start()
    try:
        client = await make_client(module=module)
        await client.start_session(15, 780)
        module.advance(601)
        await wait_for(lambda: not client.snapshot().steam_on, what="the warm-up end")
        assert module.stops[-1][1] == "warm-up"
        assert module.locked_out
        with pytest.raises(StartFailed) as failed:
            await client.start_session(15, 780)
        assert failed.value.step == "on"
        assert not module.steam_on
        # On is sent exactly once per start, answered with PACKS or not.
        refused = 1
        assert [w.outcome for w in module.writes if (w.address, w.value) == (STEAM, 1)][1:] == [
            "refused"
        ] * refused
        module.advance(1800)
        assert not module.locked_out
        assert await client.start_session(15, 780)
        check_fake(module)
    finally:
        await module.stop()


async def test_tempoflex_continued_at_the_control(
    fake: FakeModule, make_client: MakeClient
) -> None:
    client = await make_client()
    await client.start_session(15, 780)
    fake.advance(300)
    fake.wall_button()
    fake.advance(400)
    assert fake.steam_on
    fake.advance(300)
    await wait_for(lambda: not client.snapshot().steam_on)
    assert fake.stops[-1][1] == "timer"
    assert not fake.locked_out


# -- the library stands alone -----------------------------------------------------------------------


def test_library_imports_without_home_assistant() -> None:
    folder = Path(client_module.__file__).parent.parent
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "import intouch2.client, intouch2.layout, intouch2.wire;"
        "assert not [m for m in sys.modules if m.startswith('homeassistant')], 'HA imported';"
        "print('ok')"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code, str(folder)],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": os.environ.get("PATH", "")},
    )
    assert result.stdout.strip() == "ok", result.stderr


def test_default_timing_is_the_designs() -> None:
    timing = client_module.Timing()
    assert timing.ping_gate == 6
    assert timing.ping_interval == 3
    assert timing.lost_after == 15
    assert timing.resync_interval == 300
    assert timing.reconnect_delays[0] == 5
    assert timing.reconnect_delays[-1] == 60
    assert timing.packs_timeout == 2
    assert timing.write_tries == 3
    assert wire.PORT == 10022


# -- the room temperature: a reading counts only once it changes while the steam is on --
# (DESIGN section 6: the unit can keep the last reading of a session that ended)

ROOM = layout.ROOM_TEMPERATURE


def room(client: Intouch2Client) -> int | None:
    return client.snapshot().room_temperature


def room_word(client: Intouch2Client) -> int:
    return int.from_bytes(client.block(ROOM, 2), "big")


async def test_a_reading_that_comes_with_the_start_counts(
    fake: FakeModule, make_client: MakeClient
) -> None:
    client = await make_client()
    fake.set_room_temperature(523)
    fake.wall_start()  # on and the reading arrive in one push
    await wait_for(lambda: client.snapshot().steam_on)
    assert room(client) == 523


async def test_no_reading_while_off_even_when_the_unit_keeps_it(
    fake: FakeModule, make_client: MakeClient
) -> None:
    fake.room_reset_delay = None  # the unit keeps the last reading after off
    client = await make_client()
    fake.wall_start()
    fake.set_room_temperature(487)
    await wait_for(lambda: room(client) == 487)
    fake.wall_stop()
    await wait_for(lambda: not client.snapshot().steam_on)
    fake.advance(3600)
    await asyncio.sleep(0.05)
    assert room_word(client) == 487, "the unit still holds the old reading"
    assert room(client) is None


async def test_a_kept_reading_is_no_reading_in_the_next_session(
    fake: FakeModule, make_client: MakeClient
) -> None:
    fake.room_reset_delay = None
    client = await make_client()
    fake.wall_start()
    fake.set_room_temperature(487)
    await wait_for(lambda: room(client) == 487)
    fake.wall_stop()
    await wait_for(lambda: not client.snapshot().steam_on)
    # Started from here: nobody is at the control, the old reading stays.
    fake.set_room_temperature(470)
    assert await client.start_session(12, 760) is True
    fake.advance(120)
    await wait_for(lambda: client.snapshot().minutes_left == 10)
    assert room_word(client) == 487
    assert room(client) is None
    fake.wall_button()  # someone uses the control: the reading changes
    await wait_for(lambda: room(client) == 470)


async def test_a_reading_found_at_connect_counts_once_it_changes(
    fake: FakeModule, make_client: MakeClient
) -> None:
    fake.wall_start()
    fake.set_room_temperature(487)
    client = await make_client()  # the session is already running
    assert client.snapshot().steam_on
    assert room_word(client) == 487
    assert room(client) is None, "it may be the reading of an earlier session"
    fake.set_room_temperature(488)
    await wait_for(lambda: room(client) == 488)


async def test_a_lost_connection_forgets_that_the_reading_was_live(
    fake: FakeModule, make_client: MakeClient
) -> None:
    client = await make_client()
    fake.wall_start()
    fake.set_room_temperature(487)
    await wait_for(lambda: room(client) == 487)
    fake.silent = True
    await wait_for(lambda: not client.connected, what="lost")
    fake.silent = False
    await wait_for(lambda: client.connected, what="connected again")
    assert client.snapshot().steam_on
    assert room(client) is None, "the session may be another one by now"
    fake.set_room_temperature(490)
    await wait_for(lambda: room(client) == 490)


async def test_a_reading_change_tells_the_listeners(
    fake: FakeModule, make_client: MakeClient
) -> None:
    fake.wall_start()
    fake.set_room_temperature(487)
    client = await make_client()
    seen: list[int | None] = []
    client.add_listener(lambda: seen.append(room(client)))
    fake.set_room_temperature(488)
    await wait_for(lambda: 488 in seen)
    fake.wall_stop()
    await wait_for(lambda: not client.snapshot().steam_on)
    assert seen[-1] is None
