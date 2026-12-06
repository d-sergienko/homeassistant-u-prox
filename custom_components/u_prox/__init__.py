"""The U-Prox integration: doors and controllers of a U-Prox Web access control server."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import logging
from typing import Any

from homeassistant.const import (
    CONF_HOST,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    PROFILE_AUTO,
    Capability,
    ItemKind,
    UProxAuthError,
    UProxClient,
    UProxError,
    UProxUnsupportedError,
    build_base_url,
    server_language,
)
from .const import (
    CONF_API_PROFILE,
    CONF_PASSWORD_HASH,
    CONF_SERVER_VERSION,
    DOMAIN,
    MANUFACTURER,
    RIGHTS_DOOR_CONTROL,
)
from .coordinator import (
    Identifier,
    UProxConfigEntry,
    UProxCoordinator,
    UProxRuntimeData,
    hub_identifier,
    item_identifier,
)
from .push import UProxPushManager

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


def create_client(
    hass: HomeAssistant, data: Mapping[str, Any], profile: str = PROFILE_AUTO
) -> UProxClient:
    """Create the API client for the connection data of an entry or of a flow."""
    session = async_get_clientsession(hass, verify_ssl=data.get(CONF_VERIFY_SSL, True))
    return UProxClient(
        session,
        build_base_url(data[CONF_HOST], data[CONF_PORT], data.get(CONF_SSL, False)),
        data[CONF_USERNAME],
        data[CONF_PASSWORD_HASH],
        language=server_language(hass.config.language),
        profile=profile,
    )


async def async_setup_entry(hass: HomeAssistant, entry: UProxConfigEntry) -> bool:
    """Set up a U-Prox server from a config entry."""
    client = create_client(hass, entry.data, entry.options.get(CONF_API_PROFILE, PROFILE_AUTO))
    try:
        auth = await client.connect()
    except UProxAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except UProxUnsupportedError as err:
        raise ConfigEntryError(str(err)) from err
    except UProxError as err:
        raise ConfigEntryNotReady(f"Cannot connect to the U-Prox server: {err}") from err

    _store_server_info(hass, entry, client)
    _update_version_issue(hass, entry, client)

    coordinator = UProxCoordinator(hass, entry, client)
    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await client.close()
        raise

    push = (
        UProxPushManager(hass, entry, client, coordinator) if client.has(Capability.PUSH) else None
    )
    entry.runtime_data = UProxRuntimeData(
        client=client,
        coordinator=coordinator,
        push=push,
        can_control_doors=auth.can(*RIGHTS_DOOR_CONTROL),
    )
    if not entry.runtime_data.can_control_doors:
        _LOGGER.warning(
            "User %s has no door control rights on %s: door control entities are not created",
            entry.data[CONF_USERNAME],
            entry.title,
        )

    # Devices are registered here, parents first, before any entity links to them;
    # the listener is added before the platforms so new devices exist before
    # their entities are created.
    sync_devices = _device_sync(hass, entry)
    sync_devices()
    entry.async_on_unload(coordinator.async_add_listener(sync_devices))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if push is not None:
        push.start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: UProxConfigEntry) -> bool:
    """Unload a config entry."""
    runtime = entry.runtime_data
    if runtime.push is not None:
        await runtime.push.stop()
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await runtime.client.close()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: UProxConfigEntry) -> None:
    """Clean up repairs issues of a removed entry."""
    ir.async_delete_issue(hass, DOMAIN, untested_version_issue(entry))


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: UProxConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow removing a device only if it no longer exists on the server."""
    snapshot = entry.runtime_data.coordinator.data
    current = {
        hub_identifier(entry),
        *(
            item_identifier(entry, kind, token)
            for kind in (ItemKind.CONTROLLER, ItemKind.DOOR)
            for token in snapshot.collection(kind)
        ),
    }
    return not (current & device.identifiers)


def untested_version_issue(entry: UProxConfigEntry) -> str:
    """Return the id of the repairs issue about an untested server version."""
    return f"untested_version_{entry.entry_id}"


def _store_server_info(hass: HomeAssistant, entry: UProxConfigEntry, client: UProxClient) -> None:
    version = client.server.version or ""
    if entry.data.get(CONF_SERVER_VERSION) != version:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_SERVER_VERSION: version}
        )


def _update_version_issue(
    hass: HomeAssistant, entry: UProxConfigEntry, client: UProxClient
) -> None:
    issue_id = untested_version_issue(entry)
    if client.profile.tested:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    _LOGGER.warning(
        "U-Prox server %s has version %s, which this integration was not tested with "
        "(API profile %s)",
        entry.title,
        client.server.version or "unknown",
        client.profile.key,
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="untested_version",
        translation_placeholders={
            "title": entry.title,
            "version": client.server.version or "?",
            "profile": client.profile.title,
        },
    )


def _device_sync(hass: HomeAssistant, entry: UProxConfigEntry) -> Callable[[], None]:
    """Return a listener that registers the server, its controllers and doors as devices.

    Registers new equipment and keeps names and firmware in sync; the registry
    leaves unchanged devices as they are.
    """
    client = entry.runtime_data.client

    def register(identifier: Identifier, **info: Any) -> str:
        """Register or update a device; return its id."""
        return (
            dr.async_get(hass)
            .async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={identifier},
                manufacturer=MANUFACTURER,
                **info,
            )
            .id
        )

    @callback
    def sync() -> None:
        snapshot = entry.runtime_data.coordinator.data
        hub = register(
            hub_identifier(entry),
            model="U-Prox Web",
            name=entry.title,
            sw_version=client.server.version,
            configuration_url=client.transport.base_url,
        )
        controllers = {
            controller.token: register(
                item_identifier(entry, ItemKind.CONTROLLER, controller.token),
                model=controller.type_name or None,
                name=controller.name or f"Controller {controller.token}",
                serial_number=controller.serial or None,
                sw_version=controller.firmware or None,
                via_device_id=hub,
            )
            for controller in snapshot.controllers.values()
        }
        for door in snapshot.doors.values():
            register(
                item_identifier(entry, ItemKind.DOOR, door.token),
                model="Access point",
                name=door.name or f"Door {door.token}",
                via_device_id=controllers.get(door.controller_token, hub),
            )

    return sync
