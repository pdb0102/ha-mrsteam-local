#!/usr/bin/env python3
"""Record what a Mr. Steam SteamLinx module (Gecko in.touch2) says, for comparing units.

This tool only asks and listens. It contains no code that changes anything on the
module or the steam generator: no writes, no update commands. Everything that
happens to the steam shower during a recording is done by you, at its own control.

Usage:
    python3 dump.py                  find the module on the local network, then record
    python3 dump.py 192.0.2.50     use this address
Options:
    --minutes N    how long to record pushes after the guided steps (default 2)
    --no-guide     skip the guided steps at the wall control; just record for --minutes
    --scan         also read the module's memory 0x0000-0x03FF (read-only)
    --out FILE     where to write the result (default: steamlinx-dump-<date>-<time>.txt)
    --keep-ids     do not replace the module's MAC address and name in the output
    --port N       the module's UDP port (default 10022)

The result is one text file. By default the module's MAC address is replaced by
00:00:5e:00:53:01 and its name by "Module", so the file can be shared as it is.
Standard library only; Python 3.8 or newer.
"""

import argparse
import re
import socket
import sys
import time
import uuid

TOOL_VERSION = "0.1.0"
PORT = 10022  # the module's UDP port; --port changes it (for tests against a stand-in)
SCRUB_MAC = "00:00:5e:00:53:01"
SCRUB_NAME = "Module"
CHUNK_TIMEOUT = 3.0
PING_EVERY = 3.0

# What the reference unit (pack "MrSteam 90 v11.0", in.touch EN 70 v14.0, CO 69 v11.0,
# MrSt_C03/MrSt_S03) answered on 2026-12-02 with the steam off, for comparison.
REFERENCE_CONFIG = bytes.fromhex("02da000a00030c000f000001e0037001 0203".replace(" ", ""))
REFERENCE_STATUS_FIXED = {  # address: (size, value, meaning)
    0x0113: (2, 60, "unit's most minutes"),
    0x0115: (1, 4, "keypad type"),
    0x011D: (1, 13, "pack type"),
    0x011F: (2, 90, "pack core ID"),
    0x0121: (1, 11, "pack core revision"),
    0x0122: (1, 0, "pack core release"),
    0x0123: (1, 3, "config library"),
    0x0124: (1, 3, "status library"),
}
STATUS_FIELDS = [  # address, size, meaning (byte meanings as in the integration's design)
    (0x0100, 1, "steam (0 off, 1 on, 2 diagnostic)"),
    (0x0101, 1, "pause"),
    (0x0102, 1, "aroma request"),
    (0x0103, 1, "chroma request"),
    (0x0105, 2, "session minutes"),
    (0x0107, 1, "program (0 user, 1, 2)"),
    (0x0108, 2, "target temperature, tenths of a degree F above 32"),
    (0x010C, 1, "clock hour"),
    (0x010D, 1, "flags (bit 4 water, bit 6 master)"),
    (0x010F, 1, "heater state flags"),
    (0x0110, 2, "error flags"),
    (0x0112, 1, "jumpers"),
    (0x0113, 2, "unit's most minutes"),
    (0x0115, 1, "keypad type"),
    (0x0116, 2, "room temperature (?)"),
    (0x0119, 2, "boot ID"),
    (0x011B, 1, "boot revision"),
    (0x011C, 1, "boot release"),
    (0x011D, 1, "pack type"),
    (0x011F, 2, "pack core ID"),
    (0x0121, 1, "pack core revision"),
    (0x0122, 1, "pack core release"),
    (0x0123, 1, "config library"),
    (0x0124, 1, "status library"),
    (0x0125, 2, "minutes left"),
    (0x0127, 1, "outputs (bit 0 drain shut, 1 aroma, 2 heater, 3 fill, 4 chroma)"),
    (0x0128, 2, "K1000 temperature (?)"),
]
GUIDE = [
    "Turn the steam ON at the wall control (only if you are there and the room is safe to steam).",
    "Change the session time at the wall control.",
    "Change the temperature at the wall control.",
    "Press the aroma (flower) button, if your control has one. Press it again.",
    "Press the light (chroma) button, if your control has one. Press it again.",
    "Turn the steam OFF at the wall control.",
]


