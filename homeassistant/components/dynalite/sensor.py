"""Temperature sensors for Dynalite areas and panels (home-only spike)."""

from datetime import timedelta
from typing import Any, override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import CONF_NAME, CONF_ROOM, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .bridge import DynaliteBridge, DynaliteConfigEntry
from .const import (
    CONF_AREA,
    CONF_TEMPERATURE_AREAS,
    CONF_TEMPERATURE_AVERAGE_MINUTES,
    CONF_TEMPERATURE_NO_POLL,
    CONF_TEMPERATURE_PANELS,
    CONF_TEMPLATE,
    CONF_TIME_COVER,
    DEFAULT_TEMPERATURE_AVERAGE_MINUTES,
    DOMAIN,
    LOGGER,
)
from .temperature import PANEL_DEVICE_CODE, TemperatureManager


def configured_temperature_areas(entry: DynaliteConfigEntry) -> list[int]:
    """Return the areas the user marked as having a temperature sensor."""
    return sorted({int(area) for area in entry.options.get(CONF_TEMPERATURE_AREAS, [])})


def configured_temperature_panels(entry: DynaliteConfigEntry) -> list[int]:
    """Return the panel boxes to read their own temperature from."""
    return sorted({int(box) for box in entry.options.get(CONF_TEMPERATURE_PANELS, [])})


def average_window(entry: DynaliteConfigEntry) -> timedelta:
    """Return the averaging window (0 = latest reading wins)."""
    return timedelta(
        minutes=int(
            entry.options.get(
                CONF_TEMPERATURE_AVERAGE_MINUTES, DEFAULT_TEMPERATURE_AVERAGE_MINUTES
            )
        )
    )


def broadcast_only_areas(entry: DynaliteConfigEntry) -> list[int]:
    """Return the temperature areas that must not be polled."""
    return sorted(
        {int(area) for area in entry.options.get(CONF_TEMPERATURE_NO_POLL, [])}
    )


def area_device_info(entry: DynaliteConfigEntry, area: int) -> DeviceInfo:
    """Attach to the area's existing HA device if the area has one.

    The integration only creates area-level devices for the room and
    time_cover templates (all other devices are per channel or per preset).
    Otherwise create a small device for the area.
    """
    area_conf = (entry.data.get(CONF_AREA) or {}).get(str(area)) or {}
    suffixes: dict[str | None, str] = {
        CONF_ROOM: "room_switch",
        CONF_TIME_COVER: "time_cover",
    }
    suffix = suffixes.get(area_conf.get(CONF_TEMPLATE), "temperature")
    # Same manufacturer/name the room/cover entity gives that device (the
    # library names multi-devices after the area), so whichever entity
    # registers first, the device ends up the same.
    return DeviceInfo(
        identifiers={(DOMAIN, f"dynalite_area_{area}_{suffix}")},
        manufacturer="Dynalite",
        name=area_conf.get(CONF_NAME, f"Area {area}"),
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: DynaliteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up temperature sensors for the configured areas."""
    bridge = config_entry.runtime_data
    manager = TemperatureManager(
        hass,
        bridge,
        configured_temperature_areas(config_entry),
        broadcast_only_areas(config_entry),
        average_window(config_entry),
        configured_temperature_panels(config_entry),
    )
    entities: dict[int, DynaliteTemperatureSensor] = {}
    panel_entities: dict[int, DynalitePanelTemperatureSensor] = {}

    @callback
    def add_areas(areas: list[int]) -> None:
        new = [
            DynaliteTemperatureSensor(
                bridge, manager, area, area_device_info(config_entry, area)
            )
            for area in areas
            if area not in entities
        ]
        for entity in new:
            entities[entity.area] = entity
        if new:
            async_add_entities(new)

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
        areas = configured_temperature_areas(entry)
        no_poll = broadcast_only_areas(entry)
        polled = [area for area in areas if area not in no_poll]
        panels = configured_temperature_panels(entry)
        if (window := average_window(entry)) != manager.average_window:
            LOGGER.debug("Temperature averaging window %s", window)
            manager.async_set_average_window(window)
        if panels != manager.panels:
            LOGGER.debug("Temperature panels %s", panels)
            manager.async_set_panels(panels)
            for box in [box for box in panel_entities if box not in panels]:
                await remove_entity(hass, panel_entities.pop(box))
            add_panels(panels)
        if areas == manager.areas and polled == manager.polled_areas:
            return
        LOGGER.debug("Temperature areas %s, polled %s", areas, polled)
        manager.async_set_areas(areas, no_poll)
        for area in [area for area in entities if area not in areas]:
            await remove_entity(hass, entities.pop(area))
        add_areas(areas)

    add_areas(manager.areas)
    add_panels(manager.panels)
    manager.async_start()
    config_entry.async_on_unload(manager.async_stop)
    config_entry.async_on_unload(config_entry.add_update_listener(options_updated))


class DynaliteTemperatureSensor(SensorEntity):
    """Room temperature reported by the panel(s) in a Dynalite area.

    Several panels can share an area and their reports can't be told apart,
    so this shows the latest report from any of them.
    """

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_suggested_display_precision = 1
    _attr_should_poll = False

    def __init__(
        self,
        bridge: DynaliteBridge,
        manager: TemperatureManager,
        area: int,
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the sensor."""
        self._bridge = bridge
        self._manager = manager
        self.area = area
        self._attr_unique_id = f"dynalite_area_{area}_temperature"
        self._attr_device_info = device_info

    @property
    @override
    def native_value(self) -> float | None:
        """Return the mean of the readings in the window (or the latest)."""
        return self._manager.values.get(self.area)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose how many readings are in the averaging window."""
        return {"samples": self._manager.samples.get(self.area, 0)}

    @property
    @override
    def available(self) -> bool:
        """Available while the gateway connection is up."""
        return bool(self._bridge.dynalite_devices.connected)

    @override
    async def async_added_to_hass(self) -> None:
        """Register for temperature reports and connection changes."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._manager.async_add_listener(self.area, self.async_write_ha_state)
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                self._bridge.update_signal(),
                self.async_write_ha_state,
            )
        )


class DynalitePanelTemperatureSensor(SensorEntity):
    """Temperature measured by one Dynalite wall panel, read by its box number.

    Unlike the area sensor this is one physical panel, so the latest reply
    is shown as is (no averaging).
    """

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
