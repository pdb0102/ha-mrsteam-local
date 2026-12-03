#!/usr/bin/env python3
"""Watch a SteamLinx module (Mr. Steam, Gecko in.touch2), read-only.

    python3 tools/watch.py <host> [--port 10022] [--seconds 600] [--every 10]

Says HELLO, pings until answered, asks for the structure files, reads the
status block (0x0100 x 82) and the config block (0x0000 x 18) and prints
them. Then it stays: a ping every 3 s, every push the module sends printed
(and acknowledged, as the module expects), and the status block read again
every --every seconds with the bytes that changed.

It sends only HELLO, APING, SFILE, STATU and STATQ. It has no code that
writes to the module. Standard library only; it does not use the
integration's library, so it can run anywhere with Python 3.
"""

from __future__ import annotations

import argparse
import select
import socket
import sys
import time
import uuid

PORT = 10022
STATUS_START, STATUS_LENGTH = 0x0100, 82
CONFIG_START, CONFIG_LENGTH = 0x0000, 18

# What this tool may send: nothing else, ever.
READ_ONLY_VERBS = frozenset({b"APING", b"SFILE", b"STATU", b"STATQ"})

NAMES = {
    0x0100: "steam",
    0x0102: "aroma",
    0x0103: "chroma",
    0x0105: "minutes",
    0x0106: "minutes",
    0x0108: "target",
    0x0109: "target",
    0x010C: "hour",
    0x010D: "flags",
    0x010F: "heater",
    0x0110: "errors",
    0x0111: "errors",
    0x0125: "left",
    0x0126: "left",
    0x0127: "outputs",
}


def say(*parts: object) -> None:
    """Print with the time."""
    print(time.strftime("%H:%M:%S"), *parts, flush=True)


