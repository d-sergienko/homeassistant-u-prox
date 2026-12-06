"""Buttons: one-time pass in/out for a door, mode of all doors for the server."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import AccessDirection, Capability, Door, DoorMode
from .coordinator import UProxConfigEntry, UProxCoordinator
from .entity import UProxDoorEntity, UProxHubEntity, async_add_dynamic_entities

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UProxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up buttons."""
    runtime = entry.runtime_data
    if not runtime.can_control_doors:
        return
    coordinator = runtime.coordinator
    client = runtime.client

    if client.has(Capability.ALL_DOORS):
        async_add_entities(AllDoorsModeButton(coordinator, mode) for mode in DoorMode)

    if not client.has(Capability.DOOR_ACCESS):
        return

    async_add_dynamic_entities(
        entry,
        async_add_entities,
        lambda snapshot: (
            DoorAccessButton(coordinator, door, direction)
            for door in snapshot.doors.values()
            for direction in AccessDirection
        ),
    )


class DoorAccessButton(UProxDoorEntity, ButtonEntity):
    """Let one person in or out."""

    def __init__(
        self, coordinator: UProxCoordinator, door: Door, direction: AccessDirection
    ) -> None:
        self._attr_translation_key = f"access_{direction.value}"
        super().__init__(coordinator, door)
        self._direction = direction
        if direction is AccessDirection.OUT and not door.exit_token:
            # No exit reader configured: keep the button, but hidden by default.
            self._attr_entity_registry_enabled_default = False

    async def async_press(self) -> None:
        await self.async_run_command(
            self.coordinator.client.door_access(self._token, self._direction)
        )


class AllDoorsModeButton(UProxHubEntity, ButtonEntity):
    """Switch every door of the server to one mode. Disabled by default."""

    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: UProxCoordinator, mode: DoorMode) -> None:
        self._attr_translation_key = f"all_doors_{mode.value}"
        super().__init__(coordinator)
        self._mode = mode

    async def async_press(self) -> None:
        await self.async_run_command(self.coordinator.client.set_all_doors_mode(self._mode))
        await self.coordinator.async_request_refresh()
