"""Access events in the logbook: who passed where."""

from __future__ import annotations

from http import HTTPStatus
from typing import Any
from unittest.mock import patch

from homeassistant.core import Event, HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.u_prox.const import DOMAIN, EVENT_ACCESS
from custom_components.u_prox.logbook import async_describe_events

from .common import DOOR_2_EVENT, entity_id, wait_for
from .fake_server import ENTRY_GRANTED, FakeUProxServer

PASS_MESSAGE = "Entry granted: Resident 1, card 5678"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock: Any, enable_custom_integrations: Any) -> None:
    """Start the recorder before Home Assistant, as the logbook needs it."""


def _describe(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, str]:
    described: list[Any] = []
    async_describe_events(hass, lambda *args: described.append(args))
    ((domain, event_type, describe),) = described
    assert (domain, event_type) == (DOMAIN, EVENT_ACCESS)
    return describe(Event(EVENT_ACCESS, data))


@pytest.mark.parametrize(
    ("language", "message"),
    [
        ("en", PASS_MESSAGE),
        ("uk", "Entry granted: Resident 1, картка 5678"),
    ],
)
async def test_describe_pass(hass: HomeAssistant, language: str, message: str) -> None:
    hass.config.language = language
    data = {"door": "Door 2", "message": "Entry granted", "user": "Resident 1", "card": "5678"}
    assert _describe(hass, data) == {"name": "Door 2", "message": message}


async def test_describe_controller_event(hass: HomeAssistant) -> None:
    """Events without a door, user or card (tamper, mains, ...)."""
    data = {"door": None, "controller": "Controller 2", "message": "Tamper alarm"}
    assert _describe(hass, data) == {"name": "Controller 2", "message": "Tamper alarm"}
    assert _describe(hass, {"category": "other"}) == {"name": "U-Prox", "message": "other"}


async def test_pass_in_logbook(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    loaded_entry: MockConfigEntry,
    fake_server: FakeUProxServer,
) -> None:
    """A pass is a logbook entry, and the cause of the door's event entity change."""
    # The logbook only needs the frontend for its panel; the frontend package
    # (home-assistant-frontend, 100+ MB) is not a test requirement.
    hass.config.components.add("frontend")
    with patch("homeassistant.components.logbook.frontend.async_register_built_in_panel"):
        assert await async_setup_component(hass, "logbook", {})
    start = dt_util.utcnow()

    event_entity = entity_id(hass, loaded_entry, "event", DOOR_2_EVENT)
    await fake_server.add_event(fake_server.new_event(Message=ENTRY_GRANTED))
    await wait_for(lambda: hass.states.get(event_entity).attributes.get("event_type") is not None)
    await async_wait_recording_done(hass)

    client = await hass_client()
    response = await client.get(f"/api/logbook/{start.isoformat()}")
    assert response.status == HTTPStatus.OK
    entries = await response.json()

    passes = [e for e in entries if e.get("domain") == DOMAIN]
    assert [(e["name"], e["message"], e["entity_id"]) for e in passes] == [
        ("Door 2", PASS_MESSAGE, event_entity)
    ]
    (change,) = [e for e in entries if e.get("entity_id") == event_entity and "domain" not in e]
    assert change["context_event_type"] == EVENT_ACCESS
    assert change["context_message"] == PASS_MESSAGE
