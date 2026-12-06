"""Switches for free controller outputs (relays). Disabled by default."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import ItemKind
from .coordinator import UProxConfigEntry
from .entity import UProxIoEntity, async_add_dynamic_entities, io_items, is_output_switch

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UProxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up output switches."""
    coordinator = entry.runtime_data.coordinator
    client = entry.runtime_data.client
    async_add_dynamic_entities(
        entry,
        async_add_entities,
        lambda snapshot: (
            OutputSwitch(coordinator, output)
            for output in io_items(snapshot, ItemKind.OUTPUT)
            if is_output_switch(client, output)
        ),
    )


class OutputSwitch(UProxIoEntity, SwitchEntity):
    """A free relay of a controller."""

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._switch(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._switch(False)

    async def _switch(self, active: bool) -> None:
        item = self.item
        await self.async_run_command(
            self.coordinator.client.set_output(item.controller_token, item.index, active)
        )
        if not self.coordinator.push_connected:
            await self.coordinator.async_request_refresh()
