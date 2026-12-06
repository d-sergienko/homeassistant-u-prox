"""Life cycle of the SignalR push connection: connect, subscribe, reconnect."""

from __future__ import annotations

import asyncio
import contextlib
from enum import Enum, auto
import logging

from homeassistant.core import HomeAssistant, callback

from .api import AuthInfo, SignalRClient, UProxAuthError, UProxClient, UProxError
from .const import PUSH_RECONNECT_MAX, PUSH_RECONNECT_MIN
from .coordinator import UProxConfigEntry, UProxCoordinator

_LOGGER = logging.getLogger(__name__)


class _Result(Enum):
    """How one push connection ended."""

    FAILED = auto()  # could not be opened
    LOST = auto()  # was up, then closed
    RESTART = auto()  # closed by us for a new session: reconnect at once


class UProxPushManager:
    """Keeps a push connection to the server and feeds the coordinator."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: UProxConfigEntry,
        client: UProxClient,
        coordinator: UProxCoordinator,
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._client = client
        self._coordinator = coordinator
        self._task: asyncio.Task[None] | None = None
        self._connection: SignalRClient | None = None
        self._stopping = False
        self._was_connected = False
        self._failures = 0

    @callback
    def start(self) -> None:
        """Start the background connection loop."""
        self._task = self._entry.async_create_background_task(
            self._hass, self._run(), f"u_prox push {self._entry.title}"
        )

    async def stop(self) -> None:
        """Stop the loop and close the connection."""
        self._stopping = True
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._connection is not None:
            await self._connection.close()
            self._connection = None

    async def _run(self) -> None:
        delay = PUSH_RECONNECT_MIN
        while not self._stopping:
            result = await self._connect_once()
            if self._stopping:
                break
            if result is _Result.RESTART:
                continue
            if result is _Result.LOST:
                delay = PUSH_RECONNECT_MIN
            await asyncio.sleep(delay)
            delay = min(delay * 2, PUSH_RECONNECT_MAX)

    async def _connect_once(self) -> _Result:
        """Run one connection until it is closed."""
        connection = self._client.create_push_connection(self._coordinator.handle_push)
        self._connection = connection
        connected = False
        renewed = False

        @callback
        def session_renewed(_auth: AuthInfo) -> None:
            # The hub subscription belongs to the old UserSID: start over at once.
            nonlocal renewed
            if connected:
                renewed = True
                _LOGGER.debug("Session renewed, restarting the push connection")
                self._hass.async_create_task(connection.close())

        remove_listener = self._client.transport.add_session_listener(session_renewed)
        try:
            await connection.connect()
            await self._client.subscribe_push(connection)
            await self._coordinator.async_resubscribe()
            connected = True
            self._failures = 0
            self._coordinator.set_push_connected(True)
            if self._was_connected:
                _LOGGER.info("Push connection to %s restored", self._entry.title)
            else:
                _LOGGER.debug("Push connection to %s established", self._entry.title)
            self._was_connected = True
            await connection.wait_closed()
            if not self._stopping and not renewed:
                _LOGGER.warning(
                    "Push connection to %s lost (%s), reconnecting",
                    self._entry.title,
                    connection.close_reason,
                )
        except UProxAuthError:
            _LOGGER.debug("Push: authentication failed, leaving it to the coordinator")
        except UProxError as err:
            self._failures += 1
            log = _LOGGER.warning if self._failures == 1 else _LOGGER.debug
            log("Cannot open the push connection to %s: %s", self._entry.title, err)
        finally:
            remove_listener()
            if not self._stopping and not renewed:
                self._coordinator.set_push_connected(False)
            await connection.close()
            if self._connection is connection:
                self._connection = None
        if renewed:
            return _Result.RESTART
        return _Result.LOST if connected else _Result.FAILED
