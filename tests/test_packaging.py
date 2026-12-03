"""Manifest, texts, licence, and nothing of one household in the folder."""

from __future__ import annotations

import ast
import ipaddress
import json
from pathlib import Path
import re
from typing import Any

from custom_components.mrsteam_local.binary_sensor import BINARY_SENSORS
from custom_components.mrsteam_local.const import DOMAIN
from custom_components.mrsteam_local.intouch2 import layout
from custom_components.mrsteam_local.sensor import SENSORS

ROOT = Path(__file__).parent.parent
COMPONENT = ROOT / "custom_components" / "mrsteam_local"


def _load(name: str) -> dict[str, Any]:
    return json.loads((COMPONENT / name).read_text(encoding="utf-8"))


def test_manifest() -> None:
    manifest = _load("manifest.json")
    assert manifest["domain"] == DOMAIN == "mrsteam_local"
    assert manifest["name"] == "Mr. Steam (local)"
    assert manifest["version"] == "0.1.0"
    assert manifest["iot_class"] == "local_push"
    assert manifest["config_flow"] is True
    assert manifest["dhcp"] == [{"hostname": "intouch2*"}]
    assert manifest["requirements"] == []
    assert manifest["codeowners"] == ["@pdb0102"]


def test_hacs_and_licence() -> None:
    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    assert hacs["name"] == "Mr. Steam (local)"
    licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert licence.startswith("MIT License")
    assert "Copyright (c) 2026 Peter Dennis Bartok" in licence


def test_shipped_code_imports_only_the_standard_library_and_home_assistant() -> None:
    allowed_third_party = {"homeassistant", "probatio", "yarl"}  # the last two come with HA
    for source in COMPONENT.rglob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            for name in names:
                top = name.split(".")[0]
                assert top in allowed_third_party or top in _stdlib(), f"{source.name}: {name}"
    for source in (COMPONENT / "intouch2").glob("*.py"):
        assert "homeassistant" not in source.read_text(encoding="utf-8"), source.name


def _stdlib() -> set[str]:
    import sys

    return set(sys.stdlib_module_names)


def test_english_texts_are_complete() -> None:
    strings = _load("strings.json")
    assert _load("translations/en.json") == strings

    flow = (COMPONENT / "config_flow.py").read_text(encoding="utf-8")
    steps = set(re.findall(r'step_id="(\w+)"', flow))
    assert steps == set(strings["config"]["step"]) | set(strings["options"]["step"])
    errors = set(re.findall(r'"(\w+)"\s*$', flow, re.M)) & {
        "cannot_connect",
        "invalid_host",
        "not_mrsteam",
    }
    assert errors <= set(strings["config"]["error"])
    assert set(strings["config"]["error"]) == {"cannot_connect", "invalid_host", "not_mrsteam"}
    aborts = set(re.findall(r'reason="(\w+)"', flow))
    options_aborts = {"not_connected", "unit_limits_invalid"}
    assert aborts - options_aborts <= set(strings["config"]["abort"])
    assert options_aborts == set(strings["options"]["abort"])
    assert {"minutes_out_of_range", "temperature_out_of_range"} == set(strings["options"]["error"])

    entity = strings["entity"]
    for description in SENSORS:
        assert description.translation_key in entity["sensor"]
    assert set(entity["sensor"]["phase"]["state"]) == set(layout.PHASES)
    for binary in BINARY_SENSORS:
        assert binary.translation_key in entity["binary_sensor"]
    assert set(entity["switch"]) == {"aroma", "chroma"}
    assert set(entity["number"]) == {"minutes", "target_temperature"}

    used: set[str] = set()
    for name in ("__init__.py", "coordinator.py"):  # where errors are raised
        text = (COMPONENT / name).read_text(encoding="utf-8")
        used |= set(re.findall(r'translation_key="(\w+)"', text))
        used |= {f"start_refused_{r}" for r in ("not_connected", "read_only", "unit_problem")}
        used |= set(re.findall(r'key = "(\w+)"', text))
    used -= {"unknown_layout"}
    assert used == set(strings["exceptions"])
    assert "unknown_layout" in strings["issues"]


# -- nothing of one household -------------------------------------------------------------------

DOC_MAC = re.compile(r"00([:-]?)00\1(?i:5e)\1(00)\1(53)\1[0-9a-fA-F]{2}")
ANY_MAC = re.compile(r"\b[0-9a-f]{2}(?:[:-][0-9a-f]{2}){5}\b", re.I)
ANY_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
SKIP = {".venv", ".pytest_cache", ".ruff_cache", "__pycache__"}


def _files() -> list[Path]:
    return [
        path
        for path in ROOT.rglob("*")
        if path.is_file()
        and not SKIP & set(path.relative_to(ROOT).parts)
        and path.suffix in {".py", ".md", ".json", ".txt", ".ini", ".toml", ""}
    ]


def test_no_real_mac_addresses() -> None:
    for path in _files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for found in ANY_MAC.findall(text):
            assert DOC_MAC.fullmatch(found), f"{path.relative_to(ROOT)}: {found}"
        compact = re.findall(r"SPA([0-9a-f:]{17})", text, re.I)
        for found in compact:
            assert DOC_MAC.fullmatch(found), f"{path.relative_to(ROOT)}: {found}"


def test_no_house_addresses() -> None:
    for path in _files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for found in ANY_IPV4.findall(text):
            try:
                address = ipaddress.IPv4Address(found)
            except ValueError:
                continue  # a version number, say
            allowed = (
                address.is_loopback
                or address.is_unspecified
                or address in ipaddress.IPv4Network("192.0.2.0/24")  # documentation
            )
            assert allowed or not address.is_private, f"{path.relative_to(ROOT)}: {found}"


def test_the_vector_is_scrubbed() -> None:
    vector = (ROOT / "tests" / "vectors" / "real-read-2026-12-02.txt").read_text(encoding="utf-8")
    for line in vector.splitlines():
        if line.startswith("#"):
            continue
        data = bytes.fromhex(line.split()[2])
        for mac in re.findall(rb"SPA([0-9a-fA-F:]{17})", data):
            assert DOC_MAC.fullmatch(mac.decode())
