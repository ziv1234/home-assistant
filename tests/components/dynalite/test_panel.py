"""Test websocket commands for the panel."""

from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components import dynalite, frontend
from homeassistant.components.cover import DEVICE_CLASSES
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant


async def test_get_config(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Get the config via websocket."""
    host = "1.2.3.4"
    port = 765

    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: host, CONF_PORT: port},
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 24,
            "type": "dynalite/get-config",
        }
    )

    msg = await client.receive_json()
    assert msg["success"]
    result = msg["result"]
    entry_id = entry.entry_id
    assert result == {
        "config": {entry_id: {CONF_HOST: host, CONF_PORT: port}},
        "default": {
            "DEFAULT_NAME": dynalite.const.DEFAULT_NAME,
            "DEFAULT_PORT": dynalite.const.DEFAULT_PORT,
            "DEVICE_CLASSES": DEVICE_CLASSES,
        },
    }


async def test_save_config(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Save the config via websocket."""
    host1 = "1.2.3.4"
    port1 = 765
    host2 = "5.6.7.8"
    port2 = 432
    host3 = "5.3.2.1"
    port3 = 543

    entry1 = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: host1, CONF_PORT: port1},
    )
    entry1.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry1.entry_id)
        await hass.async_block_till_done()
    entry2 = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: host2, CONF_PORT: port2},
    )
    entry2.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry2.entry_id)
        await hass.async_block_till_done()

    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 24,
            "type": "dynalite/save-config",
            "entry_id": entry2.entry_id,
            "config": {CONF_HOST: host3, CONF_PORT: port3},
        }
    )

    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {}

    existing_entry = hass.config_entries.async_get_entry(entry1.entry_id)
    assert existing_entry.data == {CONF_HOST: host1, CONF_PORT: port1}
    # The panel does not edit the address, so the stored one is kept
    modified_entry = hass.config_entries.async_get_entry(entry2.entry_id)
    assert modified_entry.data[CONF_HOST] == host2
    assert modified_entry.data[CONF_PORT] == port2


async def test_save_config_keeps_other_settings(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test saving from the panel keeps settings the panel does not manage."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={
            CONF_HOST: "1.2.3.4",
            "polltimer": 2.5,
            "area": {"1": {"name": "Old"}},
            "template": {"room": {"room_on": "1", "room_off": "4"}},
        },
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "dynalite/save-config",
            "entry_id": entry.entry_id,
            "config": {CONF_HOST: "1.2.3.4", "area": {"2": {"name": "New"}}},
        }
    )
    msg = await client.receive_json()
    assert msg["success"]

    assert entry.data["polltimer"] == 2.5
    assert entry.data["area"] == {"2": {"name": "New"}}
    # Settings the panel manages are still removed when the panel leaves them out
    assert "template" not in entry.data


async def test_save_config_invalid_entry(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Try to update nonexistent entry."""
    host1 = "1.2.3.4"
    port1 = 765
    host2 = "5.6.7.8"
    port2 = 432

    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: host1, CONF_PORT: port1},
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 24,
            "type": "dynalite/save-config",
            "entry_id": "junk",
            "config": {CONF_HOST: host2, CONF_PORT: port2},
        }
    )

    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"error": True}

    existing_entry = hass.config_entries.async_get_entry(entry.entry_id)
    assert existing_entry.data == {CONF_HOST: host1, CONF_PORT: port1}


async def test_panel_registration(hass: HomeAssistant) -> None:
    """Test that the dynalite panel is registered with correct module URL format."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.dynalite.panel.locate_dir",
            return_value="/mock/path",
        ),
        patch(
            "homeassistant.components.dynalite.panel.get_build_id", return_value="1.2.3"
        ),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    panels = hass.data.get(frontend.DATA_PANELS, {})
    assert dynalite.DOMAIN in panels

    panel = panels[dynalite.DOMAIN]

    # Verify the panel configuration
    assert panel.frontend_url_path == dynalite.DOMAIN
    assert panel.config_panel_domain == dynalite.DOMAIN
    assert panel.require_admin is True

    # Verify the module_url uses dash format (entrypoint-1.2.3.js) not dot format
    module_url = panel.config["_panel_custom"]["module_url"]
    assert module_url == "/dynalite_static/entrypoint-1.2.3.js"
    assert "entrypoint.1.2.3.js" not in module_url  # Ensure wrong format is not used


