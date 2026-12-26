"""Describe U-Prox access events in the logbook."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.components.logbook import (
    LOGBOOK_ENTRY_ENTITY_ID,
    LOGBOOK_ENTRY_MESSAGE,
    LOGBOOK_ENTRY_NAME,
)
from homeassistant.core import Event, HomeAssistant, callback

from .const import DOMAIN, EVENT_ACCESS

# The event texts come from the server in the Home Assistant language already.
CARD_LABELS = {"uk": "картка"}


@callback
def async_describe_events(
    hass: HomeAssistant,
    async_describe_event: Callable[[str, str, Callable[[Event], dict[str, str]]], None],
) -> None:
    """Describe the access events: who passed where."""

    @callback
    def describe(event: Event) -> dict[str, str]:
        data: dict[str, Any] = event.data
        card_label = CARD_LABELS.get(hass.config.language.split("-")[0], "card")
        text = data.get("message") or data.get("category") or "event"
        who = [data["user"]] if data.get("user") else []
        if data.get("card"):
            who.append(f"{card_label} {data['card']}")
        entity = data.get("entity_id")
        return {
            **({LOGBOOK_ENTRY_ENTITY_ID: entity} if entity else {}),
            LOGBOOK_ENTRY_NAME: data.get("door")
            or data.get("access_point")
            or data.get("controller")
            or "U-Prox",
            LOGBOOK_ENTRY_MESSAGE: f"{text}: {', '.join(who)}" if who else text,
        }

    async_describe_event(DOMAIN, EVENT_ACCESS, describe)
