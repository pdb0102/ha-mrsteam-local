"""Minutes left, phase, firmware."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import EntityCategory, UnitOfTime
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

    value: Callable[[Status], str | int]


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
    def native_value(self) -> str | int:
        """The value from the status."""
        return self.entity_description.value(self.coordinator.data)