class Watcher:
    """One read-only session."""

    def __init__(self, host: str, port: int) -> None:
        self.address = (host, port)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.connect(self.address)
        self.me = b"IOS" + str(uuid.uuid4()).encode()
        self.spa = b""
        self.seq = 0
        self.memory: dict[int, int] = {}
        self.last_ping = 0.0
        self.ping_answers = 0
        self.files: str | None = None
        self.chunks: dict[int, tuple[int, bytes]] = {}

    def next_seq(self) -> int:
        """1..255, then again."""
        self.seq = self.seq % 255 + 1
        return self.seq

    def send(self, data: bytes) -> None:
        """Send one request; refuses anything but the read-only verbs."""
        if data[:5] not in READ_ONLY_VERBS:
            raise ValueError(f"watch.py does not send {data[:5]!r}")
        self.sock.send(
            b"<PACKT><SRCCN>"
            + self.me
            + b"</SRCCN><DESCN>"
            + self.spa
            + b"</DESCN><DATAS>"
            + data
            + b"</DATAS></PACKT>"
        )

    def receive(self, seconds: float) -> None:
        """Handle what arrives for a while; keep pinging every 3 s."""
        end = time.monotonic() + seconds
        while True:
            now = time.monotonic()
            if self.spa and now - self.last_ping >= 3:
                self.send(b"APING")
                self.last_ping = now
            left = end - now
            if left <= 0:
                return
            ready, _, _ = select.select([self.sock], [], [], min(left, 0.5))
            if not ready:
                continue
            try:
                datagram = self.sock.recv(4096)
            except OSError:
                continue
            self.handle(datagram)

    def handle(self, datagram: bytes) -> None:
        """One datagram from the module."""
        if datagram.startswith(b"<HELLO>"):
            return
        head = b"<PACKT><SRCCN>" + self.spa + b"</SRCCN><DESCN>" + self.me + b"</DESCN><DATAS>"
        if not datagram.startswith(head) or not datagram.endswith(b"</DATAS></PACKT>"):
            return
        data = datagram[len(head) : -len(b"</DATAS></PACKT>")]
        verb, body = data[:5], data[5:]
        if verb == b"APING":
            self.ping_answers += 1
        elif verb == b"FILES":
            self.files = body.decode("ascii", "replace")
        elif verb == b"STATV" and len(body) >= 3:
            self.chunks[body[0]] = (body[1], body[3 : 3 + body[2]])
        elif verb == b"STATP" and len(body) >= 1:
            self.send(b"STATQ" + bytes([self.next_seq()]))
            parts = []
            for i in range(body[0]):
                entry = body[1 + 4 * i : 5 + 4 * i]
                if len(entry) < 4:
                    break
                address = entry[0] << 8 | entry[1]
                self.memory[address], self.memory[address + 1] = entry[2], entry[3]
                parts.append(f"{address:04x}={entry[2]:02x} {entry[3]:02x}")
            say("push", "  ".join(parts))
        else:
            say("other", verb.decode("latin1"), body.hex(" "))

    def read(self, start: int, length: int) -> bytes | None:
        """Read a block; only a whole one (every chunk, 0 to the last) counts."""
        for _ in range(3):
            self.chunks = {}
            self.send(
                b"STATU"
                + bytes([self.next_seq()])
                + start.to_bytes(2, "big")
                + length.to_bytes(2, "big")
            )
            end = time.monotonic() + 3
            while time.monotonic() < end:
                self.receive(0.2)
                data, index, seen = b"", 0, set()
                while index in self.chunks and index not in seen:
                    seen.add(index)
                    next_index, part = self.chunks[index]
                    data += part
                    if next_index == 0:
                        break
                    index = next_index
                if len(data) == length and index in self.chunks and self.chunks[index][0] == 0:
                    for i, value in enumerate(data):
                        self.memory[start + i] = value
                    return data
        return None

    def connect(self) -> None:
        """HELLO, the ping gate, SFILE."""
        self.sock.settimeout(3)
        self.sock.send(b"<HELLO>1</HELLO>")
        try:
            answer = self.sock.recv(2048)
        except TimeoutError:
            raise SystemExit("no answer to HELLO") from None
        if not answer.startswith(b"<HELLO>SPA") or b"|" not in answer:
            raise SystemExit(f"not a SteamLinx answer: {answer[:60]!r}")
        inner = answer[len(b"<HELLO>") : -len(b"</HELLO>")]
        self.spa, _, name = inner.partition(b"|")
        say("module", repr(name.decode("utf-8", "replace")))
        end = time.monotonic() + 6
        while self.ping_answers == 0 and time.monotonic() < end:
            self.last_ping = 0.0
            self.receive(0.5)
        if self.ping_answers == 0:
            raise SystemExit("the module answers no ping")
        for _ in range(3):
            self.send(b"SFILE" + bytes([self.next_seq()]))
            end = time.monotonic() + 2
            while self.files is None and time.monotonic() < end:
                self.receive(0.2)
            if self.files is not None:
                break
        say("structure files", self.files)

    def word(self, address: int) -> int:
        """Two bytes, big-endian."""
        return self.memory.get(address, 0) << 8 | self.memory.get(address + 1, 0)

    def summary(self) -> str:
        """The main values in words."""
        m = self.memory
        return (
            f"steam={m.get(0x0100)} minutes={self.word(0x0105)} "
            f"target={self.word(0x0108)} ({self.word(0x0108) / 18:.1f} C) "
            f"left={self.word(0x0125)} outputs={m.get(0x0127, 0):02x} "
            f"flags={m.get(0x010D, 0):02x} errors={self.word(0x0110):04x}"
        )


def main(argv: list[str] | None = None) -> None:
    """Watch until the time is up."""
    parser = argparse.ArgumentParser(description="Watch a SteamLinx module, read-only.")
    parser.add_argument("host", help="the module's address or name")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--seconds", type=float, default=600)
    parser.add_argument("--every", type=float, default=10, help="seconds between reads")
    args = parser.parse_args(argv)

    watcher = Watcher(args.host, args.port)
    watcher.connect()
    for start, length in ((STATUS_START, STATUS_LENGTH), (CONFIG_START, CONFIG_LENGTH)):
        data = watcher.read(start, length)
        if data is None:
            raise SystemExit(f"no complete answer for block {start:#06x}")
        say(f"block {start:#06x}:", data.hex(" "))
    say("now", watcher.summary())
    span = range(STATUS_START, STATUS_START + STATUS_LENGTH)
    previous = {a: watcher.memory.get(a, 0) for a in span}
    end = time.monotonic() + args.seconds
    while time.monotonic() < end:
        watcher.receive(min(args.every, max(0.0, end - time.monotonic())))
        if time.monotonic() >= end:
            break
        if watcher.read(STATUS_START, STATUS_LENGTH) is None:
            say("no complete answer to a read")
            continue
        changed = [
            f"{a:04x} {NAMES.get(a, '?')}: {previous[a]:02x}->{watcher.memory[a]:02x}"
            for a in span
            if watcher.memory[a] != previous[a]
        ]
        if changed:
            say("changed", "  ".join(changed))
            say("now", watcher.summary())
        previous = {a: watcher.memory.get(a, 0) for a in span}
    say("end", watcher.summary())


if __name__ == "__main__":
    main(sys.argv[1:])
