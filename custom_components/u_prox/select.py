"""Door mode select: Normal / Blocked / Free pass."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import Capability, DoorMode
from .coordinator import UProxConfigEntry
from .entity import UProxDoorEntity, async_add_dynamic_entities

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UProxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up door mode selects."""
    runtime = entry.runtime_data
    if not (runtime.can_control_doors and runtime.client.has(Capability.DOOR_MODES)):
        return
    coordinator = runtime.coordinator
    async_add_dynamic_entities(
        entry,
        async_add_entities,
        lambda snapshot: (DoorModeSelect(coordinator, door) for door in snapshot.doors.values()),
    )


class DoorModeSelect(UProxDoorEntity, SelectEntity):
    """Operating mode of a door."""

    _attr_translation_key = "mode"
    _attr_options = [mode.value for mode in DoorMode]

    @property
    def current_option(self) -> str:
        return self.item.mode.value

    async def async_select_option(self, option: str) -> None:
        await self.async_set_door_mode_and_wait(DoorMode(option))
