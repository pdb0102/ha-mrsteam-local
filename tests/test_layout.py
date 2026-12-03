"""The byte table and, above all, the write allow-list."""

from __future__ import annotations

import pytest

from custom_components.mrsteam_local.intouch2 import layout
from custom_components.mrsteam_local.intouch2.layout import Limits, WriteRefused, check_write

LIMITS = Limits(minutes_max=15, temperature_min=480, temperature_max=780)
FIVE = {0x0100, 0x0102, 0x0103, 0x0105, 0x0108}


def test_exactly_five_addresses_are_writable() -> None:
    assert set(layout.WRITABLE) == FIVE
    assert layout.WRITABLE == {0x0100: 1, 0x0102: 1, 0x0103: 1, 0x0105: 2, 0x0108: 2}


@pytest.mark.parametrize("value", [0, 1, 2, 15, 20, 255, 780])
def test_every_other_address_is_refused(value: int) -> None:
    for address in range(0x0400):
        if address in FIVE:
            continue
        with pytest.raises(WriteRefused):
            check_write(address, value, LIMITS)


def test_the_config_block_is_never_written() -> None:
    for address in range(layout.CONFIG_START, layout.CONFIG_START + layout.CONFIG_LENGTH):
        for value in (0, 1, 480, 880):
            with pytest.raises(WriteRefused):
                check_write(address, value, LIMITS)


@pytest.mark.parametrize("address", [0x0100, 0x0102, 0x0103])
def test_switch_bytes_take_only_0_or_1(address: int) -> None:
    assert check_write(address, 0, LIMITS) == 1
    assert check_write(address, 1, LIMITS) == 1
    for value in (2, 3, -1, 255, 256):
        with pytest.raises(WriteRefused):
            check_write(address, value, LIMITS)


def test_steam_is_never_written_as_2() -> None:
    with pytest.raises(WriteRefused, match="only 0 or 1"):
        check_write(layout.STEAM, 2, LIMITS)


@pytest.mark.parametrize("value", [True, False, 1.0, "1", None])
def test_only_whole_numbers(value: object) -> None:
    with pytest.raises(WriteRefused):
        check_write(layout.STEAM, value, LIMITS)  # type: ignore[arg-type]


def test_minutes_from_2_to_the_ceiling() -> None:
    for value in range(2, 16):
        assert check_write(layout.MINUTES, value, LIMITS) == 2
    for value in (-1, 0, 1, 16, 20, 60, 65535):
        with pytest.raises(WriteRefused):
            check_write(layout.MINUTES, value, LIMITS)


def test_temperature_from_the_unit_minimum_to_the_ceiling() -> None:
    for value in (480, 600, 780):
        assert check_write(layout.TARGET_TEMPERATURE, value, LIMITS) == 2
    for value in (0, 479, 781, 810, 880):
        with pytest.raises(WriteRefused):
            check_write(layout.TARGET_TEMPERATURE, value, LIMITS)


def test_unknown_limits_refuse() -> None:
    unknown = Limits(None, None, None)
    with pytest.raises(WriteRefused):
        check_write(layout.MINUTES, 10, unknown)
    with pytest.raises(WriteRefused):
        check_write(layout.TARGET_TEMPERATURE, 600, unknown)
    assert check_write(layout.STEAM, 0, unknown) == 1


def test_byte_table_matches_the_allow_list() -> None:
    addresses = [row.address for row in layout.BYTE_TABLE]
    assert len(addresses) == len(set(addresses))
    for row in layout.BYTE_TABLE:
        if row.address in FIVE:
            assert row.written != "never"
            assert row.size == layout.WRITABLE[row.address]
        else:
            assert row.written.startswith("never")
    config = next(row for row in layout.BYTE_TABLE if row.address == layout.CONFIG_START)
    assert config.size == 18
    assert "not written" in config.written


@pytest.mark.parametrize(
    ("steam", "outputs", "phase"),
    [
        (0, 0x00, "off"),
        (0, 0x01, "drain_pending"),
        (1, 0x0D, "filling"),
        (1, 0x0C, "filling"),
        (1, 0x05, "heating"),
        (1, 0x01, "at_temperature"),
        (2, 0x05, "heating"),
    ],
)
def test_phase(steam: int, outputs: int, phase: str) -> None:
    status = layout.decode({layout.STEAM: steam, layout.OUTPUTS: outputs})
    assert status.phase == phase
    assert phase in layout.PHASES
    assert status.autoflush_pending == (phase == "drain_pending")


def test_temperature_conversions() -> None:
    assert layout.raw_to_fahrenheit(780) == 110
    assert layout.fahrenheit_to_raw(110) == 780
    assert layout.fahrenheit_to_raw(80) == 480
    assert round(layout.raw_to_celsius(780), 1) == 43.3
    assert round(layout.raw_to_celsius(880), 1) == 48.9


@pytest.mark.parametrize(
    ("files", "mrsteam", "known"),
    [
        (("MrSt_C03.xml", "MrSt_S03.xml"), True, True),
        (("MrSt_C04.xml", "MrSt_S04.xml"), True, False),
        (("inYJ_C21.xml", "inYJ_S21.xml"), False, False),
        (("MrSt_C03.xml",), False, False),
        ((), False, False),
    ],
)
def test_structure_files(files: tuple[str, ...], mrsteam: bool, known: bool) -> None:
    assert layout.is_mrsteam(files) is mrsteam
    assert layout.is_known_layout(files) is known


