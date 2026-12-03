"""Shared pieces of the tests.

Every test talks to the stand-in module (tools/fake_module.py) on 127.0.0.1.
The test plugin lets sockets reach 127.0.0.1 and nothing else, so no test can
touch a real module even by mistake.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
import sys
from typing import Any

import pytest

from custom_components.mrsteam_local.intouch2.client import Intouch2Client, Timing

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from fake_module import ALLOWED, DEFAULT_MAC, FakeModule  # noqa: E402

HOST = "127.0.0.1"
MAC = DEFAULT_MAC  # 00:00:5e:00:53:01, from the documentation range

# Short waits, so that the tests are quick. Ratios as in the real timing.
FAST = Timing(
    hello_timeout=0.2,
    hello_tries=3,
    ping_gate=1.0,
    ping_gate_interval=0.05,
    files_timeout=0.2,
    files_tries=3,
    read_timeout=0.2,
    read_tries=5,
    ping_interval=0.1,
    lost_after=0.5,
    resync_interval=60.0,
    reconnect_delays=(0.1, 0.2, 0.4),
    packs_timeout=0.2,
    write_tries=3,
    off_interval=0.1,
    off_window=0.8,
    # Longer than the ratio: lets a failing start in the tests end by itself.
    # tests/test_second_review.py checks close at the real ratios.
    close_wait=2.0,
)


async def wait_for(condition: Callable[[], Any], timeout: float = 4.0, what: str = "") -> None:
    """Wait until `condition()` is true; fail the test when it takes too long."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not condition():
        if loop.time() > deadline:
            raise AssertionError(f"timed out after {timeout} s waiting for: {what or condition}")
        await asyncio.sleep(0.01)


def check_fake(module: FakeModule) -> None:
    """What must hold after every test, whatever it did."""
    assert module.violations == [], "a client sent something it must never send"
    for write in module.writes:
        assert ALLOWED.get(write.address) == write.size, write
        if write.address in (0x0100, 0x0102, 0x0103):
            assert write.value in (0, 1), write


def spack_count(module: FakeModule) -> int:
    """How many writes the module received."""
    return sum(1 for _, data in module.received if data.startswith(b"SPACK"))


@pytest.fixture
async def fake(socket_enabled: None) -> AsyncIterator[FakeModule]:
    """A stand-in module on 127.0.0.1, its clock at real speed."""
    module = FakeModule()
    await module.start()
    yield module
    await module.stop()
    check_fake(module)


@pytest.fixture
def unused_udp_port(socket_enabled: None) -> int:
    """A UDP port on 127.0.0.1 where nothing listens."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


MakeClient = Callable[..., Awaitable[Intouch2Client]]


@pytest.fixture
async def make_client(fake: FakeModule) -> AsyncIterator[MakeClient]:
    """Connected clients of the stand-in module; closed after the test."""
    clients: list[Intouch2Client] = []
    tasks: list[asyncio.Task[None]] = []

    async def _make(
        *, run: bool = True, connect: bool = True, module: FakeModule | None = None, **kwargs: Any
    ) -> Intouch2Client:
        target = module or fake
        kwargs.setdefault("timing", FAST)
        kwargs.setdefault("expected_mac", target.mac)
        client = Intouch2Client(HOST, target.port, **kwargs)
        clients.append(client)
        if connect:
            await client.connect()
        if run:
            tasks.append(asyncio.get_running_loop().create_task(client.run()))
        return client

    yield _make
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    for client in clients:
        await client.close()
