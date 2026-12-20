"""Temperature sensors for Dynalite panels (home-only spike)."""

import re
from typing import override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .bridge import DynaliteBridge, DynaliteConfigEntry
from .const import CONF_TEMPERATURE_PANELS, DOMAIN, LOGGER
from .temperature import PANEL_DEVICE_CODE, TemperatureManager

# Area temperature sensors were removed; their entities and own devices are dropped.
_AREA_TEMPERATURE_ID = re.compile(r"dynalite_area_\d+_temperature")


def configured_temperature_panels(entry: DynaliteConfigEntry) -> list[int]:
    """Return the panel boxes to read their own temperature from."""
    return sorted({int(box) for box in entry.options.get(CONF_TEMPERATURE_PANELS, [])})


@callback
def async_remove_area_temperature_sensors(
    hass: HomeAssistant, entry: DynaliteConfigEntry
) -> None:
    """Remove registry leftovers of the former per-area temperature sensors."""
    ent_reg = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        if entity.domain == Platform.SENSOR and _AREA_TEMPERATURE_ID.fullmatch(
            entity.unique_id
        ):
            ent_reg.async_remove(entity.entity_id)
    dev_reg = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
        if device.identifiers and all(
            domain == DOMAIN and _AREA_TEMPERATURE_ID.fullmatch(ident)
            for domain, ident in device.identifiers
        ):
            dev_reg.async_remove_device(device.id)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: DynaliteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up temperature sensors for the configured panels."""
    async_remove_area_temperature_sensors(hass, config_entry)
    bridge = config_entry.runtime_data
    manager = TemperatureManager(
        hass, bridge, configured_temperature_panels(config_entry)
    )
    panel_entities: dict[int, DynalitePanelTemperatureSensor] = {}

    @callback
    def add_panels(panels: list[int]) -> None:
        new = [
            DynalitePanelTemperatureSensor(bridge, manager, box)
            for box in panels
            if box not in panel_entities
        ]
        for entity in new:
            panel_entities[entity.box] = entity
        if new:
            async_add_entities(new)

    async def remove_entity(hass: HomeAssistant, entity: SensorEntity) -> None:
        ent_reg = er.async_get(hass)
        if entity.entity_id and ent_reg.async_get(entity.entity_id):
            ent_reg.async_remove(entity.entity_id)
        else:
            await entity.async_remove()

    async def options_updated(hass: HomeAssistant, entry: DynaliteConfigEntry) -> None:
        panels = configured_temperature_panels(entry)
        if panels == manager.panels:
            return
        LOGGER.debug("Temperature panels %s", panels)
        manager.async_set_panels(panels)
        for box in [box for box in panel_entities if box not in panels]:
            await remove_entity(hass, panel_entities.pop(box))
        add_panels(panels)

    add_panels(manager.panels)
    manager.async_start()
    config_entry.async_on_unload(manager.async_stop)
    config_entry.async_on_unload(config_entry.add_update_listener(options_updated))


class DynalitePanelTemperatureSensor(SensorEntity):
    """Temperature measured by one Dynalite wall panel, read by its box number."""

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_suggested_display_precision = 1
    _attr_should_poll = False

    def __init__(
        self, bridge: DynaliteBridge, manager: TemperatureManager, box: int
    ) -> None:
        """Initialize the sensor."""
        self._bridge = bridge
        self._manager = manager
        self.box = box
        device_id = f"dynalite_device_{PANEL_DEVICE_CODE:02x}_{box}"
        self._attr_unique_id = f"{device_id}_temperature"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            manufacturer="Dynalite",
            name=f"Panel {box}",
        )
        self._attr_extra_state_attributes = {
            "box": box,
            "device_code": PANEL_DEVICE_CODE,
        }

    @property
    @override
    def native_value(self) -> float | None:
        """Return the latest reading from the panel."""
        return self._manager.panel_values.get(self.box)

    @property
    @override
    def available(self) -> bool:
        """Available while the gateway connection is up."""
        return bool(self._bridge.dynalite_devices.connected)

    @override
    async def async_added_to_hass(self) -> None:
        """Register for panel replies and connection changes."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._manager.async_add_panel_listener(self.box, self.async_write_ha_state)
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                self._bridge.update_signal(),
                self.async_write_ha_state,
            )
        )
