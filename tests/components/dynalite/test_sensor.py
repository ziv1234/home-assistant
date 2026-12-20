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
from homeassistant.components.dynalite.const import (
    CONF_TEMPERATURE_AREAS,
    CONF_TEMPERATURE_AVERAGE_MINUTES,
    CONF_TEMPERATURE_NO_POLL,
)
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
from homeassistant.data_entry_flow import FlowResultType, InvalidData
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
    hass: HomeAssistant,
    areas: list[int],
    data: dict | None = None,
    no_poll: list[int] | None = None,
    average_minutes: int = 0,
) -> tuple[MockConfigEntry, Mock, Mock]:
    """Set up an entry with a mocked library; return entry, devices, notify func."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: HOST, **(data or {})},
        options={
            CONF_TEMPERATURE_AREAS: areas,
            CONF_TEMPERATURE_NO_POLL: no_poll or [],
            CONF_TEMPERATURE_AVERAGE_MINUTES: average_minutes,
        },
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices"
    ) as mock_dyn_dev:
        devices = mock_dyn_dev.return_value
        devices.async_setup = AsyncMock(return_value=True)
        devices.connected = True
        devices.write_packet = Mock()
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
    devices.write_packet.assert_not_called()


async def test_polling_round_robin(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Polling sends the right packet, one area per interval, round-robin."""
    _, devices, _ = await setup_entry(hass, list(range(1, 41)))  # 40 areas
    write = devices.write_packet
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
    write = devices.write_packet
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


async def tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    """Advance time and let timers run."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def polled(write: Mock) -> list[int]:
    """Areas requested so far, in order."""
    return [c.args[0].raw_msg[1] for c in write.call_args_list]


async def test_broadcast_only_area_not_polled(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A broadcast-only area gets no requests but still updates from reports."""
    _, devices, notify = await setup_entry(hass, [69, 70], no_poll=[70])
    write = devices.write_packet
    # one polled area: once per 60 s
    await tick(hass, freezer, 30)
    write.assert_not_called()
    await tick(hass, freezer, 30)
    await tick(hass, freezer, 60)
    assert polled(write) == [69, 69]

    send_packet(notify, report(70, 19, 75))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.area_70_temperature").state == "19.75"


