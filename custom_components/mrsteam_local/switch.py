"""The steam switch, and the aroma and chroma requests."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import MrSteamConfigEntry, MrSteamCoordinator
from .entity import MrSteamEntity
from .intouch2 import layout

# 0: Home Assistant does not hold a second command back behind the first (it
# would then go out after the fact). The coordinator and the client decide at
# once: a second on during a start is ignored, an off waits for the start,
# anything else meanwhile fails (DESIGN section 6).
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MrSteamConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the switches."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            SteamSwitch(coordinator),
            RequestSwitch(coordinator, "aroma", layout.AROMA),
            RequestSwitch(coordinator, "chroma", layout.CHROMA),
        ]
    )


class SteamSwitch(MrSteamEntity, SwitchEntity):
    """Steam on and off.

    On only when "may start" is on (options); off always works. A start
    writes on, then the next session's minutes and temperature.
    """

    _attr_name = None  # the device's own name: switch.steam_shower

    def __init__(self, coordinator: MrSteamCoordinator) -> None:
        """Steam switch of the device."""
        super().__init__(coordinator, "steam")

    @property
    def is_on(self) -> bool:
        """Steam is running."""
        return self.coordinator.data.steam_on

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Start a session, if Home Assistant may."""
        await self.coordinator.async_turn_on()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Stop the session."""
        await self.coordinator.async_turn_off()


class RequestSwitch(MrSteamEntity, SwitchEntity):
    """The aroma or chroma request. Available only while the steam is on."""

    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: MrSteamCoordinator, key: str, address: int) -> None:
        """One of the two requests."""
        super().__init__(coordinator, key)
        self._attr_translation_key = key
        self._address = address

    @property
    def available(self) -> bool:
        """Only while the steam is on, as on the wall control."""
        return super().available and self.coordinator.data.steam_on

    @property
    def is_on(self) -> bool:
        """The request is set."""
        status = self.coordinator.data
        return bool(status.aroma if self._address == layout.AROMA else status.chroma)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Set the request."""
        await self.coordinator.async_set_request(self._address, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Clear the request."""
        await self.coordinator.async_set_request(self._address, False)
