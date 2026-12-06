"""Minimal client for classic ASP.NET SignalR 2.x (protocol 1.5) over WebSocket.

Only what the U-Prox hub needs: negotiate, connect, start, invoke hub methods,
receive hub messages, detect a dead connection by the server keep-alive.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
import json
import logging
import random
from typing import Any
from urllib.parse import urlencode

import aiohttp

from .errors import UProxError

_LOGGER = logging.getLogger(__name__)

PROTOCOL_VERSION = "1.5"
DEFAULT_KEEPALIVE_TIMEOUT = 20.0
# Extra time on top of the server keep-alive timeout before giving up.
KEEPALIVE_GRACE = 10.0

type HubMessageHandler = Callable[[str, list[Any]], None]


class SignalRError(UProxError):
    """The SignalR connection failed or was lost."""


class SignalRClient:
    """One SignalR connection to one hub."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        hub: str,
        on_message: HubMessageHandler,
        *,
        path: str = "/signalr",
        timeout: float = 15.0,
    ) -> None:
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._path = "/" + path.strip("/")
        self._hub = hub
        self._on_message = on_message
        self._timeout = timeout
        self._keepalive_timeout = DEFAULT_KEEPALIVE_TIMEOUT
        self._connection_token: str | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader: asyncio.Task[None] | None = None
        self._pending: dict[str, asyncio.Future[Any]] = {}
        self._next_id = 0
        self._closed = asyncio.Event()
        self._closing = False
        self.close_reason: str | None = None

    @property
    def connected(self) -> bool:
        """Return True while the connection is up."""
        return (
            self._ws is not None
            and not self._ws.closed
            and self._reader is not None
            and not self._reader.done()
        )

    async def connect(self) -> None:
        """Open the connection: negotiate, connect the WebSocket and start."""
        negotiate = await self._get_json("negotiate", self._query(transport=None))
        token = negotiate.get("ConnectionToken")
        if not token:
            raise SignalRError("negotiate returned no connection token")
        if not negotiate.get("TryWebSockets", False):
            raise SignalRError("the server does not offer WebSockets")
        self._connection_token = str(token)
        try:
            self._keepalive_timeout = float(
                negotiate.get("KeepAliveTimeout") or DEFAULT_KEEPALIVE_TIMEOUT
            )
        except TypeError, ValueError:
            self._keepalive_timeout = DEFAULT_KEEPALIVE_TIMEOUT

        url = self._url("connect", self._query(tid=random.randint(0, 10)), websocket=True)
        try:
            self._ws = await asyncio.wait_for(
                self._session.ws_connect(url, autoping=True), self._timeout
            )
            init = await asyncio.wait_for(self._ws.receive(), self._timeout)
        except (TimeoutError, aiohttp.ClientError) as err:
            await self._close_ws()
            raise SignalRError(f"WebSocket connect failed: {err!r}") from err
        if init.type is not aiohttp.WSMsgType.TEXT or '"S":1' not in init.data.replace(" ", ""):
            await self._close_ws()
            raise SignalRError(f"unexpected init message: {init.data!r}")

        self._closed.clear()
        self._closing = False
        self.close_reason = None
        self._reader = asyncio.get_running_loop().create_task(
            self._read_loop(), name="u_prox signalr reader"
        )
        try:
            await self._get_json("start", self._query())
        except SignalRError:
            await self.close()
            raise
        _LOGGER.debug("SignalR connected, keep-alive timeout %ss", self._keepalive_timeout)

    async def invoke(self, method: str, *args: Any) -> Any:
        """Call a hub method and return its result."""
        if not self.connected or self._ws is None:
            raise SignalRError("not connected")
        invocation_id = str(self._next_id)
        self._next_id += 1
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[invocation_id] = future
        message = {"H": self._hub, "M": method, "A": list(args), "I": invocation_id}
        try:
            await self._ws.send_str(json.dumps(message))
            return await asyncio.wait_for(future, self._timeout)
        except TimeoutError as err:
            raise SignalRError(f"{method}: no answer from the hub") from err
        except (aiohttp.ClientError, ConnectionError) as err:
            raise SignalRError(f"{method}: {err!r}") from err
        finally:
            self._pending.pop(invocation_id, None)

    async def wait_closed(self) -> None:
        """Wait until the connection is lost or closed."""
        await self._closed.wait()

    async def close(self) -> None:
        """Close the connection and tell the server to drop it."""
        self._closing = True
        if self._connection_token and self._ws is not None and not self._ws.closed:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(5):
                    async with self._session.post(self._url("abort", self._query())) as resp:
                        await resp.read()
        await self._close_ws()
        if self._reader is not None and not self._reader.done():
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader
        self._closed.set()

    async def _close_ws(self) -> None:
        if self._ws is not None and not self._ws.closed:
            with contextlib.suppress(Exception):
                await self._ws.close()

    async def _read_loop(self) -> None:
        assert self._ws is not None
        reason = "closed"
        try:
            while True:
                message = await asyncio.wait_for(
                    self._ws.receive(), self._keepalive_timeout + KEEPALIVE_GRACE
                )
                if message.type is aiohttp.WSMsgType.TEXT:
                    if self._handle_frame(message.data):
                        reason = "reconnect requested by the server"
                        break
                elif message.type in (
                    aiohttp.WSMsgType.CLOSE,
                    aiohttp.WSMsgType.CLOSING,
                    aiohttp.WSMsgType.CLOSED,
                ):
                    reason = "closed by the server"
                    break
                elif message.type is aiohttp.WSMsgType.ERROR:
                    reason = f"WebSocket error: {self._ws.exception()!r}"
                    break
        except TimeoutError:
            reason = "keep-alive timeout"
        except asyncio.CancelledError:
            reason = "closed"
            raise
        finally:
            self.close_reason = "closed" if self._closing else reason
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(SignalRError(f"connection lost: {reason}"))
            self._pending.clear()
            await self._close_ws()
            self._closed.set()
            _LOGGER.debug("SignalR connection ended: %s", reason)

    def _handle_frame(self, text: str) -> bool:
        """Handle one frame. Return True if the server asks to reconnect."""
        if not text or text == "{}":
            return False  # keep-alive
        try:
            data = json.loads(text)
        except ValueError:
            _LOGGER.debug("Ignoring a non-JSON SignalR frame: %.200s", text)
            return False
        if not isinstance(data, dict):
            return False

        if "I" in data and "M" not in data:
            invocation_id = str(data["I"])
            future = self._pending.get(invocation_id)
            if future is not None and not future.done():
                if data.get("E"):
                    future.set_exception(SignalRError(str(data["E"])))
                else:
                    future.set_result(data.get("R"))
            return False

        for hub_message in data.get("M") or []:
            if not isinstance(hub_message, dict):
                continue
            if str(hub_message.get("H", "")).lower() != self._hub.lower():
                continue
            try:
                self._on_message(str(hub_message.get("M", "")), list(hub_message.get("A") or []))
            except Exception:
                _LOGGER.exception("Error handling SignalR message")

        return data.get("T") == 1 or "D" in data

    def _query(self, transport: str | None = "webSockets", **extra: Any) -> dict[str, Any]:
        params: dict[str, Any] = {
            "clientProtocol": PROTOCOL_VERSION,
            "connectionData": json.dumps([{"name": self._hub}], separators=(",", ":")),
        }
        if transport:
            params["transport"] = transport
        if self._connection_token:
            params["connectionToken"] = self._connection_token
        params.update(extra)
        return params

    def _url(self, action: str, params: dict[str, Any], *, websocket: bool = False) -> str:
        base = self._base_url
        if websocket:
            base = "ws" + base.removeprefix("http") if base.startswith("http") else base
        return f"{base}{self._path}/{action}?{urlencode(params)}"

    async def _get_json(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            async with asyncio.timeout(self._timeout):
                async with self._session.get(self._url(action, params)) as resp:
                    if resp.status != 200:
                        raise SignalRError(f"{action}: HTTP {resp.status}")
                    data = await resp.json(content_type=None)
        except (TimeoutError, aiohttp.ClientError, ValueError) as err:
            raise SignalRError(f"{action} failed: {err!r}") from err
        if not isinstance(data, dict):
            raise SignalRError(f"{action}: unexpected answer {data!r}")
        return data
