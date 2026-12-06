"""Access events of a door (granted, denied, passage, ...)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import Capability
from .const import EVENT_CATEGORIES, signal_access_event
from .coordinator import UProxConfigEntry
from .entity import UProxDoorEntity, async_add_dynamic_entities

PARALLEL_UPDATES = 0

# Event data copied to the event entity attributes.
EVENT_ATTRIBUTES = (
    "message",
    "message_code",
    "access_granted",
    "direction",
    "user",
    "card",
    "department",
    "issued",
    "access_point",
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UProxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up door event entities."""
    runtime = entry.runtime_data
    if not runtime.client.has(Capability.EVENTS):
        return
    coordinator = runtime.coordinator
    async_add_dynamic_entities(
        entry,
        async_add_entities,
        lambda snapshot: (DoorAccessEvent(coordinator, door) for door in snapshot.doors.values()),
    )


class DoorAccessEvent(UProxDoorEntity, EventEntity):
    """Access events of one door."""

    _attr_translation_key = "access"
    _attr_event_types = list(EVENT_CATEGORIES)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_access_event(self.coordinator.config_entry.entry_id),
                self._handle_access_event,
            )
        )

    @callback
    def _handle_access_event(
        self, door_token: int, category: str, data: dict[str, Any], context: Context
    ) -> None:
        if door_token != self._token:
            return
        self.async_set_context(context)
        self._trigger_event(category, {key: data.get(key) for key in EVENT_ATTRIBUTES})
        self.async_write_ha_state()
