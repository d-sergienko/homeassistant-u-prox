"""Helpers shared by the tests."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.u_prox.const import DOMAIN

from .fake_server import CONTROLLER_2, DOOR_1, DOOR_2, FREE_RELAY

# The setup_entry fixture: sets the entry up.
type SetupEntry = Callable[[], Awaitable[MockConfigEntry]]

# Unique ids of entities, after the entry id.
DOOR_1_MODE = f"door_{DOOR_1}_mode"
DOOR_2_MODE = f"door_{DOOR_2}_mode"
DOOR_2_ACCESS_IN = f"door_{DOOR_2}_access_in"
DOOR_2_EVENT = f"door_{DOOR_2}_access"
FREE_RELAY_SWITCH = f"controller_{CONTROLLER_2}_output_{FREE_RELAY}"


async def wait_for(predicate: Callable[[], bool], timeout: float = 5) -> None:
    """Wait until ``predicate`` holds, letting the event loop run."""
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


async def wait_push(entry: MockConfigEntry) -> None:
    """Wait until the entry's push connection is up."""
    await wait_for(lambda: entry.runtime_data.coordinator.push_connected)


def find_entity(
    hass: HomeAssistant, entry: MockConfigEntry, platform: str, suffix: str
) -> str | None:
    """Return the id of the entity whose unique id is ``<entry id>_<suffix>``, if any."""
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{entry.entry_id}_{suffix}")


def entity_id(hass: HomeAssistant, entry: MockConfigEntry, platform: str, suffix: str) -> str:
    """Return the id of the entity whose unique id is ``<entry id>_<suffix>``."""
    found = find_entity(hass, entry, platform, suffix)
    assert found is not None, f"no {platform} entity {suffix}"
    return found
