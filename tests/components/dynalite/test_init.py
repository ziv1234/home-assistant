"""Test Dynalite __init__."""

from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import MagicMock, call, patch

from probatio import MultipleInvalid
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.dynalite import const as dynalite
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError


async def test_service_request_area_preset(hass: HomeAssistant) -> None:
    """Test requesting and area preset via service call."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: "1.2.3.4"},
    )
    entry2 = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: "5.6.7.8"},
    )
    entry.add_to_hass(hass)
    entry2.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch(
            "dynalite_devices_lib.dynalite.Dynalite.request_area_preset",
            return_value=True,
        ) as mock_req_area_pres,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await hass.services.async_call(
            dynalite.DOMAIN,
            "request_area_preset",
            {"host": "1.2.3.4", "area": 2},
        )
        await hass.async_block_till_done()
        mock_req_area_pres.assert_called_once_with(2, 1)
        mock_req_area_pres.reset_mock()
        await hass.services.async_call(
            dynalite.DOMAIN,
            "request_area_preset",
            {"area": 3},
        )
        await hass.async_block_till_done()
        assert mock_req_area_pres.mock_calls == [call(3, 1), call(3, 1)]
        mock_req_area_pres.reset_mock()
        await hass.services.async_call(
            dynalite.DOMAIN,
            "request_area_preset",
            {"host": "5.6.7.8", "area": 4},
        )
        await hass.async_block_till_done()
        mock_req_area_pres.assert_called_once_with(4, 1)
        mock_req_area_pres.reset_mock()
        await hass.services.async_call(
            dynalite.DOMAIN,
            "request_area_preset",
            {"host": "6.5.4.3", "area": 5},
        )
        await hass.async_block_till_done()
        mock_req_area_pres.assert_not_called()
        mock_req_area_pres.reset_mock()
        await hass.services.async_call(
            dynalite.DOMAIN,
            "request_area_preset",
            {"host": "1.2.3.4", "area": 6, "channel": 9},
        )
        await hass.async_block_till_done()
        mock_req_area_pres.assert_called_once_with(6, 9)
        mock_req_area_pres.reset_mock()
        await hass.services.async_call(
            dynalite.DOMAIN,
            "request_area_preset",
            {"host": "1.2.3.4", "area": 7},
        )
        await hass.async_block_till_done()
        mock_req_area_pres.assert_called_once_with(7, 1)


async def test_service_request_channel_level(hass: HomeAssistant) -> None:
    """Test requesting the level of a channel via service call."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: "1.2.3.4"},
    )
    entry2 = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: "5.6.7.8"},
    )
    entry.add_to_hass(hass)
    entry2.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch(
            "dynalite_devices_lib.dynalite.Dynalite.request_channel_level",
            return_value=True,
        ) as mock_req_chan_lvl,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert len(hass.config_entries.async_entries(dynalite.DOMAIN)) == 2
        await hass.services.async_call(
            dynalite.DOMAIN,
            "request_channel_level",
            {"host": "1.2.3.4", "area": 2, "channel": 3},
        )
        await hass.async_block_till_done()
        mock_req_chan_lvl.assert_called_once_with(2, 3)
        mock_req_chan_lvl.reset_mock()
        with pytest.raises(MultipleInvalid):
            await hass.services.async_call(
                dynalite.DOMAIN,
                "request_channel_level",
                {"area": 3},
            )
        await hass.async_block_till_done()
        mock_req_chan_lvl.assert_not_called()
        await hass.services.async_call(
            dynalite.DOMAIN,
            "request_channel_level",
            {"area": 4, "channel": 5},
        )
        await hass.async_block_till_done()
        assert mock_req_chan_lvl.mock_calls == [call(4, 5), call(4, 5)]


