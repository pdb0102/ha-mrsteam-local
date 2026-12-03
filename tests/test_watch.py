"""tools/watch.py is read-only: no write code, and only read verbs on the wire."""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
import sys

from fake_module import FakeModule

from .conftest import HOST

WATCH = Path(__file__).parent.parent / "tools" / "watch.py"
STANDARD = {"__future__", "argparse", "select", "socket", "sys", "time", "uuid"}


def test_no_write_code() -> None:
    source = WATCH.read_text(encoding="utf-8")
    for word in ("SPACK", "spack", "PACKS", "0x46", "\\x46"):
        assert word not in source, word
    imported = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= STANDARD, imported - STANDARD


async def test_watch_against_the_stand_in_module(fake: FakeModule) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(WATCH),
        HOST,
        "--port",
        str(fake.port),
        "--seconds",
        "1.2",
        "--every",
        "0.4",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    await asyncio.sleep(0.6)
    fake.wall_start()
    stdout, stderr = await asyncio.wait_for(process.communicate(), 15)
    output = stdout.decode()
    assert process.returncode == 0, stderr.decode()
    assert "structure files ,MrSt_C03.xml,MrSt_S03.xml" in output
    assert "block 0x0100:" in output
    assert "block 0x0000:" in output
    assert "push" in output
    assert "steam=1" in output
    verbs = {data[:5] for _, data in fake.received}
    assert verbs <= {b"APING", b"SFILE", b"STATU", b"STATQ"}
    assert fake.writes == []
