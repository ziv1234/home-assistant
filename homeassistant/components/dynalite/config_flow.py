"""Config flow to configure Dynalite hub."""

import asyncio
from contextlib import suppress
from typing import Any, override

import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv

from .bridge import DynaliteConfigEntry
from .const import CONF_PANEL, CONF_TEMPERATURE, DEFAULT_PORT, DOMAIN, LOGGER

CONNECT_TIMEOUT = 10

CONF_TEMPERATURE_PANELS = "temperature_panels"


def parse_box_list(value: str) -> list[int]:
    """Parse box numbers such as '1-6, 10-19, 25'."""
    boxes: set[int] = set()
    for part in value.split(","):
        if not (part := part.strip()):
            continue
        first, _, last = part.partition("-")
        start = int(first)
        end = int(last) if last else start
        if not 0 <= start <= end <= 255:
            raise ValueError(part)
        boxes.update(range(start, end + 1))
    return sorted(boxes)


def format_box_list(boxes: list[int]) -> str:
    """Format box numbers as ranges, such as '1-6, 10-19, 25'."""
    ranges: list[list[int]] = []
    for box in sorted(boxes):
        if ranges and box == ranges[-1][1] + 1:
            ranges[-1][1] = box
        else:
            ranges.append([box, box])
    return ", ".join(
        str(start) if start == end else f"{start}-{end}" for start, end in ranges
    )


class DynaliteFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle a Dynalite config flow."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the Dynalite flow."""
        self.host = None

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: DynaliteConfigEntry) -> OptionsFlow:
        """Get the options flow."""
        return DynaliteOptionsFlow()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step when user initializes a integration."""
        if user_input is not None:
            return await self._try_create(user_input)

        schema = probatio.Schema(
            {
                probatio.Required(CONF_HOST): cv.string,
                probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    async def _try_create(self, info: dict[str, Any]) -> ConfigFlowResult:
        """Try to connect and if successful, create entry."""
        host = info[CONF_HOST]
        configured_hosts = [
            entry.data[CONF_HOST] for entry in self._async_current_entries()
        ]
        if host in configured_hosts:
            return self.async_abort(reason="already_configured")
        if not await _async_can_connect(host, info.get(CONF_PORT, DEFAULT_PORT)):
            LOGGER.error("Unable to connect to the gateway - info=%s", info)
            return self.async_abort(reason="cannot_connect")
        LOGGER.debug("Creating entry for the bridge - %s", info)
        return self.async_create_entry(title=info[CONF_HOST], data=info)


async def _async_can_connect(host: str, port: int) -> bool:
    """Check that the gateway accepts a TCP connection, then close it."""
    try:
        async with asyncio.timeout(CONNECT_TIMEOUT):
            _, writer = await asyncio.open_connection(host, port)
    # A malformed host name raises UnicodeError, which is a ValueError
    except OSError, TimeoutError, ValueError:
        LOGGER.debug("Unable to connect to %s:%s", host, port)
        return False
    writer.close()
    with suppress(OSError):
        await writer.wait_closed()
    return True


class DynaliteOptionsFlow(OptionsFlow):
    """Handle the Dynalite options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the panels to read the temperature from."""
        errors: dict[str, str] = {}
        data = self.config_entry.data
        temperature = data.get(CONF_TEMPERATURE, {})
        panels = temperature.get(CONF_PANEL, {})
        if not isinstance(panels, dict):
            panels = {str(box): {} for box in panels}
        if user_input is not None:
            try:
                boxes = parse_box_list(user_input.get(CONF_TEMPERATURE_PANELS, ""))
            except ValueError:
                errors[CONF_TEMPERATURE_PANELS] = "invalid_panels"
            else:
                new_panels = {str(box): panels.get(str(box), {}) for box in boxes}
                self.hass.config_entries.async_update_entry(
                    self.config_entry,
                    data={
                        **data,
                        CONF_TEMPERATURE: {**temperature, CONF_PANEL: new_panels},
                    },
                )
                return self.async_create_entry(data=dict(self.config_entry.options))
            suggested = user_input
        else:
            suggested = {
                CONF_TEMPERATURE_PANELS: format_box_list([int(box) for box in panels])
            }
        schema = probatio.Schema(
            {probatio.Optional(CONF_TEMPERATURE_PANELS): cv.string}
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )
