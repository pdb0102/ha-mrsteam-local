"""Adding a steam shower, and its options.

Steps:

* user: the host (a name or address; "host:port" for an unusual port). The
  module is asked who it is (HELLO, ping, SFILE); its MAC becomes the unique id.
* dhcp: Home Assistant saw a DHCP client named ``intouch2*``. The same
  questions are asked at the address it got.
* name: both ways end here. The module's own name is filled in; the name
  given becomes the device name and the title.

A module whose structure files are not a Mr. Steam pack (an in.touch2 hot tub)
is turned away.

Options: the most minutes and the highest temperature Home Assistant may set
(capped by the unit's own limits and by the hard caps, 60 minutes and 115 °F
= 46.1 °C), and whether Home Assistant may start the steam at all (off at
install). The temperature is typed in the owner's unit, °C with one decimal or
whole °F, rounded to the nearest raw value, and stored raw. When the unit's own
limits make no sense, the page offers nothing.

A known module found at a new address (DHCP, or the dialog run again) gets its
entry's address updated; the entry's update listener then reloads it, which
turns off a session this Home Assistant started (``__init__.py``).
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT, UnitOfTemperature
from homeassistant.core import callback
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
import probatio
from yarl import URL

from . import const
from .const import (
    CONF_MAX_MINUTES,
    CONF_MAX_TEMPERATURE,
    CONF_MAX_TEMPERATURE_RAW,
    CONF_MAY_START,
    DEFAULT_MAX_MINUTES,
    DEFAULT_MAX_TEMPERATURE_RAW,
    DEFAULT_MAY_START,
    DOMAIN,
    LOGGER,
)
from .coordinator import MrSteamConfigEntry, MrSteamCoordinator
from .intouch2 import layout
from .intouch2.client import ConnectError, ModuleInfo, probe


def split_host(text: str, port: int) -> tuple[str, int]:
    """Take host and port out of what the user typed."""
    text = text.strip()
    if not text:
        raise ValueError("no host")
    url = URL(f"udp://{text}" if "://" not in text else text)
    if not url.host:
        raise ValueError("no host")
    return url.host, url.explicit_port or port


def shown(raw: int, celsius: bool) -> float:
    """A raw temperature as the options page shows it: °C to one decimal, or °F."""
    return round(layout.raw_to_celsius(raw), 1) if celsius else layout.raw_to_fahrenheit(raw)


def from_shown(value: float, celsius: bool) -> int:
    """What was typed on the options page → raw, to the nearest (°C) or whole °F."""
    if celsius:
        return layout.celsius_to_raw(value)
    return layout.fahrenheit_to_raw(round(value))


def lowest_shown(raw: int, celsius: bool) -> float:
    """The lowest value to offer that stays at or above ``raw`` once converted back."""
    if celsius:
        return -(-raw * 10 // 18) / 10
    return float(32 - (-raw // 10))


def highest_shown(raw: int, celsius: bool) -> float:
    """The highest value to offer that stays at or below ``raw`` once converted back."""
    if celsius:
        return raw * 10 // 18 / 10
    return float(32 + raw // 10)


class MrSteamConfigFlow(ConfigFlow, domain=DOMAIN):
    """The dialogs of Mr. Steam (local)."""

    VERSION = 1

    def __init__(self) -> None:
        """Nothing is known yet."""
        self._host = ""
        self._port = const.DEFAULT_PORT
        self._module: ModuleInfo | None = None

    async def _probe(self, host: str, port: int) -> tuple[ModuleInfo | None, str | None]:
        """Ask who answers; returns (module, error key)."""
        try:
            module = await probe(host, port, timing=const.TIMING)
        except ConnectError as err:
            LOGGER.debug("No steam shower at %s: %s", host, err)
            return None, "cannot_connect"
        if not module.is_mrsteam:
            return module, "not_mrsteam"
        return module, None

    # -- set up by hand --------------------------------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the host."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                host, port = split_host(user_input[CONF_HOST], const.DEFAULT_PORT)
            except ValueError:
                errors["base"] = "invalid_host"
            else:
                module, error = await self._probe(host, port)
                if error is None and module is not None:
                    await self.async_set_unique_id(module.mac)
                    # The entry's update listener reloads it (see the module text).
                    self._abort_if_unique_id_configured(
                        updates={CONF_HOST: host, CONF_PORT: port}, reload_on_update=False
                    )
                    self._host, self._port, self._module = host, port, module
                    return await self.async_step_name()
                errors["base"] = error or "cannot_connect"

        schema = probatio.Schema({probatio.Required(CONF_HOST): str})
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or {}),
            errors=errors,
        )

    # -- found on the network -----------------------------------------------------------------

    async def async_step_dhcp(self, discovery_info: DhcpServiceInfo) -> ConfigFlowResult:
        """A DHCP client named intouch2* appeared."""
        mac = format_mac(discovery_info.macaddress)
        await self.async_set_unique_id(mac)
        # The entry's update listener reloads it (see the module text).
        self._abort_if_unique_id_configured(
            updates={CONF_HOST: discovery_info.ip}, reload_on_update=False
        )
        module, error = await self._probe(discovery_info.ip, const.DEFAULT_PORT)
        if error is not None or module is None:
            return self.async_abort(reason=error or "cannot_connect")
        if module.mac != mac:
            return self.async_abort(reason="wrong_device")
        self._host, self._port, self._module = discovery_info.ip, const.DEFAULT_PORT, module
        self.context["title_placeholders"] = {"name": module.name}
        return await self.async_step_name()

    # -- both ways end here --------------------------------------------------------------------

    async def async_step_name(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the device's name, the module's own filled in."""
        if self._module is None:
            return self.async_abort(reason="cannot_connect")
        module_name = self._module.name.strip() or "Steam shower"
        if user_input is not None:
            name = user_input[CONF_NAME].strip() or module_name
            return self.async_create_entry(
                title=name, data={CONF_HOST: self._host, CONF_PORT: self._port}
            )
        schema = probatio.Schema({probatio.Required(CONF_NAME, default=module_name): str})
        return self.async_show_form(
            step_id="name",
            data_schema=schema,
            description_placeholders={
                "module_name": module_name,
                "host": self._host,
                "files": ", ".join(self._module.files),
            },
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: MrSteamConfigEntry) -> OptionsFlow:
        """The options page."""
        return MrSteamOptionsFlow()