async def test_all_areas_broadcast_only(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Sensors exist but nothing is sent when no area is polled."""
    _, devices, _ = await setup_entry(hass, [1, 62], no_poll=[1, 62])
    await tick(hass, freezer, 600)
    devices.write_packet.assert_not_called()
    assert len(hass.states.async_entity_ids("sensor")) == 2


async def test_interval_follows_polled_areas(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """The round-robin interval is recomputed live over polled areas only."""
    entry, devices, _ = await setup_entry(hass, [1])
    write = devices.write_packet

    hass.config_entries.async_update_entry(
        entry,
        options={CONF_TEMPERATURE_AREAS: [1, 2, 3, 4], CONF_TEMPERATURE_NO_POLL: []},
    )
    await hass.async_block_till_done()
    # 4 polled areas: every 15 s
    await tick(hass, freezer, 14)
    write.assert_not_called()
    await tick(hass, freezer, 1)
    await tick(hass, freezer, 15)
    assert polled(write) == [1, 2]

    hass.config_entries.async_update_entry(
        entry,
        options={
            CONF_TEMPERATURE_AREAS: [1, 2, 3, 4],
            CONF_TEMPERATURE_NO_POLL: [2, 3],
        },
    )
    await hass.async_block_till_done()
    write.reset_mock()
    # 2 polled areas (1 and 4): every 30 s, skipping the broadcast-only ones
    await tick(hass, freezer, 15)
    write.assert_not_called()
    await tick(hass, freezer, 15)
    await tick(hass, freezer, 30)
    assert polled(write) == [1, 4]

    hass.config_entries.async_update_entry(
        entry,
        options={
            CONF_TEMPERATURE_AREAS: list(range(1, 31)),
            CONF_TEMPERATURE_NO_POLL: [],
        },
    )
    await hass.async_block_till_done()
    write.reset_mock()
    # 30 areas: 60 / 30 = 2 s, clamped to the 3 s minimum gap
    await tick(hass, freezer, 2)
    write.assert_not_called()
    await tick(hass, freezer, 1)
    assert polled(write) == [1]

    hass.config_entries.async_update_entry(
        entry, options={CONF_TEMPERATURE_AREAS: [], CONF_TEMPERATURE_NO_POLL: []}
    )
    await hass.async_block_till_done()
    write.reset_mock()
    await tick(hass, freezer, 120)
    write.assert_not_called()
    assert hass.states.async_entity_ids("sensor") == []


@pytest.mark.parametrize(
    ("areas", "no_poll", "errors"),
    [
        pytest.param(
            "1, 62", "63", {CONF_TEMPERATURE_NO_POLL: "not_subset"}, id="not_subset"
        ),
        pytest.param(
            "1", "x", {CONF_TEMPERATURE_NO_POLL: "invalid_areas"}, id="bad_no_poll"
        ),
        pytest.param(
            "x", "1", {CONF_TEMPERATURE_AREAS: "invalid_areas"}, id="bad_areas"
        ),
    ],
)
async def test_options_flow_validation(
    hass: HomeAssistant, areas: str, no_poll: str, errors: dict[str, str]
) -> None:
    """Broadcast-only areas must parse and be a subset of the temperature areas."""
    entry, _, _ = await setup_entry(hass, [1])
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_TEMPERATURE_AREAS: areas, CONF_TEMPERATURE_NO_POLL: no_poll},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors


async def test_options_flow_saves_no_poll(hass: HomeAssistant) -> None:
    """A valid subset is stored; omitted fields fall back to their defaults."""
    entry, _, _ = await setup_entry(hass, [1])
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_TEMPERATURE_AREAS: "1, 62-66, 69, 70", CONF_TEMPERATURE_NO_POLL: "1, 62"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_TEMPERATURE_NO_POLL] == [1, 62]

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_TEMPERATURE_AREAS: "69, 70"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_TEMPERATURE_AREAS: [69, 70],
        CONF_TEMPERATURE_NO_POLL: [],
        CONF_TEMPERATURE_AVERAGE_MINUTES: 5,
    }


AREA_1 = "sensor.area_1_temperature"


async def test_average_within_window(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Readings from panels sharing an area are averaged over the window."""
    _, _, notify = await setup_entry(hass, [1], no_poll=[1], average_minutes=5)
    for whole, hundredths in ((21, 0), (22, 0), (22, 50)):
        send_packet(notify, report(1, whole, hundredths))
        freezer.tick(timedelta(seconds=40))
    await hass.async_block_till_done()
    state = hass.states.get(AREA_1)
    assert state.state == "21.83"  # (21 + 22 + 22.5) / 3, rounded to 2
    assert state.attributes["samples"] == 3


async def test_old_reading_expires(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Old readings drop out on arrival of a new one and on the timer."""
    _, _, notify = await setup_entry(hass, [1], no_poll=[1], average_minutes=5)
    send_packet(notify, report(1, 20, 0))
    await tick(hass, freezer, 4 * 60)
    send_packet(notify, report(1, 24, 0))
    await hass.async_block_till_done()
    assert hass.states.get(AREA_1).state == "22.0"

    # 20.0 is now over 5 min old: dropped when the next reading arrives
    await tick(hass, freezer, 90)
    assert hass.states.get(AREA_1).attributes["samples"] == 1
    send_packet(notify, report(1, 23, 0))
    await hass.async_block_till_done()
    state = hass.states.get(AREA_1)
    assert state.state == "23.5"
    assert state.attributes["samples"] == 2

    # nothing new: the timer expires the rest, the last value is kept
    await tick(hass, freezer, 6 * 60)
    state = hass.states.get(AREA_1)
    assert state.state == "23.5"
    assert state.attributes["samples"] == 0


async def test_zero_window_latest_wins(hass: HomeAssistant) -> None:
    """A window of 0 minutes shows the latest reading."""
    _, _, notify = await setup_entry(hass, [1], no_poll=[1], average_minutes=0)
    send_packet(notify, report(1, 20, 0))
    send_packet(notify, report(1, 24, 0))
    await hass.async_block_till_done()
    state = hass.states.get(AREA_1)
    assert state.state == "24.0"
    assert state.attributes["samples"] == 1


async def test_window_change_applies_live(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Switching from latest-wins to a window starts averaging new readings."""
    entry, _, notify = await setup_entry(hass, [1], no_poll=[1])
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_TEMPERATURE_AVERAGE_MINUTES: 5}
    )
    await hass.async_block_till_done()
    send_packet(notify, report(1, 20, 0))
    send_packet(notify, report(1, 21, 0))
    await hass.async_block_till_done()
    assert hass.states.get(AREA_1).state == "20.5"
    assert hass.states.get(AREA_1).attributes["samples"] == 2


async def test_options_flow_average_minutes(hass: HomeAssistant) -> None:
    """The window defaults to 5, is stored as an int and must be 0-60."""
    entry, _, _ = await setup_entry(hass, [1])
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_TEMPERATURE_AREAS: "1"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_TEMPERATURE_AVERAGE_MINUTES] == 5

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_TEMPERATURE_AREAS: "1", CONF_TEMPERATURE_AVERAGE_MINUTES: 2.5},
    )
    assert result["errors"] == {CONF_TEMPERATURE_AVERAGE_MINUTES: "invalid_minutes"}
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"],
            {CONF_TEMPERATURE_AREAS: "1", CONF_TEMPERATURE_AVERAGE_MINUTES: 61},
        )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_TEMPERATURE_AREAS: "1", CONF_TEMPERATURE_AVERAGE_MINUTES: 0.0},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_TEMPERATURE_AVERAGE_MINUTES] == 0
    assert isinstance(entry.options[CONF_TEMPERATURE_AVERAGE_MINUTES], int)
