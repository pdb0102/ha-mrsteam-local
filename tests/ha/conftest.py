"""Home Assistant pieces of the tests: the integration set up against the stand-in module."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from typing import Any
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mrsteam_local import const
from custom_components.mrsteam_local.const import CONF_MAY_START
from fake_module import FakeModule

from ..conftest import FAST, HOST, MAC, wait_for

DOMAIN = const.DOMAIN
TITLE = "Steam Shower"

STEAM = "switch.steam_shower"
AROMA = "switch.steam_shower_aroma"
CHROMA = "switch.steam_shower_chroma"
MINUTES = "number.steam_shower_minutes"
TEMPERATURE = "number.steam_shower_target_temperature"
MINUTES_LEFT = "sensor.steam_shower_minutes_left"
PHASE = "sensor.steam_shower_phase"
ROOM_TEMPERATURE = "sensor.steam_shower_room_temperature"
FIRMWARE = "sensor.steam_shower_firmware"
WATER = "binary_sensor.steam_shower_water"
AUTOFLUSH = "binary_sensor.steam_shower_autoflush_pending"
PROBLEM = "binary_sensor.steam_shower_problem"

ALL_ENTITIES = {
    STEAM,
    AROMA,
    CHROMA,
    MINUTES,
    TEMPERATURE,
    MINUTES_LEFT,
    PHASE,
    ROOM_TEMPERATURE,
    FIRMWARE,
    WATER,
    AUTOFLUSH,
    PROBLEM,
}

SetupSteam = Callable[..., Awaitable[MockConfigEntry]]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load the integration from custom_components/."""


@pytest.fixture(autouse=True)
def fast_timing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The library's short waits (see tests/conftest.py)."""
    monkeypatch.setattr(const, "TIMING", FAST)


@pytest.fixture(autouse=True)
async def unload_entries(hass: HomeAssistant) -> AsyncIterator[None]:
    """Unload what a test set up, so that no task or timer is left behind."""
    yield
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state in (ConfigEntryState.LOADED, ConfigEntryState.SETUP_RETRY):
            await hass.config_entries.async_unload(entry.entry_id)
    for flow in hass.config_entries.flow.async_progress():
        hass.config_entries.flow.async_abort(flow["flow_id"])
    for flow in hass.config_entries.options.async_progress():
        hass.config_entries.options.async_abort(flow["flow_id"])
    await hass.async_block_till_done()


@pytest.fixture
def entity_registry_enabled_by_default() -> Iterator[None]:
    """Also create the entities that are switched off by default."""
    with patch(
        "homeassistant.helpers.entity.Entity.entity_registry_enabled_default",
        return_value=True,
    ):
        yield


def make_entry(
    port: int,
    *,
    options: dict[str, Any] | None = None,
    title: str = TITLE,
    mac: str = MAC,
    host: str = HOST,
) -> MockConfigEntry:
    """A config entry as the config flow stores it."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=title,
        unique_id=mac,
        data={CONF_HOST: host, CONF_PORT: port},
        options=options or {},
    )


MAY_START = {CONF_MAY_START: True}


@pytest.fixture
def setup_steam(hass: HomeAssistant, fake: FakeModule) -> SetupSteam:
    """Set the integration up against the stand-in module."""

    async def _setup(
        *, options: dict[str, Any] | None = None, module: FakeModule | None = None
    ) -> MockConfigEntry:
        entry = make_entry((module or fake).port, options=options)
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        return entry

    return _setup


def state(hass: HomeAssistant, entity_id: str) -> str:
    """The state of an entity."""
    found = hass.states.get(entity_id)
    assert found is not None, f"no {entity_id}"
    return found.state


async def wait_state(hass: HomeAssistant, entity_id: str, value: str, timeout: float = 4) -> None:
    """Wait until the entity shows this state."""
    await wait_for(
        lambda: (s := hass.states.get(entity_id)) is not None and s.state == value,
        timeout,
        what=f"{entity_id} = {value} (is {getattr(hass.states.get(entity_id), 'state', None)})",
    )


def registry_ids(hass: HomeAssistant) -> set[str]:
    """The integration's entity ids in the registry."""
    return {e.entity_id for e in er.async_get(hass).entities.values() if e.platform == DOMAIN}