class MrSteamOptionsFlow(OptionsFlow):
    """Ceilings and "may start"."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """One page."""
        entry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_connected")
        coordinator: MrSteamCoordinator = entry.runtime_data
        client = coordinator.client
        if not client.status_known or client.snapshot().unit_max_temperature is None:
            return self.async_abort(reason="not_connected")
        unit = client.unit_limits()  # None where it makes no sense
        if (
            unit.minutes_max is None
            or unit.temperature_min is None
            or unit.temperature_max is None
            or unit.minutes_max < layout.MIN_MINUTES
            or unit.temperature_min > layout.HARD_MAX_TEMPERATURE
        ):
            return self.async_abort(reason="unit_limits_invalid")
        # What may be offered: the unit's own range, never above the hard caps.
        top_minutes = min(unit.minutes_max, layout.HARD_MAX_MINUTES)
        bottom_raw = unit.temperature_min
        top_raw = min(unit.temperature_max, layout.HARD_MAX_TEMPERATURE)
        celsius = self.hass.config.units.temperature_unit == UnitOfTemperature.CELSIUS
        unit_symbol = UnitOfTemperature.CELSIUS if celsius else UnitOfTemperature.FAHRENHEIT
        options = entry.options
        current_raw = min(
            max(
                int(options.get(CONF_MAX_TEMPERATURE_RAW, DEFAULT_MAX_TEMPERATURE_RAW)), bottom_raw
            ),
            top_raw,
        )
        offered_min = lowest_shown(bottom_raw, celsius)
        offered_max = max(offered_min, highest_shown(top_raw, celsius))

        errors: dict[str, str] = {}
        if user_input is not None:
            minutes = round(float(user_input[CONF_MAX_MINUTES]))
            typed = float(user_input[CONF_MAX_TEMPERATURE])
            # A field left as it was keeps its exact value (110 °F is shown as
            # 43.3 °C, which would round to 779, not 780).
            raw = (
                current_raw if typed == shown(current_raw, celsius) else from_shown(typed, celsius)
            )
            if not layout.MIN_MINUTES <= minutes <= top_minutes:
                errors[CONF_MAX_MINUTES] = "minutes_out_of_range"
            elif not bottom_raw <= raw <= top_raw:  # the raw value, after rounding
                errors[CONF_MAX_TEMPERATURE] = "temperature_out_of_range"
            else:
                return self.async_create_entry(
                    data={
                        CONF_MAX_MINUTES: minutes,
                        CONF_MAX_TEMPERATURE_RAW: raw,
                        CONF_MAY_START: bool(user_input.get(CONF_MAY_START, False)),
                    }
                )

        current_minutes = min(int(options.get(CONF_MAX_MINUTES, DEFAULT_MAX_MINUTES)), top_minutes)
        current_shown = min(max(shown(current_raw, celsius), offered_min), offered_max)
        schema = probatio.Schema(
            {
                probatio.Required(CONF_MAX_MINUTES, default=current_minutes): NumberSelector(
                    NumberSelectorConfig(
                        min=layout.MIN_MINUTES,
                        max=top_minutes,
                        step=1,
                        unit_of_measurement="min",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                probatio.Required(CONF_MAX_TEMPERATURE, default=current_shown): NumberSelector(
                    NumberSelectorConfig(
                        min=offered_min,
                        max=offered_max,
                        step=0.1 if celsius else 1,
                        unit_of_measurement=unit_symbol,
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                probatio.Required(
                    CONF_MAY_START, default=bool(options.get(CONF_MAY_START, DEFAULT_MAY_START))
                ): BooleanSelector(),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "name": entry.title,
                "unit_max_minutes": str(unit.minutes_max),
                "unit_min_temperature": f"{shown(unit.temperature_min, celsius):g} {unit_symbol}",
                "unit_max_temperature": f"{shown(unit.temperature_max, celsius):g} {unit_symbol}",
            },
        )
