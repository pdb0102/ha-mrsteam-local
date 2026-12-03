"""Constants of the Mr. Steam (local) integration."""

from __future__ import annotations

import logging

from homeassistant.const import Platform
from homeassistant.util.hass_dict import HassKey

from .intouch2 import layout, wire
from .intouch2.client import Timing

DOMAIN = "mrsteam_local"

# Entries whose client, closed for a reload, could not turn off the session
# this Home Assistant started, with the (monotonic) time it closed: the next
# client of the entry is told, within HAND_OVER_SECONDS only (memory only;
# DESIGN section 6). Never across a disable and a later enable.
STARTED_HERE: HassKey[dict[str, float]] = HassKey(f"{DOMAIN}_started_here")
HAND_OVER_SECONDS = 30.0
LOGGER = logging.getLogger(__package__)
MANUFACTURER = "Mr. Steam"
PLATFORMS = [Platform.BINARY_SENSOR, Platform.NUMBER, Platform.SENSOR, Platform.SWITCH]

DEFAULT_PORT = wire.PORT

# Options (DESIGN section 7)
CONF_MAX_MINUTES = "max_minutes"
# The temperature ceiling: typed on the options page in the owner's unit
# (°C with one decimal, or whole °F), stored as the unit's raw value (tenths
# of a °F above 32), so that nothing is converted twice.
CONF_MAX_TEMPERATURE = "max_temperature"  # the field on the options page
CONF_MAX_TEMPERATURE_RAW = "max_temperature_raw"  # what is stored
CONF_MAY_START = "may_start"
DEFAULT_MAX_MINUTES = layout.DEFAULT_MINUTES_CEILING  # 15
DEFAULT_MAX_TEMPERATURE_RAW = layout.DEFAULT_TEMPERATURE_CEILING  # 780: 110 °F, 43.3 °C
DEFAULT_MAY_START = False

# The library's waiting times. The tests replace this.
TIMING = Timing()

# The TempoFlex's own rule for remote starts (manual PUR100547): an untouched
# remote start ends after 10 minutes; then remote starts are refused for 30.
TEMPOFLEX_WARM_UP = 600.0
TEMPOFLEX_LOCKOUT = 1800.0
# A remote start that ended by itself within this window around 10 minutes,
# while its own timer had longer to run, is taken for the TempoFlex's end.
TEMPOFLEX_END_WINDOW = (540.0, 660.0)

STORE_VERSION = 1