@pytest.mark.parametrize(
    ("temperature", "saved"),
    [
        pytest.param(
            {"device_code": "0xFD", "panel": {"26": {"name": "Living room"}}},
            {"device_code": 253, "panel": {"26": {"name": "Living room"}}},
            id="dict",
        ),
        pytest.param(
            {"state_type": 18, "panel": [26, "27"]},
            {"state_type": 18, "panel": ["26", "27"]},
            id="list",
        ),
    ],
)
async def test_save_config_temperature(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    temperature: dict[str, Any],
    saved: dict[str, Any],
) -> None:
    """Save and get the temperature section via websocket."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 24,
            "type": "dynalite/save-config",
            "entry_id": entry.entry_id,
            "config": {CONF_HOST: "1.2.3.4", "temperature": temperature},
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert entry.data["temperature"] == saved

    await client.send_json({"id": 25, "type": "dynalite/get-config"})
    msg = await client.receive_json()
    assert msg["result"]["config"][entry.entry_id]["temperature"] == saved


@pytest.mark.parametrize("device_code", [256, "junk"])
async def test_save_config_temperature_invalid(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, device_code: int | str
) -> None:
    """Reject a temperature device code that is not a byte."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 24,
            "type": "dynalite/save-config",
            "entry_id": entry.entry_id,
            "config": {
                CONF_HOST: "1.2.3.4",
                "temperature": {"device_code": device_code},
            },
        }
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert entry.data == {CONF_HOST: "1.2.3.4"}


async def test_save_config_base_link_area(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Save a channel base link area and pass it to the library."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.configure"
        ) as mock_configure,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        client = await hass_ws_client(hass)
        await client.send_json(
            {
                "id": 24,
                "type": "dynalite/save-config",
                "entry_id": entry.entry_id,
                "config": {
                    CONF_HOST: "1.2.3.4",
                    "area": {
                        "2": {
                            "name": "Kitchen",
                            "channel": {"1": {"base_link_area": "97"}, "2": {}},
                        }
                    },
                },
            }
        )
        msg = await client.receive_json()
        await hass.async_block_till_done()
    assert msg["success"]
    channels = entry.data["area"]["2"]["channel"]
    assert channels["1"]["base_link_area"] == 97
    assert "base_link_area" not in channels["2"]
    lib_channels = mock_configure.call_args.args[0]["area"]["2"]["channel"]
    assert lib_channels["1"]["base_link_area"] == 97
    assert "base_link_area" not in lib_channels["2"]


@pytest.mark.parametrize("base_link_area", [0, 256, "junk"])
async def test_save_config_base_link_area_invalid(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, base_link_area: int | str
) -> None:
    """Reject a base link area outside 1-255."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 24,
            "type": "dynalite/save-config",
            "entry_id": entry.entry_id,
            "config": {
                CONF_HOST: "1.2.3.4",
                "area": {
                    "2": {
                        "name": "Kitchen",
                        "channel": {"1": {"base_link_area": base_link_area}},
                    }
                },
            },
        }
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert entry.data == {CONF_HOST: "1.2.3.4"}


async def test_save_config_preset_levels(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Save channel preset levels and the preset level globals, pass them on."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.configure"
        ) as mock_configure,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        client = await hass_ws_client(hass)
        await client.send_json(
            {
                "id": 24,
                "type": "dynalite/save-config",
                "entry_id": entry.entry_id,
                "config": {
                    CONF_HOST: "1.2.3.4",
                    "handle_area_zero": False,
                    "default_preset_levels": False,
                    "learn_preset_levels": True,
                    "area": {
                        "2": {
                            "name": "Kitchen",
                            "channel": {
                                "1": {"preset_levels": {"1": 0.9, "4": "0", "17": 1}},
                                "2": {},
                            },
                        }
                    },
                },
            }
        )
        msg = await client.receive_json()
        await hass.async_block_till_done()
        assert msg["success"]
        await client.send_json({"id": 25, "type": "dynalite/get-config"})
        get_msg = await client.receive_json()
    panel_config = get_msg["result"]["config"][entry.entry_id]
    assert panel_config["learn_preset_levels"] is True
    assert panel_config["handle_area_zero"] is False
    assert entry.data["handle_area_zero"] is False
    assert entry.data["default_preset_levels"] is False
    assert entry.data["learn_preset_levels"] is True
    channels = entry.data["area"]["2"]["channel"]
    assert channels["1"]["preset_levels"] == {"1": 0.9, "4": 0.0, "17": 1.0}
    assert "preset_levels" not in channels["2"]
    lib_config = mock_configure.call_args.args[0]
    assert lib_config["handle_area_zero"] is False
    assert lib_config["default_preset_levels"] is False
    assert lib_config["learn_preset_levels"] is True
    lib_channels = lib_config["area"]["2"]["channel"]
    assert lib_channels["1"]["preset_levels"] == {"1": 0.9, "4": 0.0, "17": 1.0}
    assert "preset_levels" not in lib_channels["2"]


async def test_preset_level_globals_not_passed_when_unset(
    hass: HomeAssistant,
) -> None:
    """Leave the library defaults when the preset level globals are not set."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.configure"
        ) as mock_configure,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    lib_config = mock_configure.call_args.args[0]
    for key in ("handle_area_zero", "default_preset_levels", "learn_preset_levels"):
        assert key not in lib_config


@pytest.mark.parametrize(
    "config",
    [
        {"handle_area_zero": "maybe"},
        {"default_preset_levels": "junk"},
        {"learn_preset_levels": [True]},
        {"area": {"2": {"name": "K", "channel": {"1": {"preset_levels": {"0": 1}}}}}},
        {
            "area": {
                "2": {"name": "K", "channel": {"1": {"preset_levels": {"2049": 1}}}}
            }
        },
        {"area": {"2": {"name": "K", "channel": {"1": {"preset_levels": {"x": 1}}}}}},
        {"area": {"2": {"name": "K", "channel": {"1": {"preset_levels": {"1": 1.5}}}}}},
        {
            "area": {
                "2": {"name": "K", "channel": {"1": {"preset_levels": {"1": -0.1}}}}
            }
        },
        {"area": {"2": {"name": "K", "channel": {"1": {"preset_levels": {"1": "x"}}}}}},
        {"area": {"2": {"name": "K", "channel": {"1": {"preset_levels": [1]}}}}},
    ],
)
async def test_save_config_preset_levels_invalid(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, config: dict
) -> None:
    """Reject invalid preset levels and preset level globals."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 24,
            "type": "dynalite/save-config",
            "entry_id": entry.entry_id,
            "config": {CONF_HOST: "1.2.3.4", **config},
        }
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert entry.data == {CONF_HOST: "1.2.3.4"}


async def test_save_config_cover_base_link_area(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Save a time cover base link area, keep it and pass it to the library."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.configure"
        ) as mock_configure,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        client = await hass_ws_client(hass)
        await client.send_json(
            {
                "id": 24,
                "type": "dynalite/save-config",
                "entry_id": entry.entry_id,
                "config": {
                    CONF_HOST: "1.2.3.4",
                    "area": {
                        "101": {
                            "name": "Shutter",
                            "template": "time_cover",
                            "base_link_area": "100",
                        },
                        "102": {"name": "Other shutter", "template": "time_cover"},
                    },
                },
            }
        )
        msg = await client.receive_json()
        await hass.async_block_till_done()
        assert msg["success"]
        assert entry.data["area"]["101"]["base_link_area"] == 100
        assert "base_link_area" not in entry.data["area"]["102"]
        lib_areas = mock_configure.call_args.args[0]["area"]
        assert lib_areas["101"]["base_link_area"] == 100
        assert "base_link_area" not in lib_areas["102"]

        await client.send_json({"id": 25, "type": "dynalite/get-config"})
        msg = await client.receive_json()
    assert msg["success"]
    area = msg["result"]["config"][entry.entry_id]["area"]["101"]
    assert area["base_link_area"] == 100


@pytest.mark.parametrize(
    "area_config",
    [
        {"name": "Room", "base_link_area": 100},
        {"name": "Room", "template": "room", "base_link_area": 100},
        {"name": "Shutter", "template": "time_cover", "base_link_area": 0},
        {"name": "Shutter", "template": "time_cover", "base_link_area": 256},
    ],
)
async def test_save_config_cover_base_link_area_invalid(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    area_config: dict[str, Any],
) -> None:
    """Reject an area base link area outside a time cover or 1-255."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 24,
            "type": "dynalite/save-config",
            "entry_id": entry.entry_id,
            "config": {CONF_HOST: "1.2.3.4", "area": {"101": area_config}},
        }
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert entry.data == {CONF_HOST: "1.2.3.4"}
