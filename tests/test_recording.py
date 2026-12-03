"""The client connects to a replay of the real exchange, byte for byte.

A server on 127.0.0.1 answers only the exact requests the app sent to the
real module (tests/vectors/real-read-2026-12-02.txt), with the recorded
answers. Only the client id differs, since it is random per start; the
server puts the client's own id where the recording has the app's.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from custom_components.mrsteam_local.intouch2.client import Intouch2Client

from .conftest import FAST, HOST, MAC
from .test_wire import CLIENT, EXCHANGE

HELLO = b"<HELLO>1</HELLO>"


class Replay(asyncio.DatagramProtocol):
    """Answers recorded requests with the recorded answers."""

    def __init__(self) -> None:
        self.answers: dict[bytes, list[bytes]] = {}
        request = b""
        for direction, data in EXCHANGE:
            if direction == ">>":
                request = data
                self.answers.setdefault(request, [])
            elif not self.answers[request] or request != HELLO:
                if data not in self.answers[request]:
                    self.answers[request].append(data)
        self.unexpected: list[bytes] = []
        self.matched: list[bytes] = []
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Keep the transport."""
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        """Answer a recorded request."""
        client = b""
        if data.startswith(b"<PACKT><SRCCN>"):
            client = data[len(b"<PACKT><SRCCN>") : data.index(b"</SRCCN>")]
        recorded = data.replace(client, CLIENT) if client else data
        answers = self.answers.get(recorded)
        if answers is None:
            self.unexpected.append(data)
            return
        self.matched.append(recorded)
        assert self.transport is not None
        for answer in answers:
            self.transport.sendto(answer.replace(CLIENT, client) if client else answer, addr)


@pytest.fixture
async def replay(socket_enabled: None) -> AsyncIterator[tuple[Replay, int]]:
    loop = asyncio.get_running_loop()
    transport, protocol = await loop.create_datagram_endpoint(Replay, local_addr=(HOST, 0))
    yield protocol, transport.get_extra_info("sockname")[1]
    transport.close()


async def test_connect_to_the_recording(replay: tuple[Replay, int]) -> None:
    server, port = replay
    client = Intouch2Client(HOST, port, expected_mac=MAC, timing=FAST)
    try:
        await client.connect()
        assert server.unexpected == [], "every request matched the recording"
        assert client.module is not None
        assert client.module.name == "My Steamer"
        assert client.module.known_layout
        status = client.snapshot()
        assert status.firmware == "MrSteam 90 v11.0"
        assert status.phase == "drain_pending"
        assert status.minutes == 20
        assert status.target_temperature == 780
        assert client.limits().minutes_max == 15
        assert (status.unit_min_temperature, status.unit_max_temperature) == (480, 880)
        assert client.stats.read_retries == 0
        assert set(server.matched) == set(server.answers)  # HELLO, APING, SFILE, two STATU
        assert len(server.answers) == 5
    finally:
        await client.close()
