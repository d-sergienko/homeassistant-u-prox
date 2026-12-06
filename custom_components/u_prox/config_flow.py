"""Config flow of the U-Prox integration."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import logging
from typing import Any

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
import voluptuous as vol

from . import create_client
from .api import (
    DEFAULT_PORT,
    PROFILE_AUTO,
    UProxAuthError,
    UProxError,
    UProxUnsupportedError,
    password_hash,
    profile_keys,
)
from .const import (
    CONF_API_PROFILE,
    CONF_PASSWORD_HASH,
    CONF_RESYNC_INTERVAL,
    CONF_SCAN_INTERVAL,
    CONF_SERVER_VERSION,
    DEFAULT_RESYNC_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_RESYNC_INTERVAL,
    MAX_SCAN_INTERVAL,
    MIN_RESYNC_INTERVAL,
    MIN_SCAN_INTERVAL,
    RIGHTS_DOOR_CONTROL,
)
from .coordinator import UProxConfigEntry

_LOGGER = logging.getLogger(__name__)

PASSWORD_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)


def _int_selector(minimum: int, maximum: int, **config: Any) -> vol.All:
    """Return a number box that yields an int."""
    return vol.All(
        selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=minimum, max=maximum, mode=selector.NumberSelectorMode.BOX, **config
            )
        ),
        vol.Coerce(int),
    )


def _connection_schema(defaults: Mapping[str, Any]) -> dict[vol.Marker, Any]:
    return {
        vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, vol.UNDEFINED)): vol.All(
            str, vol.Strip
        ),
        vol.Required(CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_PORT)): _int_selector(
            1, 65535
        ),
        vol.Required(CONF_SSL, default=defaults.get(CONF_SSL, False)): bool,
        vol.Required(CONF_VERIFY_SSL, default=defaults.get(CONF_VERIFY_SSL, True)): bool,
    }


def _credentials_schema(defaults: Mapping[str, Any]) -> dict[vol.Marker, Any]:
    return {
        vol.Required(CONF_USERNAME, default=defaults.get(CONF_USERNAME, vol.UNDEFINED)): str,
        vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
    }


@dataclass(slots=True)
class ServerCheck:
    """Result of a successful connection test."""

    version: str
    can_control_doors: bool


async def _async_check_server(
    hass: HomeAssistant, data: Mapping[str, Any]
) -> tuple[ServerCheck | None, dict[str, str]]:
    """Connect, detect the API version and log in; return the result or the form errors."""
    client = create_client(hass, data)
    try:
        auth = await client.connect()
    except Exception as err:
        return None, {"base": _error_key(err)}
    finally:
        await client.close()
    return ServerCheck(client.server.version or "", auth.can(*RIGHTS_DOOR_CONTROL)), {}


def _error_key(err: Exception) -> str:
    """Map a connection test failure to a form error."""
    if isinstance(err, UProxAuthError):
        return "invalid_auth"
    if isinstance(err, UProxUnsupportedError):
        return "unsupported_version"
    if isinstance(err, UProxError):
        _LOGGER.debug("Cannot connect to the U-Prox server: %s", err)
        return "cannot_connect"
    _LOGGER.error("Unexpected error checking the U-Prox server", exc_info=err)
    return "unknown"


def _unique_id(data: Mapping[str, Any]) -> str:
    return f"{data[CONF_HOST].lower()}:{data[CONF_PORT]}"


def _title(host: str) -> str:
    return f"U-Prox ({host})"


class UProxConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a U-Prox server."""

    VERSION = 1
    MINOR_VERSION = 1

    def __init__(self) -> None:
        self._pending: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: UProxConfigEntry) -> UProxOptionsFlow:
        """Return the options flow."""
        return UProxOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the server address and the credentials."""
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(_unique_id(user_input))
            self._abort_if_unique_id_configured()
            data = {**user_input, CONF_PASSWORD_HASH: password_hash(user_input[CONF_PASSWORD])}
            del data[CONF_PASSWORD]
            check, errors = await _async_check_server(self.hass, data)
            if check is not None:
                self._pending = {**data, CONF_SERVER_VERSION: check.version}
                if not check.can_control_doors:
                    return await self.async_step_no_door_control()
                return self._create_entry()

        schema = vol.Schema(
            {**_connection_schema(user_input or {}), **_credentials_schema(user_input or {})}
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_no_door_control(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Warn that the user cannot control doors (monitoring only)."""
        if user_input is not None:
            return self._create_entry()
        return self.async_show_form(
            step_id="no_door_control",
            description_placeholders={"username": self._pending[CONF_USERNAME]},
        )

    def _create_entry(self) -> ConfigFlowResult:
        return self.async_create_entry(title=_title(self._pending[CONF_HOST]), data=self._pending)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start re-authentication."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for new credentials."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            credentials = {
                CONF_USERNAME: user_input[CONF_USERNAME],
                CONF_PASSWORD_HASH: password_hash(user_input[CONF_PASSWORD]),
            }
            check, errors = await _async_check_server(self.hass, {**entry.data, **credentials})
            if check is not None:
                return self.async_update_reload_and_abort(entry, data_updates=credentials)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(_credentials_schema(user_input or entry.data)),
            description_placeholders={"title": entry.title},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the server address."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            new_unique_id = _unique_id(user_input)
            if new_unique_id != entry.unique_id:
                await self.async_set_unique_id(new_unique_id)
                self._abort_if_unique_id_configured()
            check, errors = await _async_check_server(self.hass, {**entry.data, **user_input})
            if check is not None:
                return self.async_update_reload_and_abort(
                    entry,
                    unique_id=new_unique_id,
                    title=_title(user_input[CONF_HOST]),
                    data_updates={**user_input, CONF_SERVER_VERSION: check.version},
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(_connection_schema(user_input or entry.data)),
            errors=errors,
        )


class UProxOptionsFlow(OptionsFlowWithReload):
    """Polling intervals and the API profile."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        schema = vol.Schema(
            {
                vol.Required(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL): _int_selector(
                    MIN_SCAN_INTERVAL, MAX_SCAN_INTERVAL, unit_of_measurement="s"
                ),
                vol.Required(CONF_RESYNC_INTERVAL, default=DEFAULT_RESYNC_INTERVAL): _int_selector(
                    MIN_RESYNC_INTERVAL, MAX_RESYNC_INTERVAL, unit_of_measurement="min"
                ),
                vol.Required(CONF_API_PROFILE, default=PROFILE_AUTO): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[PROFILE_AUTO, *profile_keys()],
                        translation_key="api_profile",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(schema, self.config_entry.options),
        )
