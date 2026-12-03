"""The message format against a real exchange (tests/vectors/real-read-2026-12-02.txt).

The vector is one read-only session with a real module, its MAC replaced by
the documentation MAC 00:00:5e:00:53:01. Every byte the client builds must
match what the app sent, and every answer must parse as the module meant it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from custom_components.mrsteam_local.intouch2 import layout, wire

VECTOR = Path(__file__).parent / "vectors" / "real-read-2026-12-02.txt"
CLIENT = b"IOSe6e2adf4-cee4-4885-aa70-77fe7b0b5aac"
SPA = b"SPA00:00:5e:00:53:01"


def _exchange() -> list[tuple[str, bytes]]:
    lines = []
    for line in VECTOR.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        _, direction, hexdata = line.split()
        lines.append((direction, bytes.fromhex(hexdata)))
    return lines


EXCHANGE = _exchange()
SENT = [data for direction, data in EXCHANGE if direction == ">>"]
ANSWERS = [data for direction, data in EXCHANGE if direction == "<<"]


def _data(datagram: bytes) -> bytes:
    packet = wire.parse_packet(datagram)
    assert packet.source == SPA
    assert packet.destination == CLIENT
    return packet.data


def test_the_vector_has_the_expected_shape() -> None:
    assert len(EXCHANGE) == 16
    assert len(SENT) == 7
    assert len(ANSWERS) == 9


def test_hello() -> None:
    assert wire.build_hello() == SENT[0] == b"<HELLO>1</HELLO>"
    hello = wire.parse_hello(ANSWERS[0])
    assert hello.mac == "00:00:5e:00:53:01"
    assert hello.name == "My Steamer"
    assert hello.spa_id == SPA
    assert wire.build_hello_answer(hello.mac, hello.name) == ANSWERS[0]


def test_requests_are_built_byte_for_byte() -> None:
    assert wire.build_packet(CLIENT, SPA, wire.build_ping()) == SENT[1]
    assert wire.build_packet(CLIENT, SPA, wire.build_files_request(1)) == SENT[2]
    assert wire.build_packet(CLIENT, SPA, wire.build_read(2, 0x0100, 82)) == SENT[3]
    assert wire.build_packet(CLIENT, SPA, wire.build_read(3, 0x0000, 18)) == SENT[4]
    assert SENT[5] == SENT[6] == SENT[1]


def test_requests_parse_back() -> None:
    packet = wire.parse_packet(SENT[3])
    assert packet.source == CLIENT
    assert packet.destination == SPA
    assert packet.verb == b"STATU"
    assert packet.body == b"\x02\x01\x00\x00\x52"


def test_ping_answer() -> None:
    data = _data(ANSWERS[1])
    assert data == b"APING\x00" == wire.build_ping_answer()
    assert wire.parse_ping_answer(data)
    assert wire.parse_ping_answer(_data(ANSWERS[7]))


def test_files() -> None:
    files = wire.parse_files(_data(ANSWERS[2]))
    assert files == ("MrSt_C03.xml", "MrSt_S03.xml") == layout.KNOWN_FILES
    assert layout.is_mrsteam(files)
    assert layout.is_known_layout(files)
    assert wire.build_files(*files) == _data(ANSWERS[2])


def test_status_block_in_three_chunks() -> None:
    chunks = [wire.parse_chunk(_data(datagram)) for datagram in ANSWERS[3:6]]
    assert [(c.index, c.next_index, len(c.data)) for c in chunks] == [
        (0, 1, 39),
        (1, 2, 39),
        (2, 0, 4),
    ]
    for chunk, datagram in zip(chunks, ANSWERS[3:6], strict=True):
        assert wire.build_chunk(chunk.index, chunk.next_index, chunk.data) == _data(datagram)
    assert len(b"".join(c.data for c in chunks)) == layout.STATUS_LENGTH


def test_config_block_in_one_chunk() -> None:
    chunk = wire.parse_chunk(_data(ANSWERS[6]))
    assert (chunk.index, chunk.next_index, len(chunk.data)) == (0, 0, 18)


def _real_memory() -> dict[int, int]:
    status = b"".join(wire.parse_chunk(_data(d)).data for d in ANSWERS[3:6])
    config = wire.parse_chunk(_data(ANSWERS[6])).data
    memory = {layout.STATUS_START + i: b for i, b in enumerate(status)}
    memory.update({layout.CONFIG_START + i: b for i, b in enumerate(config)})
    return memory


def test_real_blocks_decode_as_the_design_says() -> None:
    status = layout.decode(_real_memory())
    assert status.steam == 0
    assert not status.steam_on
    assert status.minutes == 20
    assert status.target_temperature == 780
    assert round(layout.raw_to_celsius(status.target_temperature), 1) == 43.3
    assert layout.raw_to_fahrenheit(status.target_temperature) == 110
    assert status.flags == 0x50
    assert status.water
    assert status.unit_max_minutes == 60
    assert status.errors == 0
    assert not status.problem
    assert status.minutes_left == 0
    assert status.outputs == 0x01
    assert status.phase == "drain_pending"
    assert status.autoflush_pending
    assert status.firmware == "MrSteam 90 v11.0"
    assert status.model == "MrSteam 90"
    assert status.software == "11.0"
    assert status.unit_min_temperature == 480  # 80 °F
    assert status.unit_max_temperature == 880  # 120 °F
    memory = _real_memory()
    assert memory[0x0116] << 8 | memory[0x0117] == 500  # "room temperature" 27.8 °C
    assert memory[0x0128] << 8 | memory[0x0129] == 450  # "K1000" 25.0 °C


def test_write_message() -> None:
    """SPACK seq 0D length 46 03 03 address value, as the app wrote it."""
    on = wire.build_write(5, 0x0D, 3, 3, 0x0100, b"\x01")
    assert on == b"SPACK\x05\x0d\x06\x46\x03\x03\x01\x00\x01"
    minutes = wire.build_write(6, 0x0D, 3, 3, 0x0105, (23).to_bytes(2, "big"))
    assert minutes == b"SPACK\x06\x0d\x07\x46\x03\x03\x01\x05\x00\x17"
    parsed = wire.parse_write(minutes)
    assert (parsed.seq, parsed.pack_type, parsed.address, parsed.value) == (
        6,
        0x0D,
        0x0105,
        b"\x00\x17",
    )
    assert (parsed.config_version, parsed.status_version) == (3, 3)


def test_push_and_ack() -> None:
    data = b"STATP\x02\x01\x00\x01\x00\x01\x25\x00\x14"
    assert wire.parse_push(data) == [(0x0100, b"\x01\x00"), (0x0125, b"\x00\x14")]
    assert wire.build_push([(0x0100, b"\x01\x00"), (0x0125, b"\x00\x14")]) == data
    assert wire.build_push_ack(7) == b"STATQ\x07"


@pytest.mark.parametrize(
    "datagram",
    [
        b"",
        b"<HELLO>1</HELLO>",
        b"<PACKT><SRCCN>x</SRCCN></PACKT>",
        b"<PACKT><SRCCN>x</SRCCN><DESCN>y</DESCN><DATAS>z</DATAS>",
    ],
)
def test_malformed_packets(datagram: bytes) -> None:
    with pytest.raises(wire.WireError):
        wire.parse_packet(datagram)


def test_data_may_contain_tags() -> None:
    data = b"STATV\x00\x00\x07</DATAS>"
    packet = wire.parse_packet(wire.build_packet(SPA, CLIENT, data))
    assert packet.data == data


@pytest.mark.parametrize(
    ("parse", "data"),
    [
        (wire.parse_chunk, b"STATV\x00\x00\x05abc"),
        (wire.parse_chunk, b"STATP\x00\x00\x00"),
        (wire.parse_push, b"STATP\x02\x01\x00\x01\x00"),
        (wire.parse_files, b"FILEZ,a,b"),
        (wire.parse_write, b"SPACK\x01\x0d\x06\x47\x03\x03\x01\x00\x01"),
        (wire.parse_hello, b"<HELLO>XYZ|n</HELLO>"),
        (wire.parse_hello, b"<HELLO>SPAzz|n</HELLO>"),
    ],
)
def test_malformed_answers(parse: object, data: bytes) -> None:
    with pytest.raises(wire.WireError):
        parse(data)  # type: ignore[operator]


def test_numbers_must_fit() -> None:
    with pytest.raises(wire.WireError):
        wire.build_read(256, 0, 1)
    with pytest.raises(wire.WireError):
        wire.build_read(1, 0x10000, 1)


@pytest.mark.parametrize(
    "text",
    ["00:00:5E:00:53:01", "00005e005301", "00-00-5e-00-53-01", " 00:00:5e:00:53:01 "],
)
def test_mac_forms(text: str) -> None:
    assert wire.normalize_mac(text) == "00:00:5e:00:53:01"


def test_the_real_read_has_no_room_temperature() -> None:
    """Taken with the steam off: both room temperature words hold their placeholders."""
    assert layout.decode(_real_memory()).room_temperature is None
