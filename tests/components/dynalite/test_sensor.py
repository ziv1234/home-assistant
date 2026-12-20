"""Test Dynalite panel temperature sensors (home-only spike)."""

from datetime import timedelta
from itertools import pairwise
from unittest.mock import AsyncMock, Mock, patch

from dynalite_devices_lib.dynalite_devices import (
    NOTIFICATION_PACKET,
    DynaliteNotification,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components import dynalite
from homeassistant.components.dynalite.const import CONF_TEMPERATURE_PANELS
from homeassistant.components.dynalite.temperature import (
    MIN_REQUEST_GAP,
    PanelTemperatureReport,
    checksum,
    decode_panel_temperature,
    parse_box_list,
    request_panel_temperature_packet,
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

# Options of the removed per-area temperature sensors, as older entries hold them.
STALE_AREA_OPTIONS = {
    "temperature_areas": [1, 26, 62],
    "temperature_no_poll": [62],
    "temperature_average_minutes": 5,
}


def area_report(area: int, whole: int, hundredths: int) -> list[int]:
    """Build a raw logical area temperature report (no longer handled)."""
    msg = [0x1C, area, 0x0C, 0x4A, whole, hundredths, 0xFF]
    return [*msg, checksum(msg)]


def test_parse_box_list() -> None:
    """Parse the options text."""
    assert parse_box_list("1-6, 10-12,25") == [1, 2, 3, 4, 5, 6, 10, 11, 12, 25]
    assert parse_box_list("") == []
    for bad in ("x", "0", "256", "5-3"):
        with pytest.raises(ValueError):
            parse_box_list(bad)


async def setup_entry(
    hass: HomeAssistant,
    panels: list[int] | None = None,
    extra_options: dict | None = None,
    entry: MockConfigEntry | None = None,
) -> tuple[MockConfigEntry, Mock, Mock]:
    """Set up an entry with a mocked library; return entry, devices, notify func."""
    if entry is None:
        entry = MockConfigEntry(
            domain=dynalite.DOMAIN,
            data={CONF_HOST: HOST},
            options={**(extra_options or {}), CONF_TEMPERATURE_PANELS: panels or []},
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


async def tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    """Advance time and let timers run."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_no_panels_no_sensors(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Without the option nothing is created or polled."""
    _, devices, notify = await setup_entry(hass)
    send_packet(notify, panel_reply(1, 21, 0))
    await hass.async_block_till_done()
    await tick(hass, freezer, 600)
    assert hass.states.async_entity_ids("sensor") == []
    devices.write_packet.assert_not_called()


async def test_stale_area_options_ignored(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Old area options create no sensor and no area request; reports are ignored."""
    _, devices, notify = await setup_entry(
        hass, panels=[26], extra_options=STALE_AREA_OPTIONS
    )
    assert hass.states.async_entity_ids("sensor") == ["sensor.panel_26_temperature"]
    send_packet(notify, area_report(26, 19, 0))
    send_packet(notify, area_report(1, 19, 0))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.panel_26_temperature").state == STATE_UNKNOWN
    assert hass.states.async_entity_ids("sensor") == ["sensor.panel_26_temperature"]
    await tick(hass, freezer, 60)
    await tick(hass, freezer, 60)
    assert targets(devices.write_packet) == [26, 26]


async def test_stale_area_entities_removed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Registry leftovers of area sensors go; shared area devices stay."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: HOST},
        options={**STALE_AREA_OPTIONS, CONF_TEMPERATURE_PANELS: [26]},
    )
    entry.add_to_hass(hass)
    own_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(dynalite.DOMAIN, "dynalite_area_1_temperature")},
    )
    shared_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(dynalite.DOMAIN, "dynalite_area_62_room_switch")},
    )
    for area, device in ((1, own_device), (62, shared_device)):
        entity_registry.async_get_or_create(
            "sensor",
            dynalite.DOMAIN,
            f"dynalite_area_{area}_temperature",
            config_entry=entry,
            device_id=device.id,
        )
    await setup_entry(hass, entry=entry)
    assert [
        ent.unique_id
        for ent in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    ] == ["dynalite_device_fd_26_temperature"]
    assert device_registry.async_get(own_device.id) is None
    assert device_registry.async_get(shared_device.id) is not None


async def test_options_flow_drops_stale_area_options(hass: HomeAssistant) -> None:
    """An entry holding old area options still loads and saves the options flow."""
    entry, _, _ = await setup_entry(
        hass, panels=[1, 26], extra_options={**STALE_AREA_OPTIONS, "other": "kept"}
    )
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert [str(key) for key in result["data_schema"].schema] == [
        CONF_TEMPERATURE_PANELS
    ]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_TEMPERATURE_PANELS: "1, 26"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options == {"other": "kept", CONF_TEMPERATURE_PANELS: [1, 26]}
    assert sorted(hass.states.async_entity_ids("sensor")) == [
        "sensor.panel_1_temperature",
        "sensor.panel_26_temperature",
    ]


async def test_unload(hass: HomeAssistant) -> None:
    """Unloading makes the panel sensor unavailable."""
    entry, _, _ = await setup_entry(hass, panels=[26])
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert hass.states.get("sensor.panel_26_temperature").state == STATE_UNAVAILABLE


def panel_reply(
    box: int, whole: int, hundredths: int, device_code: int = 0xFD
) -> list[int]:
    """Build a raw panel physical-state temperature reply."""
    msg = [0x5C, device_code, box, 0xB8, 0x12, whole, hundredths]
    return [*msg, checksum(msg)]


def test_panel_request_packet() -> None:
    """The panel request matches the bytes verified live (box 26)."""
    assert request_panel_temperature_packet(26).raw_msg == [
        0x5C,
        0xFD,
        0x1A,
        0xB7,
        0x12,
        0x00,
        0x00,
        0xC4,
    ]


@pytest.mark.parametrize(
    ("whole", "hundredths", "expected"),
    [
        (21, 43, 21.43),
        (18, 5, 18.05),
        (0, 0, 0.0),
        (0x82, 25, -2.25),  # bit 7 = negative
        (0x80, 50, -0.5),
        (0xFF, 99, -127.99),
    ],
)
def test_decode_panel_temperature(whole: int, hundredths: int, expected: float) -> None:
    """Decode panel temperatures, including negatives."""
    assert decode_panel_temperature(
        panel_reply(26, whole, hundredths)
    ) == PanelTemperatureReport(box=26, value=expected)


def test_decode_panel_rejects_other_packets() -> None:
    """Invalid hundredths, other types, devices, opcodes and bad sums are ignored."""
    assert decode_panel_temperature(panel_reply(26, 21, 100)) is None
    assert decode_panel_temperature(panel_reply(26, 21, 0xFF)) is None
    assert decode_panel_temperature(panel_reply(26, 21, 0, device_code=0x80)) is None
    bad_sum = panel_reply(26, 21, 0)
    bad_sum[7] ^= 1
    assert decode_panel_temperature(bad_sum) is None
    assert decode_panel_temperature(panel_reply(26, 21, 0)[:7]) is None
    other_state = [0x5C, 0xFD, 26, 0xB8, 0x13, 21, 0]
    assert decode_panel_temperature([*other_state, checksum(other_state)]) is None
    request = [0x5C, 0xFD, 26, 0xB7, 0x12, 21, 0]
    assert decode_panel_temperature([*request, checksum(request)]) is None
    logical = [0x1C, 0xFD, 26, 0xB8, 0x12, 21, 0]
    assert decode_panel_temperature([*logical, checksum(logical)]) is None
    assert decode_panel_temperature(area_report(26, 21, 0)) is None


async def test_panel_sensors_created(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Each configured box gets its own sensor."""
    await setup_entry(hass, panels=[1, 26])
    assert sorted(hass.states.async_entity_ids("sensor")) == [
        "sensor.panel_1_temperature",
        "sensor.panel_26_temperature",
    ]
    state = hass.states.get("sensor.panel_26_temperature")
    assert state.state == STATE_UNKNOWN
    assert state.name == "Panel 26 Temperature"
    assert state.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.TEMPERATURE
    assert state.attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfTemperature.CELSIUS
    assert state.attributes["state_class"] == SensorStateClass.MEASUREMENT
    assert state.attributes["box"] == 26
    assert state.attributes["device_code"] == 0xFD

    entity = entity_registry.async_get("sensor.panel_26_temperature")
    assert entity.unique_id == "dynalite_device_fd_26_temperature"
    device = device_registry.async_get(entity.device_id)
    assert device.identifiers == {(dynalite.DOMAIN, "dynalite_device_fd_26")}


async def test_panel_reply_updates_sensor(hass: HomeAssistant) -> None:
    """Replies update the panel sensor; the latest reply wins."""
    _, _, notify = await setup_entry(hass, panels=[1, 26])
    send_packet(notify, panel_reply(26, 21, 43))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.panel_26_temperature").state == "21.43"
    send_packet(notify, panel_reply(26, 0x81, 5))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.panel_26_temperature").state == "-1.05"
    # invalid hundredths, bad checksum, other box or device: no change anywhere
    send_packet(notify, panel_reply(26, 22, 100))
    bad_sum = panel_reply(26, 22, 0)
    bad_sum[7] ^= 1
    send_packet(notify, bad_sum)
    send_packet(notify, panel_reply(27, 22, 0))
    send_packet(notify, panel_reply(26, 22, 0, device_code=0x80))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.panel_26_temperature").state == "-1.05"
    assert hass.states.get("sensor.panel_1_temperature").state == STATE_UNKNOWN
    assert hass.states.get("sensor.panel_27_temperature") is None


def targets(write: Mock) -> list[int]:
    """Panel boxes requested so far, in order; every request is well formed."""
    result = []
    for call in write.call_args_list:
        msg = call.args[0].raw_msg
        assert msg == request_panel_temperature_packet(msg[2]).raw_msg
        result.append(msg[2])
    return result


async def test_polling_round_robin(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Panels are polled round-robin, each once per 60 s; not while offline."""
    _, devices, _ = await setup_entry(hass, panels=[1, 2, 26])
    write = devices.write_packet
    # 3 panels: one request every 20 s
    await tick(hass, freezer, 19)
    write.assert_not_called()
    await tick(hass, freezer, 1)
    for _ in range(3):
        await tick(hass, freezer, 20)
    assert targets(write) == [1, 2, 26, 1]
    devices.connected = False
    await tick(hass, freezer, 60)
    assert write.call_count == 4


async def test_single_panel_polled_once_per_minute(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """One panel is asked every 60 s, not more often."""
    _, devices, _ = await setup_entry(hass, panels=[26])
    write = devices.write_packet
    await tick(hass, freezer, 59)
    write.assert_not_called()
    await tick(hass, freezer, 1)
    await tick(hass, freezer, 60)
    assert targets(write) == [26, 26]


async def test_polling_min_gap(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Many panels: never two requests within 3 s; the cycle stretches."""
    panels = [*range(1, 7), *range(10, 20), *range(25, 32)]  # 23 boxes
    _, devices, _ = await setup_entry(hass, panels=panels)
    write = devices.write_packet
    count = len(panels)  # 60 / 23 < 3 s, clamped to 3 s
    times: list[int] = []
    for second in range(1, count * 3 + 4):  # every second, just over one cycle
        await tick(hass, freezer, 1)
        while len(times) < write.call_count:
            times.append(second)
    assert len(times) == count + 1
    gap = MIN_REQUEST_GAP.total_seconds()
    assert all(later - earlier >= gap for earlier, later in pairwise(times))
    sent = targets(write)
    assert sent[:count] == panels
    # the cycle stretches to 23 * 3 = 69 s, so each panel waits over 60 s
    assert sent[count] == panels[0]
    assert times[count] - times[0] == count * gap


async def test_options_flow_panels(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Panels are parsed, validated, stored and applied without a restart."""
    entry, devices, notify = await setup_entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_TEMPERATURE_PANELS: "0"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_TEMPERATURE_PANELS: "invalid_panels"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_TEMPERATURE_PANELS: "1-3, 26"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_TEMPERATURE_PANELS] == [1, 2, 3, 26]
    assert sorted(hass.states.async_entity_ids("sensor")) == [
        "sensor.panel_1_temperature",
        "sensor.panel_26_temperature",
        "sensor.panel_2_temperature",
        "sensor.panel_3_temperature",
    ]
    send_packet(notify, panel_reply(3, 19, 99))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.panel_3_temperature").state == "19.99"
    # 4 panels: every 15 s
    await tick(hass, freezer, 15)
    assert targets(devices.write_packet) == [1]

    # the form shows the stored list; removing panels removes their sensors
    result = await hass.config_entries.options.async_init(entry.entry_id)
    schema_keys = {str(key): key for key in result["data_schema"].schema}
    assert (
        schema_keys[CONF_TEMPERATURE_PANELS].description["suggested_value"]
        == "1, 2, 3, 26"
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_TEMPERATURE_PANELS: "26"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.states.async_entity_ids("sensor") == ["sensor.panel_26_temperature"]
    send_packet(notify, panel_reply(3, 25, 0))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.panel_3_temperature") is None

    # empty: no panel sensors, nothing polled
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert entry.options[CONF_TEMPERATURE_PANELS] == []
    assert hass.states.async_entity_ids("sensor") == []
    devices.write_packet.reset_mock()
    await tick(hass, freezer, 120)
    devices.write_packet.assert_not_called()
