"""Config flow to configure Dynalite hub."""

from typing import Any, override

import probatio

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv

from .bridge import DynaliteBridge
from .const import CONF_TEMPERATURE_PANELS, DEFAULT_PORT, DOMAIN, LOGGER
from .convert_config import convert_config
from .temperature import parse_box_list

# Options of the removed per-area temperature sensors, dropped on the next save.
REMOVED_OPTIONS = (
    "temperature_areas",
    "temperature_no_poll",
    "temperature_average_minutes",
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
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Get the options flow (temperature panels)."""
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
                probatio.Required(CONF_PORT, default=DEFAULT_PORT): int,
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
        bridge = DynaliteBridge(self.hass, convert_config(info))
        if not await bridge.async_setup():
            LOGGER.error("Unable to setup bridge - import info=%s", info)
            return self.async_abort(reason="cannot_connect")
        LOGGER.debug("Creating entry for the bridge - %s", info)
        return self.async_create_entry(title=info[CONF_HOST], data=info)


class DynaliteOptionsFlow(OptionsFlow):
    """Options that live outside entry.data, so the dynalite panel leaves them alone."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the temperature panels."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                panels = parse_box_list(user_input.get(CONF_TEMPERATURE_PANELS, ""))
            except ValueError:
                errors[CONF_TEMPERATURE_PANELS] = "invalid_panels"
            else:
                options = {
                    key: value
                    for key, value in self.config_entry.options.items()
                    if key not in REMOVED_OPTIONS
                }
                return self.async_create_entry(
                    data={**options, CONF_TEMPERATURE_PANELS: panels}
                )
            suggested = user_input
        else:
            suggested = {
                CONF_TEMPERATURE_PANELS: ", ".join(
                    str(box)
                    for box in self.config_entry.options.get(
                        CONF_TEMPERATURE_PANELS, []
                    )
                )
            }
        # Suggested values (not defaults) so the field can be cleared.
        schema = probatio.Schema(
            {probatio.Optional(CONF_TEMPERATURE_PANELS): cv.string}
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )
