"""The in.touch2 message format: building and parsing, no network code.

A SteamLinx module (Gecko in.touch2) speaks UDP on port 10022. Every datagram
is plain text tags around binary data:

* Discovery: ``<HELLO>1</HELLO>``, answered ``<HELLO>SPA<mac>|<name></HELLO>``.
* Everything else: ``<PACKT><SRCCN>from</SRCCN><DESCN>to</DESCN><DATAS>…</DATAS></PACKT>``.
  The client is ``IOS`` followed by a UUID; the module is ``SPA<mac>``.

``DATAS`` starts with a five-letter verb. The verbs used here (all seen on a
real module, see ``tests/vectors/``):

* ``APING`` ping; the module answers ``APING`` plus one 00 byte.
* ``SFILE seq`` asks for the structure files; answered ``FILES,<config>,<status>``.
* ``STATU seq start(2) length(2)`` reads memory; answered by ``STATV`` chunks:
  index, index of the next chunk (0 on the last), length, data.
* ``STATP count (address(2) byte byte)*``: the module pushes changed bytes.
  No sequence byte. Acknowledged by ``STATQ seq``.
* ``SPACK seq type length 46 cfg-version status-version address(2) value``:
  a write. Answered ``PACKS`` (payload not known; only the verb is used).

Numbers on the wire are big-endian.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

PORT = 10022

HELLO_REQUEST = b"<HELLO>1</HELLO>"

PING = b"APING"
FILES_REQUEST = b"SFILE"
FILES_ANSWER = b"FILES"
READ_REQUEST = b"STATU"
READ_ANSWER = b"STATV"
PUSH = b"STATP"
PUSH_ACK = b"STATQ"
WRITE_REQUEST = b"SPACK"
WRITE_ANSWER = b"PACKS"

# The byte that follows the pack type in a write: "set value".
WRITE_SET_VALUE = 0x46

# A read is answered in chunks of up to this many bytes (seen: 82 bytes come
# as 39 + 39 + 4).
CHUNK_SIZE = 39

_HELLO_RE = re.compile(rb"\A<HELLO>(.*)</HELLO>\Z", re.S)
_MAC_RE = re.compile(r"\A[0-9a-f]{2}(?::[0-9a-f]{2}){5}\Z")


class WireError(ValueError):
    """A datagram that does not have the expected form."""


@dataclass(frozen=True, slots=True)
class Hello:
    """The module's answer to HELLO."""

    spa_id: bytes  # "SPA" + MAC, exactly as the module sent it
    mac: str  # lower case, with colons
    name: str


@dataclass(frozen=True, slots=True)
class Packet:
    """One PACKT datagram."""

    source: bytes
    destination: bytes
    data: bytes

    @property
    def verb(self) -> bytes:
        """The first five bytes of the data."""
        return self.data[:5]

    @property
    def body(self) -> bytes:
        """The data after the verb."""
        return self.data[5:]


@dataclass(frozen=True, slots=True)
class Chunk:
    """One STATV chunk of a read."""

    index: int
    next_index: int  # 0 on the last chunk
    data: bytes


@dataclass(frozen=True, slots=True)
class Write:
    """A parsed SPACK (used by the stand-in module and the tests)."""

    seq: int
    pack_type: int
    config_version: int
    status_version: int
    address: int
    value: bytes


# -- discovery -----------------------------------------------------------------


def build_hello() -> bytes:
    """The discovery request."""
    return HELLO_REQUEST


def normalize_mac(text: str) -> str:
    """A MAC in lower case with colons; raises WireError if it is not one."""
    mac = text.strip().lower().replace("-", ":")
    if len(mac) == 12 and ":" not in mac:
        mac = ":".join(mac[i : i + 2] for i in range(0, 12, 2))
    if not _MAC_RE.match(mac):
        raise WireError(f"not a MAC address: {text!r}")
    return mac


def parse_hello(datagram: bytes) -> Hello:
    """Parse ``<HELLO>SPA<mac>|<name></HELLO>``."""
    match = _HELLO_RE.match(datagram)
    if match is None:
        raise WireError("not a HELLO answer")
    inner = match.group(1)
    spa_id, sep, name = inner.partition(b"|")
    if not sep or not spa_id.startswith(b"SPA"):
        raise WireError("HELLO answer without SPA<mac>|<name>")
    try:
        mac = normalize_mac(spa_id[3:].decode("ascii"))
    except UnicodeDecodeError as err:
        raise WireError("HELLO answer with a MAC that is not text") from err
    return Hello(spa_id=spa_id, mac=mac, name=name.decode("utf-8", errors="replace"))


def build_hello_answer(mac: str, name: str) -> bytes:
    """The module's answer to HELLO (for the stand-in module)."""
    return b"<HELLO>SPA" + mac.encode("ascii") + b"|" + name.encode("utf-8") + b"</HELLO>"


# -- packets -------------------------------------------------------------------


def build_packet(source: bytes, destination: bytes, data: bytes) -> bytes:
    """Wrap data in a PACKT."""
    return (
        b"<PACKT><SRCCN>"
        + source
        + b"</SRCCN><DESCN>"
        + destination
        + b"</DESCN><DATAS>"
        + data
        + b"</DATAS></PACKT>"
    )


def parse_packet(datagram: bytes) -> Packet:
    """Unwrap a PACKT. The data may hold any bytes, tags included."""
    head = b"<PACKT><SRCCN>"
    if not datagram.startswith(head) or not datagram.endswith(b"</DATAS></PACKT>"):
        raise WireError("not a PACKT")
    rest = datagram[len(head) :]
    source, sep, rest = rest.partition(b"</SRCCN><DESCN>")
    if not sep:
        raise WireError("PACKT without DESCN")
    destination, sep, rest = rest.partition(b"</DESCN><DATAS>")
    if not sep:
        raise WireError("PACKT without DATAS")
    data = rest[: -len(b"</DATAS></PACKT>")]
    return Packet(source=source, destination=destination, data=data)


# -- requests (client to module) -------------------------------------------------


def _byte(value: int) -> bytes:
    if not 0 <= value <= 0xFF:
        raise WireError(f"{value} does not fit in a byte")
    return bytes([value])


def _word(value: int) -> bytes:
    if not 0 <= value <= 0xFFFF:
        raise WireError(f"{value} does not fit in two bytes")
    return value.to_bytes(2, "big")


def build_ping() -> bytes:
    """``APING``."""
    return PING


def build_files_request(seq: int) -> bytes:
    """``SFILE seq``."""
    return FILES_REQUEST + _byte(seq)


def build_read(seq: int, start: int, length: int) -> bytes:
    """``STATU seq start length``."""
    return READ_REQUEST + _byte(seq) + _word(start) + _word(length)


def build_push_ack(seq: int) -> bytes:
    """``STATQ seq``."""
    return PUSH_ACK + _byte(seq)


def build_write(
    seq: int,
    pack_type: int,
    config_version: int,
    status_version: int,
    address: int,
    value: bytes,
) -> bytes:
    """``SPACK seq type length 46 cfg status address value``.

    This only builds the bytes. What may be written is decided by
    ``layout.check_write`` and enforced in ``client.py``.
    """
    body = (
        _byte(WRITE_SET_VALUE)
        + _byte(config_version)
        + _byte(status_version)
        + _word(address)
        + value
    )
    return WRITE_REQUEST + _byte(seq) + _byte(pack_type) + _byte(len(body)) + body


# -- answers (module to client) ----------------------------------------------------


def parse_ping_answer(data: bytes) -> bool:
    """True for ``APING`` with or without the trailing 00 byte."""
    return data.startswith(PING)


def parse_files(data: bytes) -> tuple[str, ...]:
    """``FILES,<config>,<status>`` → the file names."""
    if not data.startswith(FILES_ANSWER):
        raise WireError("not a FILES answer")
    text = data[len(FILES_ANSWER) :].decode("ascii", errors="replace")
    return tuple(part for part in text.split(",") if part)


def parse_chunk(data: bytes) -> Chunk:
    """``STATV index next length data``."""
    if not data.startswith(READ_ANSWER) or len(data) < 8:
        raise WireError("not a STATV chunk")
    index, next_index, length = data[5], data[6], data[7]
    payload = data[8:]
    if len(payload) != length:
        raise WireError(f"STATV chunk says {length} bytes and carries {len(payload)}")
    return Chunk(index=index, next_index=next_index, data=payload)


def parse_push(data: bytes) -> list[tuple[int, bytes]]:
    """``STATP count (address byte byte)*`` → [(address, two bytes), …]."""
    if not data.startswith(PUSH) or len(data) < 6:
        raise WireError("not a STATP push")
    count = data[5]
    entries = data[6:]
    if len(entries) != 4 * count:
        raise WireError(f"STATP says {count} entries and carries {len(entries)} bytes")
    return [
        (int.from_bytes(entries[i : i + 2], "big"), entries[i + 2 : i + 4])
        for i in range(0, len(entries), 4)
    ]


def parse_write(data: bytes) -> Write:
    """Parse an SPACK (the stand-in module uses this)."""
    if not data.startswith(WRITE_REQUEST) or len(data) < 8:
        raise WireError("not an SPACK")
    seq, pack_type, length = data[5], data[6], data[7]
    body = data[8:]
    if len(body) != length or length < 6 or body[0] != WRITE_SET_VALUE:
        raise WireError("SPACK with a malformed body")
    return Write(
        seq=seq,
        pack_type=pack_type,
        config_version=body[1],
        status_version=body[2],
        address=int.from_bytes(body[3:5], "big"),
        value=body[5:],
    )


# -- answers built by the stand-in module ---------------------------------------------


def build_ping_answer() -> bytes:
    """``APING`` plus one 00 byte, as the real module answers."""
    return PING + b"\x00"


def build_files(config_file: str, status_file: str) -> bytes:
    """``FILES,<config>,<status>``."""
    return FILES_ANSWER + b"," + config_file.encode("ascii") + b"," + status_file.encode("ascii")


def build_chunk(index: int, next_index: int, data: bytes) -> bytes:
    """``STATV index next length data``."""
    return READ_ANSWER + _byte(index) + _byte(next_index) + _byte(len(data)) + data


def build_push(entries: list[tuple[int, bytes]]) -> bytes:
    """``STATP count (address byte byte)*``."""
    out = PUSH + _byte(len(entries))
    for address, two in entries:
        if len(two) != 2:
            raise WireError("a push entry carries two bytes")
        out += _word(address) + two
    return out
