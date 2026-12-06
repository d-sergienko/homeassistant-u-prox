"""HTTP transport of the U-Prox JSON API: requests, session and re-login."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import hashlib
import json
import logging
from typing import Any

import aiohttp

from .errors import (
    UProxApiError,
    UProxAuthError,
    UProxConnectionError,
    UProxOperationNotFoundError,
    UProxSessionExpiredError,
)
from .models import AuthInfo
from .parse import as_int, as_mapping, as_str

_LOGGER = logging.getLogger(__name__)

DEFAULT_PORT = 40001
DEFAULT_TIMEOUT = 20.0
PASSWORD_SALT = "F593B01C562548C6B7A31B30884BDE53"
SESSION_EXPIRED_CODE = 1
# Languages of the server's texts (event messages), by locale. The server uses
# "ua" for Ukrainian; for any other value it answers in its default language.
SERVER_LANGUAGES = {"en": "en", "uk": "ua"}
# The server answers unknown operations with a redirect to its help page.
_NOT_FOUND_STATUSES = frozenset({301, 302, 303, 307, 308, 404, 405})


def password_hash(password: str) -> str:
    """Return ``PasswordHash`` as the server expects it.

    ``MD5(MD5(MD5(password) + salt))``, every step as upper-case hex.
    """

    def md5(value: str) -> str:
        return hashlib.md5(value.encode("utf-8")).hexdigest().upper()

    return md5(md5(md5(password) + PASSWORD_SALT))


def server_language(locale: str) -> str | None:
    """Return the server language for a locale such as ``uk`` or ``en-GB``.

    None means the server's default language.
    """
    return SERVER_LANGUAGES.get(locale.lower().replace("_", "-").split("-")[0])


def build_base_url(host: str, port: int, use_ssl: bool) -> str:
    """Return the server root URL, e.g. ``http://10.0.0.1:40001``."""
    host = host.strip().rstrip("/")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"  # bare IPv6 address
    return f"{'https' if use_ssl else 'http'}://{host}:{port}"


type SessionListener = Callable[[AuthInfo], None]


class UProxTransport:
    """Sends JSON requests and keeps the user session (``UserSID``) alive."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        username: str,
        password_hash: str,
        *,
        language: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._username = username
        self._password_hash = password_hash
        self._language = language
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._auth: AuthInfo | None = None
        self._auth_lock = asyncio.Lock()
        self._session_listeners: list[SessionListener] = []

    @property
    def base_url(self) -> str:
        """Return the server root URL."""
        return self._base_url

    @property
    def http_session(self) -> aiohttp.ClientSession:
        """Return the aiohttp session used for requests."""
        return self._session

    @property
    def auth(self) -> AuthInfo | None:
        """Return the current session, if logged in."""
        return self._auth

    def add_session_listener(self, listener: SessionListener) -> Callable[[], None]:
        """Call ``listener`` after every successful login. Return a remover."""
        self._session_listeners.append(listener)

        def remove() -> None:
            if listener in self._session_listeners:
                self._session_listeners.remove(listener)

        return remove

    async def call(
        self,
        operation: str,
        payload: dict[str, Any] | None = None,
        *,
        auth: bool = True,
    ) -> dict[str, Any]:
        """Call an operation and return its JSON object.

        With ``auth`` the current ``UserSID`` is added; an expired session is
        renewed once and the request is repeated.
        """
        body = dict(payload or {})
        if self._language:
            body.setdefault("Language", self._language)
        if not auth:
            return await self._post(operation, body)

        sid = await self.ensure_session()
        body["UserSID"] = sid
        try:
            return await self._post(operation, body)
        except UProxSessionExpiredError:
            _LOGGER.debug("Session expired during %s, logging in again", operation)
            body["UserSID"] = await self._relogin(stale_sid=sid)
            return await self._post(operation, body)

    async def ensure_session(self) -> str:
        """Return a valid ``UserSID``, logging in if needed."""
        if self._auth is not None:
            return self._auth.user_sid
        async with self._auth_lock:
            if self._auth is not None:
                return self._auth.user_sid
            return (await self._login_locked()).user_sid

    async def login(self) -> AuthInfo:
        """Open a new session."""
        async with self._auth_lock:
            return await self._login_locked()

    async def logout(self) -> None:
        """Close the session. Errors are ignored: the session may be gone already."""
        auth, self._auth = self._auth, None
        if auth is None:
            return
        try:
            await self._post("Logout", {"UserSID": auth.user_sid})
        except (UProxApiError, UProxConnectionError) as err:
            _LOGGER.debug("Logout failed: %s", err)

    async def get_text(self, path: str) -> str:
        """GET a page of the server (e.g. ``/json/help``) and return its text."""
        status, text = await self._request("GET", path)
        if status != 200:
            raise UProxOperationNotFoundError(None, f"HTTP {status}", path)
        return text

    async def _relogin(self, stale_sid: str) -> str:
        async with self._auth_lock:
            if self._auth is not None and self._auth.user_sid != stale_sid:
                return self._auth.user_sid  # another request has already renewed it
            self._auth = None
            return (await self._login_locked()).user_sid

    async def _login_locked(self) -> AuthInfo:
        data = await self._post(
            "Authenticate",
            {"UserName": self._username, "PasswordHash": self._password_hash},
        )
        sid = as_str(data.get("UserSID"))
        if not sid:
            raise UProxAuthError("Invalid user name or password")
        credentials = {
            str(key): bool(value) for key, value in as_mapping(data.get("Credentials")).items()
        }
        self._auth = AuthInfo(sid, as_int(data.get("UserToken")), credentials)
        for listener in list(self._session_listeners):
            try:
                listener(self._auth)
            except Exception:
                _LOGGER.exception("Error in session listener")
        return self._auth

    async def _request(self, method: str, path: str, **kwargs: Any) -> tuple[int, str]:
        """Send a request; return the status and the text of the answer."""
        url = f"{self._base_url}/{path.lstrip('/')}"
        try:
            async with self._session.request(
                method, url, timeout=self._timeout, allow_redirects=False, **kwargs
            ) as resp:
                return resp.status, await resp.text(errors="replace")
        except TimeoutError as err:
            raise UProxConnectionError(f"Timeout requesting {path}") from err
        except aiohttp.ClientError as err:
            raise UProxConnectionError(f"Error requesting {path}: {err}") from err

    async def _post(self, operation: str, body: dict[str, Any]) -> dict[str, Any]:
        status, text = await self._request("POST", f"json/{operation}", json=body)
        if status in _NOT_FOUND_STATUSES:
            raise UProxOperationNotFoundError(None, f"HTTP {status}", operation)

        data: Any = None
        if text.strip():
            try:
                data = json.loads(text)
            except ValueError:
                data = None

        if status == 200:
            if data is None and text.strip():
                raise UProxConnectionError(f"{operation}: the server did not answer with JSON")
            if data is None:
                return {}
            if not isinstance(data, dict):
                raise UProxConnectionError(f"{operation}: unexpected JSON {type(data)}")
            return data

        if isinstance(data, dict) and "code" in data:
            message = as_str(data.get("message"))
            code = as_int(data["code"])
            if code == SESSION_EXPIRED_CODE:
                raise UProxSessionExpiredError(code, message, operation)
            raise UProxApiError(code, message, operation)
        raise UProxConnectionError(f"{operation}: HTTP {status}")
