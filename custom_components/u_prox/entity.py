"""Base entities of the U-Prox integration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Iterator
from dataclasses import dataclass
import logging
from typing import Any, Self

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import (
    Capability,
    DeviceInput,
    DeviceOutput,
    Door,
    DoorMode,
    Item,
    ItemKind,
    Snapshot,
    UProxClient,
    UProxError,
    UProxUnsupportedError,
)
from .const import DOMAIN
from .coordinator import (
    Identifier,
    UProxConfigEntry,
    UProxCoordinator,
    hub_identifier,
    item_identifier,
    item_key,
)

_LOGGER = logging.getLogger(__name__)


@callback
def async_add_dynamic_entities(
    entry: UProxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    build: Callable[[Snapshot], Iterable[Entity]],
) -> None:
    """Add entities now and whenever new equipment appears on the server.

    ``build`` returns the entities the snapshot calls for; those added already
    (by unique id) are left out.
    """
    coordinator = entry.runtime_data.coordinator
    known: set[str | None] = set()

    @callback
    def add_new() -> None:
        new_entities = [e for e in build(coordinator.data) if e.unique_id not in known]
        known.update(entity.unique_id for entity in new_entities)
        if new_entities:
            async_add_entities(new_entities)

    add_new()
    entry.async_on_unload(coordinator.async_add_listener(add_new))


def io_items(snapshot: Snapshot, kind: ItemKind) -> Iterator[DeviceInput | DeviceOutput]:
    """Return the inputs or the outputs of the controllers the server has."""
    collection: dict[int, DeviceInput | DeviceOutput] = snapshot.collection(kind)
    return (item for item in collection.values() if item.controller_token in snapshot.controllers)


def is_output_switch(client: UProxClient, output: DeviceOutput) -> bool:
    """Return True if the output is a switch: a free relay the server lets us control."""
    return client.has(Capability.OUTPUT_CONTROL) and output.usage == DeviceOutput.USAGE_FREE


@dataclass(frozen=True, kw_only=True)
class UProxEntityDescription(EntityDescription):
    """An entity whose state is a value of a controller or of a door."""

    kind: ItemKind
    value_fn: Callable[[Any], Any]
    exists_fn: Callable[[Any], bool] = lambda _: True


class UProxEntity(CoordinatorEntity[UProxCoordinator]):
    """Base of all U-Prox entities: ``key`` is unique within the device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: UProxCoordinator, device: Identifier, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{device[1]}_{key}"
        self._attr_device_info = DeviceInfo(identifiers={device})

    async def async_run_command(self, command: Awaitable[Any]) -> None:
        """Run an API command, translating errors for the user."""
        try:
            await command
        except UProxError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=(
                    "not_supported" if isinstance(err, UProxUnsupportedError) else "command_failed"
                ),
                translation_placeholders={"error": str(err)},
            ) from err


class UProxHubEntity(UProxEntity):
    """Entity of the server itself; its translation key is its key."""

    def __init__(self, coordinator: UProxCoordinator) -> None:
        super().__init__(
            coordinator, hub_identifier(coordinator.config_entry), self.translation_key
        )


class UProxItemEntity[T: Item](UProxEntity):
    """Entity of an item of the snapshot; unavailable once the server has no such item.

    The device is the item's own unless another one is given.
    """

    def __init__(
        self, coordinator: UProxCoordinator, item: T, key: str, device: Identifier | None = None
    ) -> None:
        super().__init__(
            coordinator,
            device or item_identifier(coordinator.config_entry, item.kind, item.token),
            key,
        )
        self._kind = item.kind
        self._token = item.token

    @property
    def item(self) -> T:
        """Return the item. Home Assistant reads states only of available entities."""
        return self.coordinator.data.collection(self._kind)[self._token]

    @property
    def available(self) -> bool:
        return super().available and self._token in self.coordinator.data.collection(self._kind)


class UProxDescribedEntity(UProxItemEntity[Any]):
    """Entity of a controller or of a door, made by its description."""

    entity_description: UProxEntityDescription

    def __init__(
        self, coordinator: UProxCoordinator, description: UProxEntityDescription, item: Item
    ) -> None:
        super().__init__(coordinator, item, description.key)
        self.entity_description = description

    @property
    def value(self) -> Any:
        """Return the described value of the item."""
        return self.entity_description.value_fn(self.item)

    @classmethod
    def build(
        cls,
        coordinator: UProxCoordinator,
        snapshot: Snapshot,
        descriptions: Iterable[UProxEntityDescription],
    ) -> Iterator[Self]:
        """Return the entities of every description for every item it exists for."""
        for description in descriptions:
            for item in snapshot.collection(description.kind).values():
                if description.exists_fn(item):
                    yield cls(coordinator, description, item)


class UProxDoorEntity(UProxItemEntity[Door]):
    """Entity of a door; its translation key is its key."""

    def __init__(self, coordinator: UProxCoordinator, door: Door) -> None:
        super().__init__(coordinator, door, self.translation_key)

    async def async_set_door_mode_and_wait(self, mode: DoorMode) -> None:
        """Switch the door mode and wait for the server to confirm it."""
        await self.async_run_command(self.coordinator.client.set_door_mode(self._token, mode))
        if not await self.coordinator.async_wait_for_door(
            self._token, lambda door: door.mode == mode
        ):
            _LOGGER.warning(
                "%s: the server accepted the %s mode but the door has not switched yet",
                self.entity_id,
                mode,
            )


class UProxIoEntity(UProxItemEntity[DeviceInput | DeviceOutput]):
    """A controller input or output, shown on the controller. Disabled by default."""

    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: UProxCoordinator, item: DeviceInput | DeviceOutput) -> None:
        super().__init__(
            coordinator,
            item,
            item_key(item.kind, item.token),
            item_identifier(coordinator.config_entry, ItemKind.CONTROLLER, item.controller_token),
        )
        if item.caption and item.caption not in item.name:
            self._attr_name = f"{item.name} ({item.caption})"
        else:
            self._attr_name = item.name or item.caption

    @property
    def is_on(self) -> bool:
        return self.item.is_active

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        item = self.item
        return {
            "raw_state": item.hardware_state,
            "usage": item.usage,
            "connected_to": item.connected_to_name or None,
        }
