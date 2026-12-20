"""Test Dynalite sensor."""

from unittest.mock import AsyncMock, Mock, patch

from pytest_homeassistant.common import (
    MockConfigEntry,
    mock_restore_cache,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import dynalite
from homeassistant.const import CONF_HOST, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from .common import create_entity_from_device, get_entry_id_from_hass

ENTITY_ID = "sensor.name"


async def test_sensor_setup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_temperature_device: Mock,
) -> None:
    """Test a successful setup."""
    await create_entity_from_device(hass, mock_temperature_device)
    await snapshot_platform(
        hass, entity_registry, snapshot, await get_entry_id_from_hass(hass)
    )


async def test_sensor_update(
    hass: HomeAssistant, mock_temperature_device: Mock
) -> None:
    """Test the sensor follows the device updates."""
    update_func = await create_entity_from_device(hass, mock_temperature_device)
    assert hass.states.get(ENTITY_ID).state == "21.5"
    mock_temperature_device.temperature = 22.25
    update_func(mock_temperature_device)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == "22.25"
    mock_temperature_device.available = False
    update_func(mock_temperature_device)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_sensor_unknown_until_first_reading(
    hass: HomeAssistant, mock_temperature_device: Mock
) -> None:
    """Test the last temperature is not restored after a restart."""
    mock_restore_cache(hass, [State(ENTITY_ID, "19.0")])
    mock_temperature_device.temperature = None
    update_func = await create_entity_from_device(hass, mock_temperature_device)
    mock_temperature_device.init_level.assert_not_called()
    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN
    mock_temperature_device.temperature = 20.5
    update_func(mock_temperature_device)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == "20.5"


async def test_temperature_config_reaches_library(hass: HomeAssistant) -> None:
    """Test the temperature section of the entry is passed to the library."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={
            CONF_HOST: "1.2.3.4",
            "temperature": {
                "device_code": 253,
                "state_type": 18,
                "panel": {"26": {"name": "Living room"}, "27": {}},
            },
        },
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices"
    ) as mock_dyn_dev:
        mock_dyn_dev.return_value.async_setup = AsyncMock(return_value=True)
        mock_dyn_dev.return_value.async_reset = AsyncMock()
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    mock_dyn_dev.return_value.configure.assert_called_once_with(
        {
            "host": "1.2.3.4",
            "temperature": {
                "device_code": 253,
                "state_type": 18,
                "panel": {"26": {"name": "Living room"}, "27": {}},
            },
        }
    )


async def test_temperature_panels_from_entry(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test panels in the entry become sensors, also after a change."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={
            CONF_HOST: "1.2.3.4",
            "temperature": {"panel": {"26": {"name": "Living room"}}},
        },
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert (
        entity_registry.async_get_entity_id(
            "sensor", dynalite.DOMAIN, "dynalite_device_fd_26_temperature"
        )
        == "sensor.living_room"
    )
    hass.config_entries.async_update_entry(
        entry,
        data={CONF_HOST: "1.2.3.4", "temperature": {"panel": ["26", "31"]}},
    )
    await hass.async_block_till_done()
    assert (
        entity_registry.async_get_entity_id(
            "sensor", dynalite.DOMAIN, "dynalite_device_fd_31_temperature"
        )
        == "sensor.panel_31"
    )
