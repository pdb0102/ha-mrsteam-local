"""What all entities of a steam shower share."""

from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import MrSteamCoordinator


class MrSteamEntity(CoordinatorEntity[MrSteamCoordinator]):
    """One value of the steam shower. Available while the module answers."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: MrSteamCoordinator, key: str) -> None:
        """Tie the entity to the device."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.mac}_{key}"
        status = coordinator.data
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.mac)},
            connections={(CONNECTION_NETWORK_MAC, coordinator.mac)},
            manufacturer=MANUFACTURER,
            model=status.model,
            sw_version=status.software,
            name=coordinator.config_entry.title,
        )

    @property
    def available(self) -> bool:
        """The module answers."""
        return self.coordinator.available
