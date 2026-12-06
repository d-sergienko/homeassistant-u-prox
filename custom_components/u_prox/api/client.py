"""High-level U-Prox client used by the Home Assistant integration."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import json
import logging
from typing import Any

import aiohttp

from .detect import ServerInfo, detect_server
from .errors import (
    UProxConnectionError,
    UProxOperationNotFoundError,
    UProxUnsupportedError,
)
from .models import (
    AccessDirection,
    AccessEvent,
    AuthInfo,
    DoorMode,
    ItemKind,
    PushUpdate,
    Snapshot,
)
from .profiles import ApiProfile, Capability, select_profile
from .profiles.base import Request
from .signalr import HubMessageHandler, SignalRClient
from .transport import UProxTransport

_LOGGER = logging.getLogger(__name__)

HUB_NAME = "myhub"
HUB_MESSAGE = "onmessage"

type PushHandler = Callable[[PushUpdate], None]


class UProxClient:
    """Detects the API version, logs in and talks to the server."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        username: str,
        password_hash: str,
        *,
        language: str | None = None,
        profile: str | None = None,
    ) -> None:
        self.transport = UProxTransport(
            session, base_url, username, password_hash, language=language
        )
        self._profile_override = profile
        self._server: ServerInfo | None = None
        self._profile: ApiProfile | None = None

    @property
    def server(self) -> ServerInfo:
        """Return what was detected about the server."""
        if self._server is None:
            raise RuntimeError("connect() has not been called")
        return self._server

    @property
    def profile(self) -> ApiProfile:
        """Return the API profile in use."""
        if self._profile is None:
            raise RuntimeError("connect() has not been called")
        return self._profile

    @property
    def auth(self) -> AuthInfo | None:
        """Return the current session."""
        return self.transport.auth

    def has(self, capability: Capability) -> bool:
        """Return True if the server supports the capability."""
        return self._profile is not None and self._profile.has(capability)

    async def connect(self) -> AuthInfo:
        """Detect the server, choose the API profile and log in."""
        self._server = await detect_server(self.transport)
        self._profile = select_profile(self._server, self._profile_override)
        _LOGGER.debug(
            "Server %s: version %s, profile %s, capabilities %s",
            self.transport.base_url,
            self._server.version,
            self._profile.key,
            sorted(self._profile.capabilities),
        )
        try:
            return await self.transport.login()
        except UProxOperationNotFoundError as err:
            raise UProxConnectionError("The server is not a U-Prox web service") from err

    async def close(self) -> None:
        """Log out."""
        await self.transport.logout()

    async def fetch_snapshot(self, *, subscribe: bool = False) -> Snapshot:
        """Load all equipment. With ``subscribe`` also enable push updates."""
        profile = self.profile
        kinds = [ItemKind.CONTROLLER, ItemKind.DOOR]
        if profile.has(Capability.INPUTS):
            kinds.append(ItemKind.INPUT)
        if profile.has(Capability.OUTPUTS):
            kinds.append(ItemKind.OUTPUT)
        snapshot = Snapshot()
        for kind in kinds:
            response = await self.transport.call(*profile.list_request(kind, subscribe=subscribe))
            snapshot.apply(profile.parse_list(kind, response))
        return snapshot

    async def fetch_latest_event_token(self) -> int:
        """Return the token of the newest event (0 if the log is empty)."""
        response = await self._call(Capability.EVENTS, self.profile.latest_event_request())
        return self.profile.latest_event_token(response)

    async def fetch_events(
        self, *, after_token: int, limit: int = 200, subscribe: bool = False
    ) -> list[AccessEvent]:
        """Return up to ``limit`` events newer than ``after_token``, oldest first."""
        response = await self._call(
            Capability.EVENTS,
            self.profile.events_request(after_token=after_token, limit=limit, subscribe=subscribe),
        )
        return self.profile.parse_events(response)

    async def set_door_mode(self, door_token: int, mode: DoorMode) -> None:
        """Switch a door to Normal, Blocked or Free pass."""
        await self._call(Capability.DOOR_MODES, self.profile.door_mode_request(door_token, mode))

    async def set_all_doors_mode(self, mode: DoorMode) -> None:
        """Switch every door to a mode."""
        await self._call(Capability.ALL_DOORS, self.profile.all_doors_request(mode))

    async def door_access(self, door_token: int, direction: AccessDirection) -> None:
        """Let one person in or out."""
        await self._call(
            Capability.DOOR_ACCESS, self.profile.door_access_request(door_token, direction)
        )

    async def set_output(self, controller_token: int, index: int, active: bool) -> None:
        """Switch a controller output (relay) on or off."""
        await self._call(
            Capability.OUTPUT_CONTROL, self.profile.output_request(controller_token, index, active)
        )

    def create_push_connection(self, on_update: PushHandler) -> SignalRClient:
        """Return a (not yet connected) SignalR connection to the U-Prox hub."""
        self._require(Capability.PUSH)

        def handle(method: str, args: list[Any]) -> None:
            if method.lower() != HUB_MESSAGE or not args:
                return
            payload = args[0]
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except ValueError:
                    _LOGGER.debug("Ignoring a non-JSON hub message: %.200s", payload)
                    return
            if isinstance(payload, Mapping):
                update = self.profile.parse_push(payload)
                if update:
                    on_update(update)

        handler: HubMessageHandler = handle
        return SignalRClient(
            self.transport.http_session, self.transport.base_url, HUB_NAME, handler
        )

    async def subscribe_push(self, connection: SignalRClient) -> None:
        """Register the current session on the hub (before enabling subscriptions)."""
        sid = await self.transport.ensure_session()
        await connection.invoke("Subscribe", sid)

    async def _call(self, capability: Capability, request: Request) -> dict[str, Any]:
        """Send a request the capability provides."""
        self._require(capability)
        return await self.transport.call(*request)

    def _require(self, capability: Capability) -> None:
        if not self.has(capability):
            raise UProxUnsupportedError(f"The server does not support {capability.value}")
