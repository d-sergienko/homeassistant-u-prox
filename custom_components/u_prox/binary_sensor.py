"""Binary sensors: push connection, controller alarms, door state, inputs, outputs."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import ItemKind, Snapshot
from .coordinator import UProxConfigEntry
from .entity import (
    UProxDescribedEntity,
    UProxDoorEntity,
    UProxEntityDescription,
    UProxHubEntity,
    UProxIoEntity,
    async_add_dynamic_entities,
    io_items,
    is_output_switch,
)

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class UProxBinarySensorDescription(BinarySensorEntityDescription, UProxEntityDescription):
    """Description of a binary sensor of a controller or of a door."""


BINARY_SENSORS: tuple[UProxBinarySensorDescription, ...] = (
    UProxBinarySensorDescription(
        key="connected",
        translation_key="connected",
        kind=ItemKind.CONTROLLER,
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda controller: controller.connected,
    ),
    UProxBinarySensorDescription(
        key="tamper",
        kind=ItemKind.CONTROLLER,
        device_class=BinarySensorDeviceClass.TAMPER,
        value_fn=lambda controller: controller.tamper,
    ),
    UProxBinarySensorDescription(
        key="mains_failure",
        translation_key="mains_failure",
        kind=ItemKind.CONTROLLER,
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=lambda controller: controller.mains_failure,
        exists_fn=lambda controller: controller.mains_controlled,
    ),
    # Disabled by default: many doors report no door contact.
    UProxBinarySensorDescription(
        key="open",
        kind=ItemKind.DOOR,
        device_class=BinarySensorDeviceClass.DOOR,
        entity_registry_enabled_default=False,
        value_fn=lambda door: door.is_open,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UProxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up binary sensors."""
    coordinator = entry.runtime_data.coordinator
    client = entry.runtime_data.client
    async_add_entities([PushConnectedBinarySensor(coordinator)])

    def build(snapshot: Snapshot) -> Iterator[Entity]:
        yield from UProxBinarySensor.build(coordinator, snapshot, BINARY_SENSORS)
        for door in snapshot.doors.values():
            if snapshot.lock_output_for_door(door.token) is not None:
                yield LockReleasedBinarySensor(coordinator, door)
        for item in io_items(snapshot, ItemKind.INPUT):
            yield InputBinarySensor(coordinator, item)
        for output in io_items(snapshot, ItemKind.OUTPUT):
            # Door lock relays are shown on the door; free relays are switches.
            if not output.is_door_lock and not is_output_switch(client, output):
                yield OutputBinarySensor(coordinator, output)

    async_add_dynamic_entities(entry, async_add_entities, build)


class PushConnectedBinarySensor(UProxHubEntity, BinarySensorEntity):
    """Whether the push connection to the server is up."""

    _attr_translation_key = "push"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self.coordinator.push_connected


class UProxBinarySensor(UProxDescribedEntity, BinarySensorEntity):
    """A binary sensor of a controller or of a door."""

    entity_description: UProxBinarySensorDescription

    @property
    def is_on(self) -> bool:
        return self.value


class LockReleasedBinarySensor(UProxDoorEntity, BinarySensorEntity):
    """On while the lock relay of the door is energized (lock released)."""

    _attr_translation_key = "lock_released"
    _attr_device_class = BinarySensorDeviceClass.LOCK

    @property
    def is_on(self) -> bool | None:
        output = self.coordinator.data.lock_output_for_door(self._token)
        return output.is_active if output else None


class InputBinarySensor(UProxIoEntity, BinarySensorEntity):
    """A controller input: on when it is not in its normal state."""


class OutputBinarySensor(UProxIoEntity, BinarySensorEntity):
    """A controller output that cannot be controlled from Home Assistant."""

    _attr_device_class = BinarySensorDeviceClass.POWER
