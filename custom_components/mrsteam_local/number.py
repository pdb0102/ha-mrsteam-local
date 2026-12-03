"""Session minutes and target temperature.

While the steam is off they hold the values for the next session (kept by
this integration across restarts; the unit itself puts back 20 minutes and
43.3 °C at every off). While it is on they show and change the unit's live
values, also while "may start" is off. They never go above the ceilings set
in the options, nor above the hard caps.

The target temperature's own unit follows Home Assistant's unit system, so
nothing is converted twice: °C in 0.5 ° steps (raw = round(°C x 18); any value
to one decimal is taken from a service call), or °F in 1 ° steps (raw = (°F -
32) x 10). The coordinator and the client check the raw value.
"""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import UnitOfTemperature, UnitOfTime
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
    """Add the two numbers."""
    coordinator = entry.runtime_data
    async_add_entities([MinutesNumber(coordinator), TemperatureNumber(coordinator)])


class MinutesNumber(MrSteamEntity, NumberEntity):
    """Session minutes, 2 to the ceiling."""

    _attr_translation_key = "minutes"
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_native_min_value = layout.MIN_MINUTES
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: MrSteamCoordinator) -> None:
        """Minutes of the device."""
        super().__init__(coordinator, "minutes")

    @property
    def native_max_value(self) -> float:
        """The minutes ceiling in force."""
        return max(layout.MIN_MINUTES, self.coordinator.minutes_max)

    @property
    def native_value(self) -> float:
        """Live while on, the next session's while off."""
        status = self.coordinator.data
        return status.minutes if status.steam_on else self.coordinator.next_minutes

    async def async_set_native_value(self, value: float) -> None:
        """Change the session, or the next one."""
        await self.coordinator.async_set_minutes(round(value))


class TemperatureNumber(MrSteamEntity, NumberEntity):
    """Target temperature, in the unit of Home Assistant's unit system."""

    _attr_translation_key = "target_temperature"
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: MrSteamCoordinator) -> None:
        """Target temperature of the device."""
        super().__init__(coordinator, "target_temperature")

    @property
    def _celsius(self) -> bool:
        return self.coordinator.hass.config.units.temperature_unit == UnitOfTemperature.CELSIUS

    @property
    def native_unit_of_measurement(self) -> str:
        """°C or °F, as Home Assistant's unit system."""
        return UnitOfTemperature.CELSIUS if self._celsius else UnitOfTemperature.FAHRENHEIT

    @property
    def native_step(self) -> float:
        """0.5 °C or 1 °F."""
        return 0.5 if self._celsius else 1

    @property
    def native_min_value(self) -> float:
        """The unit's lowest temperature (rounded up, so that it stays inside)."""
        raw = self.coordinator.temperature_min
        if self._celsius:
            return -(-raw * 100 // 18) / 100
        return layout.raw_to_fahrenheit(raw)

    @property
    def native_max_value(self) -> float:
        """The temperature ceiling in force (rounded down, so that it stays inside)."""
        raw = max(self.coordinator.temperature_min, self.coordinator.temperature_max)
        if self._celsius:
            return raw * 100 // 18 / 100
        return layout.raw_to_fahrenheit(raw)

    @property
    def native_value(self) -> float:
        """Live while on, the next session's while off."""
        status = self.coordinator.data
        raw = status.target_temperature if status.steam_on else self.coordinator.next_temperature
        if self._celsius:
            return round(layout.raw_to_celsius(raw), 1)
        return layout.raw_to_fahrenheit(raw)

    async def async_set_native_value(self, value: float) -> None:
        """Change the session, or the next one: °C to the nearest raw value, or whole °F."""
        if self._celsius:
            raw = layout.celsius_to_raw(value)
        else:
            raw = layout.fahrenheit_to_raw(round(value))
        await self.coordinator.async_set_temperature(raw)