@pytest.fixture
async def two_gateways(hass: HomeAssistant) -> AsyncGenerator[MagicMock]:
    """Set up two gateways and mock the library's packet write."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "5.6.7.8"}).add_to_hass(
        hass
    )
    with (
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.write_packet"
        ) as mock_write,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield mock_write


@pytest.mark.parametrize(
    ("data", "sent", "writes"),
    [
        # 7 bytes: the checksum is added
        (
            {"host": "1.2.3.4", "packet": [28, 1, 100, 0, 0, 0, 255]},
            [28, 1, 100, 0, 0, 0, 255, 128],
            1,
        ),
        # 8 bytes with a valid checksum, to all gateways
        (
            {"packet": [28, 1, 100, 0, 0, 0, 255, 128]},
            [28, 1, 100, 0, 0, 0, 255, 128],
            2,
        ),
        # Device (0x5C) packet
        (
            {"host": "5.6.7.8", "packet": [92, 1, 2, 3, 4, 5, 6]},
            [92, 1, 2, 3, 4, 5, 6, 143],
            1,
        ),
    ],
)
async def test_service_send_packet(
    hass: HomeAssistant,
    two_gateways: MagicMock,
    data: dict[str, Any],
    sent: list[int],
    writes: int,
) -> None:
    """Test sending a raw packet via action call."""
    await hass.services.async_call(dynalite.DOMAIN, "send_packet", data, blocking=True)
    assert two_gateways.call_count == writes
    for write_call in two_gateways.call_args_list:
        assert write_call.args[0].raw_msg == sent


@pytest.mark.parametrize(
    ("data", "translation_key", "placeholders"),
    [
        ({"packet": [28, 1, 100, 0, 0, 0]}, "invalid_packet_length", {"length": "6"}),
        (
            {"packet": [28, 1, 100, 0, 0, 0, 255, 128, 0]},
            "invalid_packet_length",
            {"length": "9"},
        ),
        (
            {"packet": [28, 1, 256, 0, 0, 0, 255]},
            "invalid_packet_byte",
            {"byte": "256"},
        ),
        ({"packet": [28, 1, -1, 0, 0, 0, 255]}, "invalid_packet_byte", {"byte": "-1"}),
        (
            {"packet": [108, 1, 100, 0, 0, 0, 255]},
            "invalid_packet_sync",
            {"sync": "108"},
        ),
        (
            {"packet": [28, 1, 100, 0, 0, 0, 255, 127]},
            "invalid_packet_checksum",
            {"checksum": "127", "expected": "128"},
        ),
        (
            {"host": "6.5.4.3", "packet": [28, 1, 100, 0, 0, 0, 255]},
            "gateway_not_found",
            {"host": "6.5.4.3"},
        ),
    ],
)
async def test_service_send_packet_invalid(
    hass: HomeAssistant,
    two_gateways: MagicMock,
    data: dict[str, Any],
    translation_key: str,
    placeholders: dict[str, str],
) -> None:
    """Test that invalid packets and unknown gateways are rejected."""
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            dynalite.DOMAIN, "send_packet", data, blocking=True
        )
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == placeholders
    two_gateways.assert_not_called()


async def test_service_send_packet_not_a_list(
    hass: HomeAssistant, two_gateways: MagicMock
) -> None:
    """Test that a packet that is not a list of integers is rejected."""
    with pytest.raises(MultipleInvalid):
        await hass.services.async_call(
            dynalite.DOMAIN,
            "send_packet",
            {"packet": ["1c", 1, 100, 0, 0, 0, 255]},
            blocking=True,
        )
    two_gateways.assert_not_called()


async def test_service_send_packet_no_gateway(hass: HomeAssistant) -> None:
    """Test sending a packet when no gateway is loaded."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            dynalite.DOMAIN,
            "send_packet",
            {"packet": [28, 1, 100, 0, 0, 0, 255]},
            blocking=True,
        )
    assert exc_info.value.translation_key == "no_gateway_loaded"


async def test_unload_entry(hass: HomeAssistant) -> None:
    """Test being able to unload an entry."""
    host = "1.2.3.4"
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: host})
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert len(hass.config_entries.async_entries(dynalite.DOMAIN)) == 1
    with patch.object(
        hass.config_entries, "async_forward_entry_unload", return_value=True
    ) as mock_unload:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert mock_unload.call_count == len(dynalite.PLATFORMS)
        expected_calls = [call(entry, platform) for platform in dynalite.PLATFORMS]
        for cur_call in mock_unload.mock_calls:
            assert cur_call in expected_calls


async def test_unload_entry_resets_bridge(hass: HomeAssistant) -> None:
    """Test that unloading an entry closes the gateway connection."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_reset"
        ) as mock_reset,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        mock_reset.assert_not_called()
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    mock_reset.assert_awaited_once()