class Recorder:
    """One session with one module: everything sent and received is logged."""

    def __init__(self, host, keep_ids, port=PORT):
        self.host = host
        self.port = port
        self.keep_ids = keep_ids
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("0.0.0.0", 0))
        self.me = b"IOS" + str(uuid.uuid4()).encode()
        self.spa = None  # b"SPA<mac>"
        self.mac = None
        self.name = None
        self.seq = 0
        self.t0 = time.time()
        self.lines = []  # the raw log
        self.mem = {}
        self.pings = 0
        self.last_ping = 0.0
        self.answers = {}  # verb -> last DATAS payload after the verb
        self.chunks = None

    # ---- output -------------------------------------------------------
    def scrub(self, data):
        """Replace the module's MAC and name, unless --keep-ids."""
        if self.keep_ids or not self.mac:
            return data
        data = data.replace(self.mac.encode(), SCRUB_MAC.encode())
        if self.name:
            data = data.replace(
                b"|" + self.name.encode("latin1", "replace"), b"|" + SCRUB_NAME.encode()
            )
        return data

    def log(self, kind, text):
        """Add a line to the log."""
        line = f"{time.time() - self.t0:9.3f} {kind} {text}"
        self.lines.append(line)
        return line

    def say(self, text):
        """Print a line and log it."""
        print(text, flush=True)
        self.log("..", text)

    # ---- sending ------------------------------------------------------
    def nseq(self):
        """The next sequence byte."""
        self.seq = self.seq % 255 + 1
        return bytes([self.seq])

    def raw(self, data):
        """Send a datagram as it is."""
        self.log(">>", self.scrub(data).hex())
        self.sock.sendto(data, (self.host, self.port))

    def send(self, datas):
        """Send one request wrapped for this module."""
        self.raw(
            b"<PACKT><SRCCN>"
            + self.me
            + b"</SRCCN><DESCN>"
            + self.spa
            + b"</DESCN><DATAS>"
            + datas
            + b"</DATAS></PACKT>"
        )

    # ---- receiving ----------------------------------------------------
    def pump(self, seconds):
        """Receive for a while, pinging every few seconds."""
        end = time.time() + seconds
        while True:
            now = time.time()
            if self.spa and now - self.last_ping > PING_EVERY:
                self.send(b"APING")
                self.last_ping = now
            left = end - now
            if left <= 0:
                return
            self.sock.settimeout(min(left, 0.5))
            try:
                data, addr = self.sock.recvfrom(4096)
            except socket.timeout:  # noqa: UP041 (TimeoutError only from Python 3.10)
                continue
            except OSError:
                continue
            if addr[0] != self.host:
                continue
            self.log("<<", self.scrub(data).hex())
            self.handle(data)

    def handle(self, data):
        """Take one datagram from the module."""
        m = re.search(rb"<DATAS>(.*)</DATAS>", data, re.S)
        if not m:
            return
        d = m.group(1)
        verb, rest = d[:5], d[5:]
        if verb == b"APING":
            self.pings += 1
            return
        self.answers[verb] = rest
        if verb == b"STATV" and self.chunks is not None and len(rest) >= 3:
            idx, nxt, ln = rest[0], rest[1], rest[2]
            self.chunks[idx] = (nxt, rest[3 : 3 + ln])
        elif verb == b"STATP" and rest:
            n = rest[0]
            parts = []
            for i in range(n):
                e = rest[1 + 4 * i : 5 + 4 * i]
                if len(e) < 4:
                    break
                addr = e[0] << 8 | e[1]
                self.mem[addr], self.mem[addr + 1] = e[2], e[3]
                parts.append(f"{addr:04x}={e[2]:02x} {e[3]:02x}")
            self.log("..", "push: " + "  ".join(parts))
            print("   push: " + "  ".join(parts), flush=True)
            self.send(b"STATQ" + self.nseq())

    # ---- requests -----------------------------------------------------
    def ask(self, verb, answer_verb, tries=3, wait=2.0):
        """Send a read-only question and wait for its answer."""
        for _ in range(tries):
            self.answers.pop(answer_verb, None)
            self.send(verb + self.nseq())
            end = time.time() + wait
            while answer_verb not in self.answers and time.time() < end:
                self.pump(0.2)
            if answer_verb in self.answers:
                return self.answers[answer_verb]
        return None

    def read(self, start, length, tries=6):
        """Read memory; accept only a complete answer of the asked length."""
        for _ in range(tries):
            self.chunks = {}
            self.send(b"STATU" + self.nseq() + start.to_bytes(2, "big") + length.to_bytes(2, "big"))
            end = time.time() + CHUNK_TIMEOUT
            while time.time() < end:
                self.pump(0.2)
                last = [i for i, (nxt, _) in self.chunks.items() if nxt == 0]
                if last and sorted(self.chunks) == list(range(last[0] + 1)):
                    blob = b"".join(self.chunks[i][1] for i in sorted(self.chunks))
                    if len(blob) == length:
                        self.chunks = None
                        for i, b in enumerate(blob):
                            self.mem[start + i] = b
                        return blob
                    break
            self.log(
                "..", f"read {start:#06x} x {length}: incomplete or wrong length, asking again"
            )
        self.chunks = None
        return None

    # ---- steps --------------------------------------------------------
    def hello(self):
        """Greet the module by its address and learn its identity."""
        self.sock.settimeout(3)
        for _ in range(3):
            self.raw(b"<HELLO>1</HELLO>")
            try:
                data, addr = self.sock.recvfrom(2048)
            except socket.timeout:  # noqa: UP041 (TimeoutError only from Python 3.10)
                continue
            m = re.match(rb"<HELLO>(SPA([0-9a-fA-F:]{17}))\|(.*)</HELLO>", data, re.S)
            if addr[0] == self.host and m:
                self.spa, self.mac = m.group(1), m.group(2).decode()
                self.name = m.group(3).decode("latin1")
                self.log("<<", self.scrub(data).hex())
                return True
        return False

    def ping_gate(self):
        """Ping until the module answers; it ignores a client before that."""
        end = time.time() + 8
        while self.pings == 0 and time.time() < end:
            self.last_ping = 0.0
            self.pump(0.5)
        return self.pings > 0


def discover(seconds=4.0, port=PORT):
    """Broadcast the greeting (three times, a second apart) and collect the modules that answer.

    The module answered the all-ones broadcast on the reference network, not the
    subnet's own broadcast address; one greeting can go unanswered.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.bind(("0.0.0.0", 0))
    found = {}
    start = time.time()
    sent = 0
    while time.time() - start < seconds:
        if sent < 3 and time.time() - start >= sent:
            s.sendto(b"<HELLO>1</HELLO>", ("<broadcast>", port))
            sent += 1
        s.settimeout(0.2)
        try:
            data, addr = s.recvfrom(2048)
        except socket.timeout:  # noqa: UP041 (TimeoutError only from Python 3.10)
            continue
        if data.startswith(b"<HELLO>SPA"):
            found[addr[0]] = data
    return found


def word(mem, addr):
    """A 2-byte value, high byte first."""
    return mem.get(addr, 0) << 8 | mem.get(addr + 1, 0)


def value(mem, addr, size):
    """A 1- or 2-byte value."""
    return mem.get(addr, 0) if size == 1 else word(mem, addr)


def summary(rec, status, config, versions, channel):
    """The decoded summary at the top of the file."""
    out = ["== Summary"]
    out.append(f"tool {TOOL_VERSION}; recorded {time.strftime('%Y-%m-%d %H:%M:%S %z')}")
    out.append(
        "module: "
        + (rec.scrub(rec.spa).decode() if rec.spa else "?")
        + (" (MAC and name replaced)" if not rec.keep_ids else "")
    )
    files = rec.answers.get(b"FILES")
    out.append("structure files: " + (files.decode("latin1") if files is not None else "no answer"))
    if versions:
        out.append("version answer (raw): " + versions.hex(" "))
        if len(versions) >= 8:
            en = (versions[1], versions[2], versions[3])
            co = (versions[5], versions[6], versions[7])
            out.append(
                f"in.touch EN {en[0]} v{en[1]}.{en[2]}, CO {co[0]} v{co[1]}.{co[2]}"
                " (reading of the raw bytes; the reference unit: EN 70 v14.0, CO 69 v11.0)"
            )
    else:
        out.append("version answer: none")
    if channel:
        out.append(
            "radio answer (raw): "
            + channel.hex(" ")
            + (f"  -> channel {channel[0]}, signal {channel[1]}" if len(channel) >= 2 else "")
            + " (the reference unit: channel 28, signal 62-64)"
        )
    else:
        out.append("radio answer: none")
    if status:
        m = rec.mem
        out.append(
            f"pack: core ID {word(m, 0x011F)} v{m.get(0x0121, 0)}.{m.get(0x0122, 0)}, "
            f"pack type {m.get(0x011D, 0)} (the reference unit: MrSteam 90 v11.0, type 13)"
        )
        out.append("status block 0x0100 x 82: " + status.hex(" "))
        for addr, size, meaning in STATUS_FIELDS:
            out.append(f"  {addr:#06x} {meaning}: {value(m, addr, size)}")
        diffs = [
            f"{a:#06x} {mean}: {value(m, a, s)} (reference {ref})"
            for a, (s, ref, mean) in REFERENCE_STATUS_FIXED.items()
            if value(m, a, s) != ref
        ]
        out.append(
            "differs from the reference unit: "
            + ("; ".join(diffs) if diffs else "nothing in the fixed bytes")
        )
    else:
        out.append("status block: no complete answer")
    if config:
        out.append(
            "config block 0x0000 x 18: "
            + config.hex(" ")
            + (
                "  (same as the reference unit)"
                if config == REFERENCE_CONFIG
                else "  (reference: " + REFERENCE_CONFIG.hex(" ") + ")"
            )
        )
        out.append(
            f"  temperature range: {word({0: config[11], 1: config[12]}, 0)} to "
            f"{word({0: config[13], 1: config[14]}, 0)} (tenths of a degree F above 32)"
        )
    else:
        out.append("config block: no complete answer")
    return out


def main():
    """Find the module, ask, guide, record, write the file."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("host", nargs="?")
    ap.add_argument("--minutes", type=float, default=2.0)
    ap.add_argument("--no-guide", action="store_true")
    ap.add_argument("--scan", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--keep-ids", action="store_true")
    ap.add_argument("--port", type=int, default=PORT)
    a = ap.parse_args()

    host = a.host
    if host:
        try:
            host = socket.gethostbyname(host)
        except OSError:
            sys.exit(f"Cannot resolve {host}.")
    else:
        print("Looking for SteamLinx modules on the local network...", flush=True)
        found = discover(port=a.port)
        if not found:
            sys.exit("No module answered. Give its address: python3 dump.py <address>")
        if len(found) > 1:
            sys.exit("Several modules answered: " + ", ".join(found) + ". Give one address.")
        host = next(iter(found))
    rec = Recorder(host, a.keep_ids, a.port)
    print(
        "This tool only asks and listens; it changes nothing on the module or the generator.",
        flush=True,
    )
    if not rec.hello():
        sys.exit(f"{host} did not answer the greeting on UDP port {a.port}.")
    print("Module found: " + rec.scrub(rec.spa).decode(), flush=True)
    if not rec.ping_gate():
        sys.exit("The module did not answer pings; it ignores a client until it has.")
    rec.ask(b"SFILE", b"FILES")
    versions = rec.ask(b"AVERS", b"SVERS")
    channel = rec.ask(b"CURCH", b"CHCUR")
    status = rec.read(0x0100, 0x52)
    config = rec.read(0x0000, 0x12)
    if a.scan:
        for start in range(0x0000, 0x0400, 0x40):
            rec.read(start, 0x40)
    print("\n".join(summary(rec, status, config, versions, channel)), flush=True)

    if not a.no_guide:
        print(
            "\nGuided steps. Do each one at the steam shower's own control, then press Enter here."
            "\nType s and Enter to skip a step. The tool never operates the shower itself.",
            flush=True,
        )
        for i, step in enumerate(GUIDE, 1):
            print(f"\nStep {i}: {step}", flush=True)
            rec.log("..", f"step {i} shown: {step}")
            t = time.time()
            # Keep listening while waiting for Enter: read stdin in short polls where possible.
            answer = wait_for_enter(rec)
            rec.log(
                "..",
                f"step {i} {'skipped' if answer == 's' else 'done'} after {time.time() - t:.1f} s",
            )
            rec.pump(2)
            rec.read(0x0100, 0x52)
    if a.minutes > 0:
        print(f"\nRecording for {a.minutes:g} more minute(s)...", flush=True)
        end = time.time() + a.minutes * 60
        while time.time() < end:
            rec.pump(min(30, end - time.time()))
            rec.read(0x0100, 0x52)

    final = rec.read(0x0100, 0x52)
    out = a.out or time.strftime("steamlinx-dump-%Y%m%d-%H%M%S.txt")
    with open(out, "w", encoding="utf-8") as f:
        f.write("# SteamLinx module recording (dump.py, read-only).\n")
        f.write(
            "# Lines: seconds since start, >> sent / << received (UDP payload, hex) / .. notes.\n"
        )
        f.write(
            "\n".join(summary(rec, final or status, config, versions, channel)) + "\n\n== Log\n"
        )
        f.write("\n".join(rec.lines) + "\n")
    print(f"\nWritten: {out}", flush=True)


def wait_for_enter(rec):
    """Wait for a line on stdin while still answering the module's pushes."""
    try:
        import select

        if hasattr(select, "select") and sys.platform != "win32":
            while True:
                r, _, _ = select.select([sys.stdin], [], [], 0.5)
                if r:
                    return sys.stdin.readline().strip().lower()
                rec.pump(0.01)
    except ImportError, ValueError, OSError:
        pass
    return input().strip().lower()  # Windows: pushes wait in the socket until Enter


if __name__ == "__main__":
    main()
