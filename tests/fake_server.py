"""A fake U-Prox Web server (JSON API + SignalR hub) for tests."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer

from custom_components.u_prox.api import DoorMode, password_hash
from custom_components.u_prox.api.models import (
    DOOR_STATE_BLOCKED,
    DOOR_STATE_FREE_PASS,
    DOOR_STATE_OPEN_MASK,
)
from custom_components.u_prox.api.profiles.base import (
    ACCESS_OPERATIONS,
    ALL_DOORS_OPERATIONS,
    DOOR_MODE_OPERATIONS,
    LIST_OPERATIONS,
    OUTPUT_OPERATIONS,
)
from custom_components.u_prox.const import RIGHTS_DOOR_CONTROL

FIXTURES = Path(__file__).parent / "fixtures"

HOST = "127.0.0.1"
USERNAME = "operator"
PASSWORD = "secret"

# Equipment of the recorded server.
CONTROLLER_1 = 100
DOOR_1 = 120  # no exit reader
DOOR_2 = 220
CONTROLLER_2 = 200
LOCK_RELAY = 211
FREE_RELAY = 212

ENTRY_GRANTED = {"Token": 205, "Name": "Entry granted", "AccessGranted": True, "Code": 8}

LIST_KEYS = {operation: kind.value for kind, operation in LIST_OPERATIONS.items()}
MODE_BITS = {
    DoorMode.NORMAL: 0,
    DoorMode.BLOCKED: DOOR_STATE_BLOCKED,
    DoorMode.FREE_PASS: DOOR_STATE_FREE_PASS,
}
DOOR_MODE_BITS = {DOOR_MODE_OPERATIONS[mode]: bits for mode, bits in MODE_BITS.items()}
ALL_DOORS_BITS = {ALL_DOORS_OPERATIONS[mode]: bits for mode, bits in MODE_BITS.items()}
OUTPUT_STATES = {operation: int(active) for active, operation in OUTPUT_OPERATIONS.items()}


def load_fixture(version: str = "v1_6") -> dict[str, Any]:
    """Return the recorded server data of an API version."""
    return json.loads((FIXTURES / version / "server.json").read_text(encoding="utf-8"))


class FakeUProxServer:
    """Behaves like U-Prox Web 1.6 as far as the integration is concerned."""

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self.data = copy.deepcopy(data or load_fixture())
        self.version: str | None = self.data["version"]
        self.operations: set[str] = set(self.data["operations"])
        self.help_enabled = True
        self.push_enabled = True
        # Seconds to delay the push of door changes (after the command response),
        # None to apply nothing at all (a command the hardware ignores).
        self.door_push_delay: float | None = 0
        # Operations that fail with an API error code.
        self.fail_ops: dict[str, int] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self.credentials: dict[str, bool] = dict(self.data["authenticate"]["Credentials"])
        self.password_hash = password_hash(PASSWORD)
        self.sessions: set[str] = set()
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.subscriptions: set[str] = set()
        self.hub_sessions: list[str] = []
        self.websockets: list[web.WebSocketResponse] = []
        self._next_sid = 1000
        self._server: TestServer | None = None

        app = web.Application()
        app.router.add_post("/json/{op}", self._json)
        app.router.add_get("/json/help", self._help)
        app.router.add_get("/signalr/negotiate", self._negotiate)
        app.router.add_get("/signalr/connect", self._connect)
        app.router.add_get("/signalr/start", self._start)
        app.router.add_post("/signalr/abort", self._abort)
        self.app = app

    # Life cycle ----------------------------------------------------------------

    async def start(self) -> None:
        self._server = TestServer(self.app, host=HOST)
        await self._server.start_server()

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        for ws in list(self.websockets):
            await ws.close()
        if self._server is not None:
            await self._server.close()

    @property
    def port(self) -> int:
        assert self._server is not None and self._server.port is not None
        return self._server.port

    @property
    def connection(self) -> dict[str, Any]:
        """Return the connection settings of the server, as entered in the config flow."""
        return {"host": HOST, "port": self.port, "ssl": False, "verify_ssl": True}

    @property
    def latest_event_token(self) -> int:
        return max(event["Token"] for event in self.data["Event"])

    # Helpers for tests ---------------------------------------------------------

    def ops_called(self, operation: str) -> list[dict[str, Any]]:
        """Return the bodies of all calls of an operation."""
        return [body for op, body in self.calls if op == operation]

    def tokens_called(self, operation: str) -> list[int]:
        """Return the ``Token`` of all calls of a door operation."""
        return [body["Token"] for body in self.ops_called(operation)]

    def deny_door_control(self) -> None:
        """Take the door control rights from the user."""
        for right in RIGHTS_DOOR_CONTROL:
            self.credentials[right] = False

    def new_event(self, **changes: Any) -> dict[str, Any]:
        """Return a copy of the first recorded event with the next token."""
        event = copy.deepcopy(self.data["Event"][0])
        event["Token"] = self.latest_event_token + 1
        event.update(changes)
        return event

    def expire_sessions(self) -> None:
        """Forget all sessions, like a server restart."""
        self.sessions.clear()

    def door(self, token: int) -> dict[str, Any]:
        return next(door for door in self.data["Door"] if door["Token"] == token)

    def output(self, token: int) -> dict[str, Any]:
        return next(item for item in self.data["DeviceOutput"] if item["Token"] == token)

    async def push(self, payload: dict[str, Any]) -> None:
        """Send an ``onMessage`` to every hub client."""
        frame = json.dumps(
            {"C": "d-1", "M": [{"H": "MyHub", "M": "onMessage", "A": [json.dumps(payload)]}]}
        )
        for ws in list(self.websockets):
            if not ws.closed:
                await ws.send_str(frame)

    async def push_items(self, key: str, items: list[dict[str, Any]]) -> None:
        if key in self.subscriptions:
            await self.push({key: items, "NextToken": 0, "UserSID": "x"})

    async def add_event(self, event: dict[str, Any]) -> None:
        self.data["Event"].append(event)
        if "Event" in self.subscriptions:
            await self.push({"Event": [event], "NextToken": event["Token"] + 1})

    # JSON API ------------------------------------------------------------------

    async def _json(self, request: web.Request) -> web.StreamResponse:
        op = request.match_info["op"]
        try:
            body = await request.json()
        except ValueError:
            body = {}
        self.calls.append((op, body))

        known = op in self.operations or op == "VersionGet"
        if op == "VersionGet" and self.version is None:
            known = False
        if not known:
            raise web.HTTPTemporaryRedirect("/json/help")

        if op == "VersionGet":
            return web.json_response({"Version": self.version})
        if op == "Authenticate":
            return self._authenticate(body)
        if body.get("UserSID") not in self.sessions:
            return web.json_response(
                {"code": 1, "message": "User is not authenticated \\ Acs.Web.Interface.Error \\ "},
                status=500,
            )
        if op in self.fail_ops:
            return web.json_response(
                {"code": self.fail_ops[op], "message": f"{op} failed \\ Acs.Web.Interface.Error"},
                status=500,
            )
        if op == "Logout":
            self.sessions.discard(body["UserSID"])
            return web.json_response({})
        if op in LIST_KEYS:
            key = LIST_KEYS[op]
            if body.get("SubscriptionEnabled"):
                self.subscriptions.add(key)
            return web.json_response({key: self.data[key], "NextToken": 0})
        if op == "EventGetList":
            return self._events(body)
        if op in DOOR_MODE_BITS:
            await self._set_door_mode([body["Token"]], DOOR_MODE_BITS[op])
            return web.json_response({})
        if op in ALL_DOORS_BITS:
            tokens = [door["Token"] for door in self.data["Door"]]
            await self._set_door_mode(tokens, ALL_DOORS_BITS[op])
            return web.json_response({})
        if op in ACCESS_OPERATIONS.values():
            return web.json_response({})
        if op in OUTPUT_STATES:
            for output in self.data["DeviceOutput"]:
                if (
                    output["DeviceToken"] == body["DeviceToken"]
                    and output["DeviceIndex"] == body["OutputIndex"]
                ):
                    output["HardwareState"] = OUTPUT_STATES[op]
                    output["ModificationStatus"] = 1
                    await self.push_items("DeviceOutput", [output])
            return web.json_response({})
        return web.json_response({"code": 1000, "message": f"{op} is not faked"}, status=500)

    def _authenticate(self, body: dict[str, Any]) -> web.Response:
        if body.get("UserName") != USERNAME or body.get("PasswordHash") != self.password_hash:
            return web.json_response(
                {"Credentials": None, "Language": "", "UserSID": "", "UserToken": 0}
            )
        self._next_sid += 1
        sid = str(self._next_sid)
        self.sessions.add(sid)
        return web.json_response(
            {"Credentials": self.credentials, "Language": "", "UserSID": sid, "UserToken": 1000}
        )

    def _events(self, body: dict[str, Any]) -> web.Response:
        if body.get("SubscriptionEnabled"):
            self.subscriptions.add("Event")
        events = sorted(self.data["Event"], key=lambda event: event["Token"])
        limit = int(body.get("Limit") or 0)
        start = int(body.get("StartToken") or 0)
        if limit < 0:
            selected = list(reversed(events))[:-limit]
        else:
            selected = [event for event in events if event["Token"] >= start]
            if limit:
                selected = selected[:limit]
        return web.json_response({"Event": selected, "NextToken": 0, "EventColumns": []})

    async def _set_door_mode(self, tokens: list[int], bits: int) -> None:
        if self.door_push_delay is None:
            return
        if self.door_push_delay:
            task = asyncio.get_running_loop().create_task(self._delayed_door_mode(tokens, bits))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return
        await self._apply_door_mode(tokens, bits)

    async def _delayed_door_mode(self, tokens: list[int], bits: int) -> None:
        await asyncio.sleep(self.door_push_delay or 0)
        await self._apply_door_mode(tokens, bits)

    async def _apply_door_mode(self, tokens: list[int], bits: int) -> None:
        changed = []
        for token in tokens:
            door = self.door(token)
            door["HardwareState"] = (door["HardwareState"] & DOOR_STATE_OPEN_MASK) | bits
            door["ModificationStatus"] = 1
            changed.append(door)
        await self.push_items("Door", changed)

    async def _help(self, request: web.Request) -> web.Response:
        if not self.help_enabled:
            return web.Response(status=404)
        links = "".join(
            f'<a href="help/operations/{op}">{op}</a>' for op in sorted(self.operations)
        )
        return web.Response(text=f"<html><body>{links}</body></html>", content_type="text/html")

    # SignalR -------------------------------------------------------------------

    async def _negotiate(self, request: web.Request) -> web.Response:
        if not self.push_enabled:
            return web.Response(status=500)
        return web.json_response(
            {
                "Url": "/signalr",
                "ConnectionToken": "token+/=",
                "ConnectionId": "id",
                "KeepAliveTimeout": 20.0,
                "DisconnectTimeout": 30.0,
                "ConnectionTimeout": 110.0,
                "TryWebSockets": True,
                "ProtocolVersion": "1.5",
                "TransportConnectTimeout": 5.0,
                "LongPollDelay": 0.0,
            }
        )

    async def _connect(self, request: web.Request) -> web.StreamResponse:
        assert request.query["connectionToken"] == "token+/="
        assert request.query["transport"] == "webSockets"
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.websockets.append(ws)
        await ws.send_str('{"C":"s-0,1","S":1,"M":[]}')
        try:
            async for message in ws:
                if message.type is not WSMsgType.TEXT:
                    continue
                call = json.loads(message.data)
                if call.get("M") == "Subscribe":
                    self.hub_sessions.append(call["A"][0])
                    await ws.send_str(json.dumps({"I": str(call["I"])}))
                    await asyncio.sleep(0)
                    await self.push({"Version": self.version or ""})
                else:
                    await ws.send_str(json.dumps({"I": str(call["I"])}))
        finally:
            if ws in self.websockets:
                self.websockets.remove(ws)
        return ws

    async def _start(self, request: web.Request) -> web.Response:
        return web.json_response({"Response": "started"})

    async def _abort(self, request: web.Request) -> web.Response:
        for ws in list(self.websockets):
            await ws.close()
        return web.Response(text="")
