"""The MrSt byte layout (structure version 3) as data, and the write allow-list.

Sources, as in DESIGN.md section 5:

* ``seen``: observed on the reference unit (pack "MrSteam 90 v11.0").
* ``G``: Gecko's own layout as published in the community library; taken as
  facts, not code.
* ``read``: present in a real read of the reference unit.

Temperatures are tenths of a °F above 32: raw 780 = 110 °F = 43.3 °C.

**What may be written** is decided here, in ``check_write``, and nowhere else.
``client.py`` calls it before every write, whatever asks for the write. Five
addresses, each with a fixed range; the config block is never written.

**Hard caps** (DESIGN section 5): never more than 60 minutes, never above raw
830 (115 °F, 46.1 °C), whatever the unit reports about itself and whatever the
ceilings say. ``check_write`` checks them on the raw value, after every
conversion and rounding. At 120 °F (raw 880) the unit sounds a 90 dB alarm.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

# -- blocks and structure files ---------------------------------------------------

STATUS_START = 0x0100
STATUS_LENGTH = 82
CONFIG_START = 0x0000
CONFIG_LENGTH = 18

# The layout below is for these structure files, and only for them.
CONFIG_FILE = "MrSt_C03.xml"
STATUS_FILE = "MrSt_S03.xml"
KNOWN_FILES = (CONFIG_FILE, STATUS_FILE)
# A Mr. Steam pack names its files "MrSt_…"; hot tubs have other names.
MRSTEAM_PREFIX = "MrSt_"

# Quoted in every write: pack type, config version, status version.
PACK_TYPE = 0x0D
CONFIG_VERSION = 3
STATUS_VERSION = 3

# -- addresses ---------------------------------------------------------------------

STEAM = 0x0100  # 1: 0 off, 1 on, 2 diagnostic mode
PAUSE = 0x0101  # 1: G
AROMA = 0x0102  # 1: aroma request
CHROMA = 0x0103  # 1: chroma (light) request
MINUTES = 0x0105  # 2: session minutes
PROGRAM = 0x0107  # 1: user, program 1, program 2
TARGET_TEMPERATURE = 0x0108  # 2: tenths of °F above 32
CLOCK_HOUR = 0x010C  # 1
FLAGS = 0x010D  # 1: bit 4 water in the generator, bit 6 master
HEATER_STATE = 0x010F  # 1: bit 3 heater state
ERRORS = 0x0110  # 2: error flags
JUMPERS = 0x0112  # 1
UNIT_MAX_MINUTES = 0x0113  # 2: the unit's most minutes
KEYPAD = 0x0115  # 1
# 2: the room temperature at 0x0128 again, rounded to a whole °F and about
# 5 °F higher (G: "room temperature"). Used only to recognize the placeholders.
ROOM_TEMPERATURE_ROUNDED = 0x0116
VERSIONS = 0x0119  # 0x0119-0x0124: boot and core versions, pack type
VERSIONS_LENGTH = 12
CORE_ID = 0x011F  # 2: 90 on the reference unit ("MrSteam 90")
CORE_REVISION = 0x0121  # 1: 11 on the reference unit ("v11.0")
CORE_RELEASE = 0x0122  # 1: 0
PACK_TYPE_AT = 0x011D  # 1: pack type, 13 (PACK_TYPE) for MrSt
STRUCTURE_VERSIONS_AT = 0x0123  # 2: config and status structure versions, 3 and 3
MINUTES_LEFT = 0x0125  # 2
OUTPUTS = 0x0127  # 1: bit 0 drain held shut, 1 aroma, 2 heater, 3 fill valve, 4 chroma
# 2: the room temperature measured by the wall control, tenths of a °F above
# 32 (G: "K1000 temperature"). Live only during a session, once someone has
# pressed a button at the control; placeholders otherwise.
ROOM_TEMPERATURE = 0x0128

UNIT_MIN_TEMPERATURE = 0x000B  # 2, config block
UNIT_MAX_TEMPERATURE = 0x000D  # 2, config block

# The error flags (G), by address and bit. Any other bit that is set is shown
# by its address and number; any bit at all counts as a problem.
ERROR_FLAGS: tuple[tuple[int, int, str], ...] = (
    (0x0110, 0, "power fail"),
    (0x0110, 1, "Prr2"),
    (0x0110, 2, "Prr1"),
    (0x0110, 3, "H2O2"),
    (0x0110, 4, "slave H2O2"),
    (0x0110, 5, "key stuck"),
    (0x0110, 6, "flash"),
    (0x0110, 7, "Prr3"),
    (0x0111, 0, "Prr4"),
)

FLAG_WATER = 1 << 4
FLAG_MASTER = 1 << 6
HEATER_ON = 1 << 3
OUT_DRAIN_SHUT = 1 << 0
OUT_AROMA = 1 << 1
OUT_HEATER = 1 << 2
OUT_FILL = 1 << 3
OUT_CHROMA = 1 << 4

# What the unit puts back at every off (seen).
UNIT_DEFAULT_MINUTES = 20
UNIT_DEFAULT_TEMPERATURE = 780

# What the two room temperature words hold whenever the wall control has no
# live reading (seen): 0x0128 = 450 (77 °F, 25.0 °C) and 0x0116 = 500
# (82 °F, 27.8 °C). Only the pair means "no reading".
ROOM_TEMPERATURE_PLACEHOLDER = 450
ROOM_TEMPERATURE_ROUNDED_PLACEHOLDER = 500

# The lowest session length that may be written.
MIN_MINUTES = 2

# Hard caps, in code only: no setting goes above them (DESIGN section 5).
HARD_MAX_MINUTES = 60
HARD_MAX_TEMPERATURE = 830  # 115 °F, 46.1 °C
ALARM_TEMPERATURE = 880  # 120 °F: the unit sounds its alarm; for reference only

# Home Assistant's defaults for its ceilings (DESIGN section 7).
DEFAULT_MINUTES_CEILING = 15
DEFAULT_TEMPERATURE_CEILING = 780  # 110 °F, 43.3 °C


@dataclass(frozen=True, slots=True)
class Field:
    """One row of the byte table."""

    address: int
    size: int
    meaning: str
    source: str
    used_for: str
    written: str


# DESIGN.md section 5, row for row.
BYTE_TABLE: tuple[Field, ...] = (
    Field(
        STEAM,
        1,
        "steam: 0 off, 1 on (2 = diagnostic mode)",
        "G, seen",
        "steam switch",
        "0 or 1 only, never 2",
    ),
    Field(PAUSE, 1, "pause", "G", "not in v1", "never"),
    Field(AROMA, 1, "aroma request", "G, seen", "aroma switch", "0 or 1"),
    Field(CHROMA, 1, "chroma (light) request", "G", "chroma switch", "0 or 1"),
    Field(
        MINUTES,
        2,
        "session minutes; the unit puts back 20 at every off",
        "G, seen",
        "minutes",
        "2 to the minutes ceiling; never above 60 (hard cap in code)",
    ),
    Field(PROGRAM, 1, "program: user, program 1, program 2", "G", "not in v1", "never"),
    Field(
        TARGET_TEMPERATURE,
        2,
        "target temperature; the unit puts back 780 at every off",
        "G, seen",
        "target temperature",
        "unit minimum to the temperature ceiling; never above 830 = 115 °F (hard cap in code)",
    ),
    Field(CLOCK_HOUR, 1, "clock, hour", "seen", "not used", "never"),
    Field(
        FLAGS,
        1,
        "flags: bit 4 water in the generator, bit 6 master",
        "G, seen",
        "water sensor",
        "never",
    ),
    Field(HEATER_STATE, 1, "bit 3 heater state", "G, seen", "not used", "never"),
    Field(
        ERRORS,
        2,
        "error flags: 0x0110 bit 0 power fail, 1 Prr2, 2 Prr1, 3 H2O2, 4 slave H2O2, "
        "5 key stuck, 6 flash, 7 Prr3; 0x0111 bit 0 Prr4",
        "G",
        "problem sensor",
        "never",
    ),
    Field(JUMPERS, 1, "jumpers; meaning unknown", "G", "diagnostics only", "never"),
    Field(
        UNIT_MAX_MINUTES,
        2,
        "the unit's most minutes",
        "G, read",
        "caps the minutes ceiling",
        "never",
    ),
    Field(KEYPAD, 1, "keypad type", "G", "diagnostics only", "never"),
    Field(
        ROOM_TEMPERATURE_ROUNDED,
        2,
        "room temperature: 0x0128 rounded to a whole °F, about 5 °F higher; 500 when no reading",
        "G, seen",
        "recognizing the placeholders",
        "never",
    ),
    Field(
        VERSIONS,
        VERSIONS_LENGTH,
        "0x0119 boot ID (word), 0x011B boot revision, 0x011C boot release, 0x011D pack "
        "type, 0x011F core ID (word), 0x0121 core revision, 0x0122 core release, "
        "0x0123-0x0124 library versions",
        "G, read",
        "firmware sensor",
        "never",
    ),
    Field(MINUTES_LEFT, 2, "minutes left", "G, seen", "minutes-left sensor", "never"),
    Field(
        OUTPUTS,
        1,
        "outputs: bit 0 drain held shut, 1 aroma, 2 heater, 3 fill valve, 4 chroma",
        "G, seen",
        "phase and AutoFlush sensors",
        "never",
    ),
    Field(
        ROOM_TEMPERATURE,
        2,
        "room temperature at the wall control (G: K1000 temperature); 450 when no reading",
        "G, seen",
        "room temperature sensor",
        "never",
    ),
    Field(
        CONFIG_START,
        CONFIG_LENGTH,
        "config: two stored programs, units, minimum (0x000B) "
        "and maximum (0x000D) temperature, valve types",
        "G, read",
        "min and max cap the temperature ceiling",
        "never; the config block is not written",
    ),
)


# -- the write allow-list ------------------------------------------------------------

# address -> size in bytes. Exactly these five, nothing else.
WRITABLE: Mapping[int, int] = {
    STEAM: 1,
    AROMA: 1,
    CHROMA: 1,
    MINUTES: 2,
    TARGET_TEMPERATURE: 2,
}

# Writable only while the steam is on. Home Assistant holds the next session's
# values while the steam is off (DESIGN section 6), so it never needs to write
# these then; the library refuses it as well.
WRITABLE_ONLY_WHILE_ON = frozenset({AROMA, CHROMA, MINUTES, TARGET_TEMPERATURE})


class WriteRefused(ValueError):
    """A write that the allow-list does not permit. Nothing was sent."""


@dataclass(frozen=True, slots=True)
class Limits:
    """The ranges in force for minutes and temperature.

    None means "not known" (not read yet, or what the unit reports makes no
    sense): then nothing is written to that address.
    """

    minutes_max: int | None
    temperature_min: int | None
    temperature_max: int | None


def status_block_fits(data: bytes) -> bool:
    """Whether an assembled read of the status block has its fixed bytes (DESIGN 4.8).

    Answers reach every client and a chunk carries no address, so another
    client's read of the same length can be assembled in its place. The
    status block of this layout has pack type 13 at 0x011D and structure
    versions 3 and 3 at 0x0123-0x0124.
    """
    if len(data) != STATUS_LENGTH:
        return False
    versions = STRUCTURE_VERSIONS_AT - STATUS_START
    return (
        data[PACK_TYPE_AT - STATUS_START] == PACK_TYPE
        and data[versions] == CONFIG_VERSION
        and data[versions + 1] == STATUS_VERSION
    )


def plausible_limit(value: int | None) -> bool:
    """A limit the unit reports about itself that can be used.

    0 and 0xFFFF make no sense as limits (an empty or unset word); a limit
    like that is not used, and nothing is written that depends on it.
    """
    return value is not None and 0 < value < 0xFFFF


def check_write(address: int, value: int, limits: Limits) -> int:
    """Raise WriteRefused unless this write is allowed; return its size in bytes."""
    if address not in WRITABLE:
        raise WriteRefused(f"address {address:#06x} is never written")
    if not isinstance(value, int) or isinstance(value, bool):
        raise WriteRefused(f"value {value!r} for {address:#06x} is not a whole number")
    if address in (STEAM, AROMA, CHROMA):
        if value not in (0, 1):
            raise WriteRefused(f"{address:#06x} takes only 0 or 1, not {value}")
    elif address == MINUTES:
        if value > HARD_MAX_MINUTES:
            raise WriteRefused(f"minutes {value} above the hard cap of {HARD_MAX_MINUTES}")
        if limits.minutes_max is None:
            raise WriteRefused("the minutes ceiling is not known")
        if not MIN_MINUTES <= value <= limits.minutes_max:
            raise WriteRefused(f"minutes {value} outside {MIN_MINUTES}..{limits.minutes_max}")
    elif address == TARGET_TEMPERATURE:
        if value > HARD_MAX_TEMPERATURE:
            raise WriteRefused(
                f"temperature {value} above the hard cap of {HARD_MAX_TEMPERATURE} (115 °F)"
            )
        if limits.temperature_min is None or limits.temperature_max is None:
            raise WriteRefused("the temperature range is not known")
        if not limits.temperature_min <= value <= limits.temperature_max:
            raise WriteRefused(
                f"temperature {value} outside {limits.temperature_min}..{limits.temperature_max}"
            )
    return WRITABLE[address]


# -- conversions ------------------------------------------------------------------------


def raw_to_fahrenheit(raw: int) -> float:
    """Tenths of a °F above 32 → °F."""
    return raw / 10 + 32


def fahrenheit_to_raw(fahrenheit: float) -> int:
    """°F → tenths of a °F above 32, rounded to a whole raw value."""
    return round((fahrenheit - 32) * 10)


def raw_to_celsius(raw: int) -> float:
    """Tenths of a °F above 32 → °C."""
    return raw / 18


def celsius_to_raw(celsius: float) -> int:
    """°C → tenths of a °F above 32, rounded to the nearest whole raw value."""
    return round(celsius * 18)


# -- decoding -----------------------------------------------------------------------------

PHASES = ("off", "filling", "heating", "at_temperature", "drain_pending")


@dataclass(frozen=True, slots=True)
class Status:
    """The status and config blocks, decoded."""

    steam: int
    aroma: int
    chroma: int
    minutes: int
    target_temperature: int  # raw
    flags: int
    heater_state: int
    errors: int
    unit_max_minutes: int
    minutes_left: int
    outputs: int
    core_id: int
    core_revision: int
    core_release: int
    versions: bytes
    unit_min_temperature: int | None  # raw; None while the config block is unknown
    unit_max_temperature: int | None
    # raw; None while the wall control has no live reading (the placeholders,
    # or a reading not seen to change in the running session), or while the
    # bytes are not known yet
    room_temperature: int | None

    @property
    def steam_on(self) -> bool:
        """Steam is running (1), or the unit is in diagnostic mode (2)."""
        return self.steam != 0

    @property
    def water(self) -> bool:
        """Water in the generator."""
        return bool(self.flags & FLAG_WATER)

    @property
    def drain_held_shut(self) -> bool:
        """The drain valve is held shut."""
        return bool(self.outputs & OUT_DRAIN_SHUT)

    @property
    def autoflush_pending(self) -> bool:
        """Off, with the drain still held shut: AutoFlush has not drained yet."""
        return not self.steam_on and self.drain_held_shut

    @property
    def phase(self) -> str:
        """off, filling, heating, at_temperature or drain_pending."""
        if self.steam_on:
            if self.outputs & OUT_FILL:
                return "filling"
            if self.outputs & OUT_HEATER:
                return "heating"
            return "at_temperature"
        if self.drain_held_shut:
            return "drain_pending"
        return "off"

    @property
    def error_names(self) -> list[str]:
        """The error flags that are set, by name; unnamed bits as "0x0111 bit 2"."""
        names = {(address, bit): name for address, bit, name in ERROR_FLAGS}
        found = []
        for address, byte in ((ERRORS, self.errors >> 8), (ERRORS + 1, self.errors & 0xFF)):
            for bit in range(8):
                if byte & (1 << bit):
                    found.append(names.get((address, bit), f"{address:#06x} bit {bit}"))
        return found

    @property
    def problem(self) -> bool:
        """Any error flag is set."""
        return self.errors != 0

    @property
    def model(self) -> str:
        """For example "MrSteam 90"."""
        return f"MrSteam {self.core_id}"

    @property
    def software(self) -> str:
        """For example "11.0"."""
        return f"{self.core_revision}.{self.core_release}"

    @property
    def firmware(self) -> str:
        """For example "MrSteam 90 v11.0"."""
        return f"{self.model} v{self.software}"


def _byte(memory: Mapping[int, int], address: int) -> int:
    return memory.get(address, 0)


def _word(memory: Mapping[int, int], address: int) -> int:
    return memory.get(address, 0) << 8 | memory.get(address + 1, 0)


def _room_temperature(memory: Mapping[int, int]) -> int | None:
    """The wall control's room temperature (raw), or None when there is no reading.

    The unit shows "no reading" by holding both words at their placeholders
    (0x0128 = 450 and 0x0116 = 500). One of them alone is no sign: 450 can be a
    real reading. Until both words are known, the placeholders cannot be told
    apart from a reading, so there is none either.
    """
    words = (ROOM_TEMPERATURE, ROOM_TEMPERATURE_ROUNDED)
    if any(address + i not in memory for address in words for i in (0, 1)):
        return None
    reading = _word(memory, ROOM_TEMPERATURE)
    if (
        reading == ROOM_TEMPERATURE_PLACEHOLDER
        and _word(memory, ROOM_TEMPERATURE_ROUNDED) == ROOM_TEMPERATURE_ROUNDED_PLACEHOLDER
    ):
        return None
    return reading


def decode(
    memory: Mapping[int, int], *, config_known: bool = True, room_live: bool = True
) -> Status:
    """Decode the blocks from a memory map (address → byte).

    ``room_live``: the room temperature words hold a reading of the running
    session. The words cannot tell: the unit can keep the last reading of a
    session that ended. Whoever follows the session knows (the client does).
    """
    return Status(
        steam=_byte(memory, STEAM),
        aroma=_byte(memory, AROMA),
        chroma=_byte(memory, CHROMA),
        minutes=_word(memory, MINUTES),
        target_temperature=_word(memory, TARGET_TEMPERATURE),
        flags=_byte(memory, FLAGS),
        heater_state=_byte(memory, HEATER_STATE),
        errors=_word(memory, ERRORS),
        unit_max_minutes=_word(memory, UNIT_MAX_MINUTES),
        minutes_left=_word(memory, MINUTES_LEFT),
        outputs=_byte(memory, OUTPUTS),
        core_id=_word(memory, CORE_ID),
        core_revision=_byte(memory, CORE_REVISION),
        core_release=_byte(memory, CORE_RELEASE),
        versions=bytes(_byte(memory, VERSIONS + i) for i in range(VERSIONS_LENGTH)),
        unit_min_temperature=_word(memory, UNIT_MIN_TEMPERATURE) if config_known else None,
        unit_max_temperature=_word(memory, UNIT_MAX_TEMPERATURE) if config_known else None,
        room_temperature=_room_temperature(memory) if room_live else None,
    )


def is_mrsteam(files: tuple[str, ...]) -> bool:
    """The structure files name a Mr. Steam pack."""
    return len(files) == 2 and all(name.startswith(MRSTEAM_PREFIX) for name in files)


def is_known_layout(files: tuple[str, ...]) -> bool:
    """The structure files are the ones this layout is for."""
    return tuple(files) == KNOWN_FILES
