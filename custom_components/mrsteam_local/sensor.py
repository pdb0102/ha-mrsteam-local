"""Minutes left, phase, room temperature, firmware."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import MrSteamConfigEntry, MrSteamCoordinator
from .entity import MrSteamEntity
from .intouch2 import layout
from .intouch2.layout import Status

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class MrSteamSensorDescription(SensorEntityDescription):
    """A sensor and how to read it from the status."""

    value: Callable[[Status], str | int | float | None]


SENSORS: tuple[MrSteamSensorDescription, ...] = (
    MrSteamSensorDescription(
        key="minutes_left",
        translation_key="minutes_left",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        value=lambda status: status.minutes_left,
    ),
    MrSteamSensorDescription(
        key="phase",
        translation_key="phase",
        device_class=SensorDeviceClass.ENUM,
        options=list(layout.PHASES),
        value=lambda status: status.phase,
    ),
    MrSteamSensorDescription(
        # The wall control's own reading. The unit has one only during a
        # session, once someone has pressed a button at the control. It can
        # keep that reading after the off, so the client gives one only while
        # the steam is on and the reading has changed (DESIGN section 6):
        # unknown the rest of the time.
        key="room_temperature",
        translation_key="room_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
        suggested_display_precision=1,
        value=lambda status: (
            None
            if status.room_temperature is None
            else round(layout.raw_to_fahrenheit(status.room_temperature), 1)
        ),
    ),
    MrSteamSensorDescription(
        key="firmware",
        translation_key="firmware",
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda status: status.firmware,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MrSteamConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors."""
    coordinator = entry.runtime_data
    async_add_entities(MrSteamSensor(coordinator, description) for description in SENSORS)


class MrSteamSensor(MrSteamEntity, SensorEntity):
    """One sensor of the steam shower."""

    entity_description: MrSteamSensorDescription

    def __init__(
        self, coordinator: MrSteamCoordinator, description: MrSteamSensorDescription
    ) -> None:
        """Sensor from its description."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> str | int | float | None:
        """The value from the status; None when it is not known."""
        return self.entity_description.value(self.coordinator.data)
