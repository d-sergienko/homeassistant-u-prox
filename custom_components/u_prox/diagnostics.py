"""Diagnostics of the U-Prox integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .api import ItemKind
from .const import CONF_PASSWORD_HASH
from .coordinator import UProxConfigEntry

TO_REDACT = {
    CONF_PASSWORD,
    CONF_PASSWORD_HASH,
    CONF_USERNAME,
    "Password",
    "Login",
    "UserSID",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: UProxConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    runtime = entry.runtime_data
    client = runtime.client
    coordinator = runtime.coordinator
    snapshot = coordinator.data
    auth = client.auth
    return {
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "server": {
            "version": client.server.version,
            "operations": sorted(client.server.operations or []),
            "profile": client.profile.key,
            "profile_tested": client.profile.tested,
            "capabilities": sorted(client.profile.capabilities),
        },
        "rights": sorted(k for k, v in auth.credentials.items() if v) if auth else None,
        "can_control_doors": runtime.can_control_doors,
        "push_connected": coordinator.push_connected,
        "last_event_token": coordinator.last_event_token,
        "last_update_success": coordinator.last_update_success,
        "snapshot": {
            kind.value: async_redact_data(
                [item.raw for item in snapshot.collection(kind).values()], TO_REDACT
            )
            for kind in ItemKind
        },
    }
