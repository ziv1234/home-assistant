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
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)

from .bridge import DynaliteBridge
from .const import (
    CONF_TEMPERATURE_AREAS,
    CONF_TEMPERATURE_AVERAGE_MINUTES,
    CONF_TEMPERATURE_NO_POLL,
    CONF_TEMPERATURE_PANELS,
    DEFAULT_PORT,
    DEFAULT_TEMPERATURE_AVERAGE_MINUTES,
    DOMAIN,
    LOGGER,
)
from .convert_config import convert_config
from .temperature import parse_area_list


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
        """Get the options flow (temperature areas)."""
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
        """Edit the temperature areas, broadcast-only areas and panels."""
        errors: dict[str, str] = {}
        if user_input is not None:
            areas: list[int] = []
            no_poll: list[int] = []
            panels: list[int] = []
            try:
                areas = parse_area_list(user_input.get(CONF_TEMPERATURE_AREAS, ""))
            except ValueError:
                errors[CONF_TEMPERATURE_AREAS] = "invalid_areas"
            try:
                no_poll = parse_area_list(user_input.get(CONF_TEMPERATURE_NO_POLL, ""))
            except ValueError:
                errors[CONF_TEMPERATURE_NO_POLL] = "invalid_areas"
            try:
                panels = parse_area_list(user_input.get(CONF_TEMPERATURE_PANELS, ""))
            except ValueError:
                errors[CONF_TEMPERATURE_PANELS] = "invalid_panels"
            if not errors and not set(no_poll) <= set(areas):
                errors[CONF_TEMPERATURE_NO_POLL] = "not_subset"
            minutes = user_input.get(
                CONF_TEMPERATURE_AVERAGE_MINUTES, DEFAULT_TEMPERATURE_AVERAGE_MINUTES
            )
            if (
                isinstance(minutes, float) and minutes.is_integer()
            ):  # number selectors may send 5.0
                minutes = int(minutes)
            if not isinstance(minutes, int) or not 0 <= minutes <= 60:
                errors[CONF_TEMPERATURE_AVERAGE_MINUTES] = "invalid_minutes"
            if not errors:
                return self.async_create_entry(
                    data={
                        **self.config_entry.options,
                        CONF_TEMPERATURE_AREAS: areas,
                        CONF_TEMPERATURE_NO_POLL: no_poll,
                        CONF_TEMPERATURE_AVERAGE_MINUTES: minutes,
                        CONF_TEMPERATURE_PANELS: panels,
                    }
                )
            suggested = user_input
        else:
            options = self.config_entry.options
            suggested = {
                key: ", ".join(str(area) for area in options.get(key, []))
                for key in (
                    CONF_TEMPERATURE_AREAS,
                    CONF_TEMPERATURE_NO_POLL,
                    CONF_TEMPERATURE_PANELS,
                )
            }
            suggested[CONF_TEMPERATURE_AVERAGE_MINUTES] = options.get(
                CONF_TEMPERATURE_AVERAGE_MINUTES, DEFAULT_TEMPERATURE_AVERAGE_MINUTES
            )
        # Suggested values (not defaults) so a field can be cleared.
        schema = probatio.Schema(
            {
                probatio.Optional(CONF_TEMPERATURE_AREAS): cv.string,
                probatio.Optional(CONF_TEMPERATURE_NO_POLL): cv.string,
                probatio.Optional(CONF_TEMPERATURE_AVERAGE_MINUTES): NumberSelector(
                    NumberSelectorConfig(
                        min=0,
                        max=60,
                        step=1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="min",
                    )
                ),
                probatio.Optional(CONF_TEMPERATURE_PANELS): cv.string,
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )
