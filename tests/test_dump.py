"""tools/dump.py only asks and listens: no write or update code, only read verbs on the wire."""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
import sys

from fake_module import FakeModule

from .conftest import HOST

DUMP = Path(__file__).parent.parent / "tools" / "dump.py"
STANDARD = {"__future__", "argparse", "importlib", "re", "select", "socket", "sys", "time", "uuid"}


def test_no_write_or_update_code() -> None:
    source = DUMP.read_text(encoding="utf-8")
    for word in ("SPACK", "spack", "UPDTS", "updts", "0x46", "\\x46"):
        assert word not in source, word
    imported = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= STANDARD, imported - STANDARD


async def test_dump_against_the_stand_in_module(socket_enabled: None, tmp_path: Path) -> None:
    # Its own stand-in: a MAC other than the one the tool substitutes, so scrubbing shows.
    fake = FakeModule(mac="00:00:5e:00:53:2a", name="Test Steamer")
    await fake.start()
    try:
        out = tmp_path / "dump.txt"
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            str(DUMP),
            HOST,
            "--port",
            str(fake.port),
            "--no-guide",
            "--minutes",
            "0",
            "--out",
            str(out),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _stdout, stderr = await asyncio.wait_for(process.communicate(), 50)
    finally:
        await fake.stop()
    assert process.returncode == 0, stderr.decode()
    text = out.read_text(encoding="utf-8")
    assert "structure files: ,MrSt_C03.xml,MrSt_S03.xml" in text
    assert "status block 0x0100 x 82:" in text
    assert "config block 0x0000 x 18:" in text
    # The module's identity is replaced in the file, in plain text and in the hex log.
    assert "00:00:5e:00:53:01" in text
    assert fake.mac not in text and fake.mac.encode().hex() not in text
    assert fake.name not in text and fake.name.encode().hex() not in text
    verbs = {data[:5] for _, data in fake.received}
    assert verbs <= {b"<HELL", b"APING", b"SFILE", b"AVERS", b"CURCH", b"STATU", b"STATQ"}, verbs
    # The stand-in does not know the two read-only questions the app also asks; nothing else is odd.
    assert set(fake.violations) <= {"unknown verb b'AVERS'", "unknown verb b'CURCH'"}, (
        fake.violations
    )
    assert fake.writes == []
