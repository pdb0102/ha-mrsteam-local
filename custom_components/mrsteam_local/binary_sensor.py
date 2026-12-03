"""Water in the generator, AutoFlush pending, problem."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import MrSteamConfigEntry, MrSteamCoordinator
from .entity import MrSteamEntity
from .intouch2.layout import Status

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class MrSteamBinaryDescription(BinarySensorEntityDescription):
    """A binary sensor and how to read it from the status."""

    value: Callable[[Status], bool]


BINARY_SENSORS: tuple[MrSteamBinaryDescription, ...] = (
    MrSteamBinaryDescription(
        key="water",
        translation_key="water",
        device_class=BinarySensorDeviceClass.MOISTURE,
        value=lambda status: status.water,
    ),
    MrSteamBinaryDescription(
        key="autoflush_pending",
        translation_key="autoflush_pending",
        value=lambda status: status.autoflush_pending,
    ),
    MrSteamBinaryDescription(
        key="problem",
        translation_key="problem",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value=lambda status: status.problem,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MrSteamConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the binary sensors."""
    coordinator = entry.runtime_data
    async_add_entities(MrSteamBinarySensor(coordinator, d) for d in BINARY_SENSORS)


class MrSteamBinarySensor(MrSteamEntity, BinarySensorEntity):
    """One binary sensor of the steam shower."""

    entity_description: MrSteamBinaryDescription

    def __init__(
        self, coordinator: MrSteamCoordinator, description: MrSteamBinaryDescription
    ) -> None:
        """Binary sensor from its description."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool:
        """The value from the status."""
        return self.entity_description.value(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """For the problem sensor: which error flags are set, by name."""
        if self.entity_description.key != "problem":
            return None
        status = self.coordinator.data
        return {"error_flags": f"0x{status.errors:04x}", "errors": status.error_names}
