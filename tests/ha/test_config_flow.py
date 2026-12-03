"""Adding the steam shower (by host, by DHCP), and its options."""

from __future__ import annotations

from homeassistant.config_entries import SOURCE_DHCP, SOURCE_USER
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
import pytest

from custom_components.mrsteam_local import const
from custom_components.mrsteam_local.const import (
    CONF_MAX_MINUTES,
    CONF_MAX_TEMPERATURE,
    CONF_MAX_TEMPERATURE_RAW,
    CONF_MAY_START,
)
from fake_module import FakeModule

from ..conftest import HOST, MAC, spack_count
from .conftest import DOMAIN, SetupSteam, make_entry


def dhcp(ip: str = HOST, mac: str = "00005e005301") -> DhcpServiceInfo:
    """What Home Assistant's DHCP watcher hands over (simulated; nothing is broadcast)."""
    return DhcpServiceInfo(ip=ip, hostname="intouch2", macaddress=mac)


@pytest.fixture
def module_port(monkeypatch: pytest.MonkeyPatch, fake: FakeModule) -> int:
    """Discovery asks the module's fixed port: point it at the stand-in module."""
    monkeypatch.setattr(const, "DEFAULT_PORT", fake.port)
    return fake.port


async def test_by_host(hass: HomeAssistant, fake: FakeModule) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: f"{HOST}:{fake.port}"}
    )
    assert result["step_id"] == "name"
    assert result["description_placeholders"]["module_name"] == "Test Steamer"
    schema = result["data_schema"].schema
    default = next(key.default() for key in schema if key == CONF_NAME)
    assert default == "Test Steamer", "the module's own name is filled in"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NAME: "Steam Shower"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Steam Shower"
    assert result["data"] == {CONF_HOST: HOST, CONF_PORT: fake.port}
    entry = result["result"]
    assert entry.unique_id == MAC
    assert entry.options == {}
    await hass.async_block_till_done()
    assert hass.states.get("switch.steam_shower") is not None
    assert spack_count(fake) == 0


async def test_empty_name_takes_the_modules(hass: HomeAssistant, fake: FakeModule) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: f"{HOST}:{fake.port}"}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_NAME: " "})
    assert result["title"] == "Test Steamer"


@pytest.mark.parametrize(("typed", "error"), [("", "invalid_host"), ("   ", "invalid_host")])
async def test_bad_host(hass: HomeAssistant, typed: str, error: str) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: typed})
    assert result["errors"] == {"base": error}


async def test_nobody_answers(hass: HomeAssistant, unused_udp_port: int) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: f"{HOST}:{unused_udp_port}"}
    )
    assert result["errors"] == {"base": "cannot_connect"}


async def test_a_hot_tub_is_turned_away(hass: HomeAssistant, socket_enabled: None) -> None:
    tub = FakeModule(files=("inYJ_C21.xml", "inYJ_S21.xml"))
    await tub.start()
    try:
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: f"{HOST}:{tub.port}"}
        )
        assert result["errors"] == {"base": "not_mrsteam"}
    finally:
        await tub.stop()


async def test_already_configured_by_host(hass: HomeAssistant, fake: FakeModule) -> None:
    entry = make_entry(fake.port, host="localhost")
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: f"{HOST}:{fake.port}"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == HOST


# -- DHCP ------------------------------------------------------------------------------------


async def test_by_dhcp(hass: HomeAssistant, fake: FakeModule, module_port: int) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=dhcp()
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "name"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NAME: "Steam Shower"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Steam Shower"
    assert result["data"] == {CONF_HOST: HOST, CONF_PORT: module_port}
    assert result["result"].unique_id == MAC


async def test_dhcp_follows_a_new_address(
    hass: HomeAssistant, fake: FakeModule, module_port: int
) -> None:
    entry = make_entry(fake.port, host="127.0.0.2")
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=dhcp()
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == HOST


async def test_dhcp_hot_tub(
    hass: HomeAssistant, socket_enabled: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    tub = FakeModule(files=("inYJ_C21.xml", "inYJ_S21.xml"))
    await tub.start()
    monkeypatch.setattr(const, "DEFAULT_PORT", tub.port)
    try:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_DHCP}, data=dhcp()
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "not_mrsteam"
    finally:
        await tub.stop()


async def test_dhcp_mac_differs(hass: HomeAssistant, fake: FakeModule, module_port: int) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=dhcp(mac="00005e005302")
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"


async def test_dhcp_nobody_answers(
    hass: HomeAssistant, unused_udp_port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(const, "DEFAULT_PORT", unused_udp_port)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=dhcp()
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


def test_manifest_matches_the_dhcp_host_name() -> None:
    import json
    from pathlib import Path

    manifest = json.loads(
        (Path(const.__file__).parent / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["dhcp"] == [{"hostname": "intouch2*"}]


# -- options --------------------------------------------------------------------------------------


async def test_options_defaults_in_celsius(hass: HomeAssistant, setup_steam: SetupSteam) -> None:
    entry = await setup_steam()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    defaults = {key.schema: key.default() for key in result["data_schema"].schema}
    assert defaults == {CONF_MAX_MINUTES: 15, CONF_MAX_TEMPERATURE: 43.3, CONF_MAY_START: False}
    placeholders = result["description_placeholders"]
    assert placeholders["unit_max_minutes"] == "60"
    assert placeholders["unit_max_temperature"] == "48.9 °C"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_MAX_MINUTES: 20, CONF_MAX_TEMPERATURE: 45.0, CONF_MAY_START: True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # 45.0 °C is raw 810 (113 °F), stored raw
    assert entry.options == {
        CONF_MAX_MINUTES: 20,
        CONF_MAX_TEMPERATURE_RAW: 810,
        CONF_MAY_START: True,
    }
    await hass.async_block_till_done()
    limits = entry.runtime_data.client.limits()
    assert (limits.minutes_max, limits.temperature_max) == (20, 810)


async def test_options_in_fahrenheit(hass: HomeAssistant, setup_steam: SetupSteam) -> None:
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry = await setup_steam()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    defaults = {key.schema: key.default() for key in result["data_schema"].schema}
    assert defaults[CONF_MAX_TEMPERATURE] == 110
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_MAX_MINUTES: 15, CONF_MAX_TEMPERATURE: 115, CONF_MAY_START: False}
    )
    assert entry.options[CONF_MAX_TEMPERATURE_RAW] == 830


@pytest.mark.parametrize(
    ("minutes", "temperature"), [(61, 43.3), (1, 43.3), (15, 49.0), (15, 26.0)]
)
async def test_options_outside_the_units_limits(
    hass: HomeAssistant, setup_steam: SetupSteam, minutes: int, temperature: float
) -> None:
    entry = await setup_steam()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"],
            {CONF_MAX_MINUTES: minutes, CONF_MAX_TEMPERATURE: temperature, CONF_MAY_START: True},
        )
    assert entry.options == {}


async def test_options_need_the_unit(hass: HomeAssistant, unused_udp_port: int) -> None:
    entry = make_entry(unused_udp_port)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_connected"
