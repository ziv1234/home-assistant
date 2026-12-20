"""Test Dynalite room temperature sensors (home-only spike)."""

from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

from dynalite_devices_lib.dynalite_devices import (
    NOTIFICATION_PACKET,
    DynaliteNotification,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components import dynalite
from homeassistant.components.dynalite.const import CONF_TEMPERATURE_AREAS
from homeassistant.components.dynalite.temperature import (
    MIN_REQUEST_GAP,
    TemperatureReport,
    checksum,
    decode_temperature,
    parse_area_list,
    request_temperature_packet,
)
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_UNIT_OF_MEASUREMENT,
    CONF_HOST,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er

HOST = "1.2.3.4"


def report(area: int, whole: int, hundredths: int, kind: int = 0x0C) -> list[int]:
    """Build a raw temperature report packet."""
    msg = [0x1C, area, kind, 0x4A, whole, hundredths, 0xFF]
    return [*msg, checksum(msg)]


@pytest.mark.parametrize(
    ("whole", "hundredths", "expected"),
    [
        (0x16, 50, 22.5),
        (0x00, 0, 0.0),
        (0x14, 5, 20.05),
        (0x82, 25, -2.25),  # bit 7 = negative
        (0x80, 50, -0.5),
        (0xFF, 99, -127.99),
    ],
)
def test_decode_room_temperature(whole: int, hundredths: int, expected: float) -> None:
    """Decode room temperature, including negatives."""
    assert decode_temperature(report(62, whole, hundredths)) == TemperatureReport(
        area=62, kind=0x0C, value=expected
    )


def test_decode_rejects_other_packets() -> None:
    """Setpoints decode as setpoints; junk and other opcodes are ignored."""
    setpoint = decode_temperature(report(1, 21, 0, kind=0x0D))
    assert setpoint is not None
    assert setpoint.kind == 0x0D
    bad_sum = report(1, 21, 0)
    bad_sum[7] ^= 1
    assert decode_temperature(bad_sum) is None
    assert decode_temperature(report(1, 21, 0, kind=0x00)) is None
    assert decode_temperature(report(1, 21, 0)[:7]) is None
    preset = [0x1C, 1, 0, 0x00, 0, 0, 0xFF]
    assert decode_temperature([*preset, checksum(preset)]) is None
    device_msg = [0x5C, 1, 0x0C, 0x4A, 21, 0, 0xFF]
    assert decode_temperature([*device_msg, checksum(device_msg)]) is None


def test_request_packet() -> None:
    """The request packet matches the bytes confirmed on the bus."""
    assert request_temperature_packet(69).raw_msg == [
        0x1C,
        69,
        0x0C,
        0x49,
        0x00,
        0x00,
        0xFF,
        (-(0x1C + 69 + 0x0C + 0x49 + 0xFF)) & 0xFF,
    ]


def test_parse_area_list() -> None:
    """Parse the options text."""
    assert parse_area_list("1, 62-66, 69,70") == [1, 62, 63, 64, 65, 66, 69, 70]
    assert parse_area_list("") == []
    for bad in ("x", "0", "256", "5-3"):
        with pytest.raises(ValueError):
            parse_area_list(bad)


async def setup_entry(
    hass: HomeAssistant, areas: list[int], data: dict | None = None
) -> tuple[MockConfigEntry, Mock, Mock]:
    """Set up an entry with a mocked library; return entry, devices, notify func."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: HOST, **(data or {})},
        options={CONF_TEMPERATURE_AREAS: areas},
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices"
    ) as mock_dyn_dev:
        devices = mock_dyn_dev.return_value
        devices.async_setup = AsyncMock(return_value=True)
        devices.connected = True
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    notify = mock_dyn_dev.call_args.kwargs["notification_func"]
    return entry, devices, notify


def send_packet(notify, packet: list[int]) -> None:
    """Feed a raw packet through the library's notification callback."""
    notify(DynaliteNotification(NOTIFICATION_PACKET, {NOTIFICATION_PACKET: packet}))


async def test_configured_area_creates_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A configured area gets a temperature sensor on its HA device."""
    await setup_entry(
        hass,
        [62, 69],
        {"area": {"62": {"name": "Office", "template": "room"}}},
    )
    state = hass.states.get("sensor.office_temperature")
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert state.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.TEMPERATURE
    assert state.attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfTemperature.CELSIUS
    assert state.attributes["state_class"] == SensorStateClass.MEASUREMENT
    assert hass.states.get("sensor.area_69_temperature") is not None

    entity = entity_registry.async_get("sensor.office_temperature")
    assert entity.unique_id == "dynalite_area_62_temperature"
    device = device_registry.async_get(entity.device_id)
    # shares the device of the room switch for that area
    assert (dynalite.DOMAIN, "dynalite_area_62_room_switch") in device.identifiers


async def test_unsolicited_report_updates_sensor(hass: HomeAssistant) -> None:
    """An unsolicited report updates the sensor at once; latest value wins."""
    _, _, notify = await setup_entry(hass, [1])
    send_packet(notify, report(1, 22, 50))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.area_1_temperature").state == "22.5"
    send_packet(notify, report(1, 0x81, 5))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.area_1_temperature").state == "-1.05"
    # setpoint reports for the same area are ignored
    send_packet(notify, report(1, 25, 0, kind=0x0D))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.area_1_temperature").state == "-1.05"


async def test_unconfigured_area_ignored(hass: HomeAssistant) -> None:
    """Reports for areas that are not configured create nothing."""
    _, _, notify = await setup_entry(hass, [1])
    send_packet(notify, report(63, 21, 0))
    await hass.async_block_till_done()
    assert hass.states.async_entity_ids("sensor") == ["sensor.area_1_temperature"]
    assert hass.states.get("sensor.area_1_temperature").state == STATE_UNKNOWN


async def test_no_areas_no_sensors(hass: HomeAssistant) -> None:
    """Without the option nothing is created or polled."""
    _, devices, notify = await setup_entry(hass, [])
    send_packet(notify, report(1, 21, 0))
    await hass.async_block_till_done()
    assert hass.states.async_entity_ids("sensor") == []
    devices._dynalite.write.assert_not_called()


async def test_polling_round_robin(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Polling sends the right packet, one area per interval, round-robin."""
    _, devices, _ = await setup_entry(hass, list(range(1, 41)))  # 40 areas
    write = devices._dynalite.write
    write.assert_not_called()

    sent: list[int] = []
    for _ in range(3):
        # 60 s / 40 areas = 1.5 s, clamped to the 3 s minimum gap
        freezer.tick(MIN_REQUEST_GAP / 2)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert write.call_count == len(sent)
        freezer.tick(MIN_REQUEST_GAP / 2)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert write.call_count == len(sent) + 1
        sent.append(write.call_args.args[0].raw_msg[1])
    assert sent == [1, 2, 3]
    assert write.call_args.args[0].raw_msg == request_temperature_packet(3).raw_msg


async def test_polling_interval_and_disconnect(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """With 2 areas each is polled every 60 s; nothing is sent while offline."""
    _, devices, _ = await setup_entry(hass, [69, 70])
    write = devices._dynalite.write
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert write.call_args.args[0].raw_msg == [0x1C, 69, 0x0C, 0x49, 0, 0, 0xFF, 0x4B]
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert write.call_args.args[0].raw_msg[1] == 70
    assert write.call_count == 2

    devices.connected = False
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert write.call_count == 2


async def test_options_flow_and_live_update(hass: HomeAssistant) -> None:
    """Areas are set through the options flow and applied without a restart."""
    entry, _, notify = await setup_entry(hass, [1])
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_TEMPERATURE_AREAS: "nope"}
    )
    assert result["errors"] == {CONF_TEMPERATURE_AREAS: "invalid_areas"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_TEMPERATURE_AREAS: "62-63, 69"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_TEMPERATURE_AREAS] == [62, 63, 69]
    assert sorted(hass.states.async_entity_ids("sensor")) == [
        "sensor.area_62_temperature",
        "sensor.area_63_temperature",
        "sensor.area_69_temperature",
    ]
    send_packet(notify, report(63, 23, 10))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.area_63_temperature").state == "23.1"


async def test_unload(hass: HomeAssistant) -> None:
    """Unloading stops reports from reaching the sensor."""
    entry, _, _ = await setup_entry(hass, [1])
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert hass.states.get("sensor.area_1_temperature").state == STATE_UNAVAILABLE
