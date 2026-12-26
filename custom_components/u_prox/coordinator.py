"""Data coordinator: snapshot of the equipment, push updates and access events."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    AccessEvent,
    Capability,
    Door,
    ItemKind,
    PushUpdate,
    Snapshot,
    UProxAuthError,
    UProxClient,
    UProxError,
)
from .const import (
    COMMAND_CONFIRM_TIMEOUT,
    CONF_RESYNC_INTERVAL,
    CONF_SCAN_INTERVAL,
    DEFAULT_RESYNC_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EVENT_ACCESS,
    MAX_CATCHUP_EVENTS,
    event_category,
    signal_access_event,
)

if TYPE_CHECKING:
    from .push import UProxPushManager

_LOGGER = logging.getLogger(__name__)


@dataclass
class UProxRuntimeData:
    """Objects kept for a loaded config entry."""

    client: UProxClient
    coordinator: UProxCoordinator
    push: UProxPushManager | None
    can_control_doors: bool


type UProxConfigEntry = ConfigEntry[UProxRuntimeData]


type Identifier = tuple[str, str]


def item_key(kind: ItemKind, token: int) -> str:
    """Return the key of an item, unique within the server."""
    return f"{kind.name.lower()}_{token}"


def hub_identifier(entry: ConfigEntry) -> Identifier:
    """Return the device registry identifier of the server."""
    return (DOMAIN, entry.entry_id)


def item_identifier(entry: ConfigEntry, kind: ItemKind, token: int) -> Identifier:
    """Return the device registry identifier of a controller or a door."""
    return (DOMAIN, f"{entry.entry_id}_{item_key(kind, token)}")


type DoorPredicate = Callable[[Door], bool]


class UProxCoordinator(DataUpdateCoordinator[Snapshot]):
    """Keeps the snapshot of one U-Prox server up to date."""

    config_entry: UProxConfigEntry

    def __init__(self, hass: HomeAssistant, entry: UProxConfigEntry, client: UProxClient) -> None:
        self._scan_interval = timedelta(
            seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        )
        self._resync_interval = timedelta(
            minutes=entry.options.get(CONF_RESYNC_INTERVAL, DEFAULT_RESYNC_INTERVAL)
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=self._scan_interval,
            always_update=False,
        )
        self.client = client
        self.push_connected = False
        self.last_event_token: int | None = None
        self._door_waiters: dict[int, list[tuple[DoorPredicate, asyncio.Future[bool]]]] = {}
        self._unsub_resync: Callable[[], None] | None = None

    # Refresh -------------------------------------------------------------------

    async def _async_update_data(self) -> Snapshot:
        try:
            snapshot = await self.client.fetch_snapshot(subscribe=self.push_connected)
            if not self.push_connected:
                self._process_events(await self._fetch_new_events(subscribe=False))
        except UProxAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except UProxError as err:
            raise UpdateFailed(f"Error talking to the U-Prox server: {err}") from err
        return snapshot

    async def _fetch_new_events(self, *, subscribe: bool) -> list[AccessEvent]:
        """Return the events after the last one seen (the first call starts at the newest)."""
        if not self.client.has(Capability.EVENTS):
            return []
        if self.last_event_token is None:
            self.last_event_token = await self.client.fetch_latest_event_token()
        return await self.client.fetch_events(
            after_token=self.last_event_token, limit=MAX_CATCHUP_EVENTS, subscribe=subscribe
        )

    async def async_resubscribe(self) -> None:
        """Enable push subscriptions; called after the hub ``Subscribe``.

        The subscribing list requests also return a full snapshot, and the
        event request returns the events missed while push was down.
        """
        snapshot = await self.client.fetch_snapshot(subscribe=True)
        missed = await self._fetch_new_events(subscribe=True)
        self.async_set_updated_data(snapshot)
        self._process_events(missed)

    @callback
    def set_push_connected(self, connected: bool) -> None:
        """Switch between push (periodic resync only) and polling."""
        if connected == self.push_connected:
            return
        self.push_connected = connected
        self._stop_resync()
        if connected:
            self.update_interval = None
            self._unsub_resync = async_track_time_interval(
                self.hass, self._async_resync, self._resync_interval
            )
        else:
            self.update_interval = self._scan_interval
            self.hass.async_create_task(self.async_request_refresh())
        self.async_update_listeners()

    async def _async_resync(self, _now: Any) -> None:
        await self.async_request_refresh()

    async def async_shutdown(self) -> None:
        """Stop timers."""
        self._stop_resync()
        await super().async_shutdown()

    def _stop_resync(self) -> None:
        if self._unsub_resync is not None:
            self._unsub_resync()
            self._unsub_resync = None

    @callback
    def async_update_listeners(self) -> None:
        """Wake the commands waiting for a door state, then update the entities."""
        for token, waiters in self._door_waiters.items():
            for predicate, future in waiters:
                if not future.done() and self._door_is(token, predicate):
                    future.set_result(True)
        super().async_update_listeners()

    # Push ----------------------------------------------------------------------

    @callback
    def handle_push(self, update: PushUpdate) -> None:
        """Apply one push message from the server."""
        if update.items:
            snapshot = self.data.copy()
            for items in update.items.values():
                snapshot.apply(items)
            self.async_set_updated_data(snapshot)
        if update.events:
            self._process_events(update.events)
        if update.version:
            known = self.client.server.version
            if known and update.version != known:
                _LOGGER.info(
                    "U-Prox server version changed from %s to %s, reloading",
                    known,
                    update.version,
                )
                self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

    # Events --------------------------------------------------------------------

    @callback
    def _process_events(self, events: list[AccessEvent]) -> None:
        for event in events:  # oldest first
            if self.last_event_token is not None and event.token <= self.last_event_token:
                continue
            self.last_event_token = event.token
            self._fire_event(event)

    @callback
    def _fire_event(self, event: AccessEvent) -> None:
        door = self.data.door_for_access_point(event.sender_token) if self.data else None
        category = event_category(event.message_code, event.access_granted)
        # The door's device, else the controller's (tamper, mains, ... events).
        if door is not None:
            identifier = item_identifier(self.config_entry, ItemKind.DOOR, door.token)
            platform, key = Platform.EVENT, "access"
        else:
            identifier = item_identifier(
                self.config_entry, ItemKind.CONTROLLER, event.controller_token
            )
            platform, key = Platform.SENSOR, "health"
        device = dr.async_get(self.hass).async_get_device_by_identifier(
            identifier, self.config_entry.entry_id
        )
        device_id = device.id if device else None
        direction = door.direction_of(event.sender_token) if door else None
        data: dict[str, Any] = {
            "entry_id": self.config_entry.entry_id,
            "event_token": event.token,
            "issued": event.issued.isoformat() if event.issued else None,
            "category": category,
            "message_code": event.message_code,
            "message": event.message_name,
            "access_granted": event.access_granted,
            "door_token": door.token if door else None,
            "door": door.name if door else None,
            "device_id": device_id,
            # The logbook filters by integration through entity ids.
            "entity_id": er.async_get(self.hass).async_get_entity_id(
                platform, DOMAIN, f"{identifier[1]}_{key}"
            ),
            "direction": direction.value if direction else None,
            "access_point_token": event.sender_token,
            "access_point": event.sender_name or None,
            "controller_token": event.controller_token,
            "controller": event.controller_name or None,
            "user": event.user_name or None,
            "card": event.card or None,
            "department": event.department_name or None,
        }
        # The event entity is updated in the same context, so the logbook shows
        # this event as the cause of its state change.
        context = Context()
        self.hass.bus.async_fire(EVENT_ACCESS, data, context=context)
        if door is not None:
            async_dispatcher_send(
                self.hass,
                signal_access_event(self.config_entry.entry_id),
                door.token,
                category,
                data,
                context,
            )

    # Commands ------------------------------------------------------------------

    async def async_wait_for_door(
        self, token: int, predicate: DoorPredicate, timeout: float | None = None
    ) -> bool:
        """Wait until the door state satisfies ``predicate``.

        Without push the snapshot is refreshed once instead.
        """
        if self._door_is(token, predicate):
            return True
        if not self.push_connected:
            await self.async_refresh()
            return self._door_is(token, predicate)

        future: asyncio.Future[bool] = self.hass.loop.create_future()
        waiter = (predicate, future)
        self._door_waiters.setdefault(token, []).append(waiter)
        try:
            async with asyncio.timeout(timeout or COMMAND_CONFIRM_TIMEOUT):
                return await future
        except TimeoutError:
            await self.async_request_refresh()
            return False
        finally:
            waiters = self._door_waiters.get(token, [])
            if waiter in waiters:
                waiters.remove(waiter)
            if not waiters:
                self._door_waiters.pop(token, None)

    def _door_is(self, token: int, predicate: DoorPredicate) -> bool:
        door = self.data.doors.get(token)
        return door is not None and predicate(door)