# -- hard caps (review finding 4) ------------------------------------------------------------


@pytest.mark.parametrize(
    "limits", [Limits(90, 480, 1000), Limits(65535, 0, 65535), Limits(60, 480, 830)]
)
def test_hard_caps_whatever_the_limits_say(limits: Limits) -> None:
    """60 minutes and raw 830 (115 °F, 46.1 °C), checked on the raw value."""
    assert layout.HARD_MAX_MINUTES == 60
    assert layout.HARD_MAX_TEMPERATURE == 830
    assert round(layout.raw_to_celsius(830), 1) == 46.1
    assert layout.raw_to_fahrenheit(830) == 115
    assert check_write(layout.MINUTES, 60, limits) == 2
    assert check_write(layout.TARGET_TEMPERATURE, 830, limits) == 2
    for address, value in ((layout.MINUTES, 61), (layout.TARGET_TEMPERATURE, 831)):
        with pytest.raises(WriteRefused):
            check_write(address, value, limits)


def test_celsius_to_raw_rounds_to_the_nearest() -> None:
    assert layout.celsius_to_raw(43.7) == 787
    assert layout.celsius_to_raw(43.5) == 783
    assert layout.celsius_to_raw(46.1) == 830
    assert layout.celsius_to_raw(46.15) == 831  # above the hard cap after rounding


# -- error flags and firmware (review finding 8) -------------------------------------------------


@pytest.mark.parametrize(
    ("address", "bit", "name"),
    [
        (0x0110, 0, "power fail"),
        (0x0110, 1, "Prr2"),
        (0x0110, 2, "Prr1"),
        (0x0110, 3, "H2O2"),
        (0x0110, 4, "slave H2O2"),
        (0x0110, 5, "key stuck"),
        (0x0110, 6, "flash"),
        (0x0110, 7, "Prr3"),
        (0x0111, 0, "Prr4"),
    ],
)
def test_each_error_flag_has_its_name(address: int, bit: int, name: str) -> None:
    status = layout.decode({address: 1 << bit})
    assert status.problem
    assert status.error_names == [name]


def test_error_flags_without_a_name() -> None:
    status = layout.decode({layout.ERRORS: 0x80, layout.ERRORS + 1: 0x05})
    assert status.problem
    assert status.error_names == ["Prr3", "Prr4", "0x0111 bit 2"]


def test_firmware_from_the_core_bytes() -> None:
    """Core ID is the word at 0x011F-0x0120, revision 0x0121, release 0x0122."""
    status = layout.decode({0x011F: 0x01, 0x0120: 0x2C, 0x0121: 20, 0x0122: 3})
    assert (status.core_id, status.core_revision, status.core_release) == (300, 20, 3)
    assert status.model == "MrSteam 300"
    assert status.software == "20.3"
    assert status.firmware == "MrSteam 300 v20.3"


# -- the room temperature -------------------------------------------------------------------------


def _room(reading: int, rounded: int) -> dict[int, int]:
    """Memory with the two room temperature words: 0x0128 and 0x0116."""
    memory: dict[int, int] = {}
    for address, value in ((layout.ROOM_TEMPERATURE, reading), (0x0116, rounded)):
        memory[address], memory[address + 1] = value >> 8, value & 0xFF
    return memory


def test_room_temperature_words() -> None:
    assert layout.ROOM_TEMPERATURE == 0x0128
    assert layout.ROOM_TEMPERATURE_ROUNDED == 0x0116
    rows = {row.address: row for row in layout.BYTE_TABLE}
    assert rows[0x0128].used_for == "room temperature sensor"
    assert rows[0x0116].used_for == "recognizing the placeholders"


def test_the_placeholder_pair_is_no_reading() -> None:
    """0x0128 = 450 with 0x0116 = 500: the wall control has no reading."""
    assert layout.decode(_room(450, 500)).room_temperature is None


@pytest.mark.parametrize(("reading", "rounded"), [(470, 520), (486, 540), (523, 570), (551, 600)])
def test_room_temperature_readings_seen_on_the_reference_unit(reading: int, rounded: int) -> None:
    status = layout.decode(_room(reading, rounded))
    assert status.room_temperature == reading
    assert rounded == round((reading + 50) / 10) * 10


@pytest.mark.parametrize(("reading", "rounded"), [(450, 510), (455, 500), (449, 500)])
def test_only_the_pair_means_no_reading(reading: int, rounded: int) -> None:
    """One word at its placeholder alone is not enough: 450 can be a real reading."""
    assert layout.decode(_room(reading, rounded)).room_temperature == reading


def test_no_room_temperature_until_both_words_are_known() -> None:
    assert layout.decode({}).room_temperature is None
    for missing in (0x0116, 0x0117, 0x0128, 0x0129):
        memory = _room(470, 520)
        del memory[missing]
        assert layout.decode(memory).room_temperature is None
