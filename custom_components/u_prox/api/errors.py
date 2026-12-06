"""Exceptions raised by the U-Prox API client."""

from __future__ import annotations


class UProxError(Exception):
    """Base class for all U-Prox client errors."""


class UProxConnectionError(UProxError):
    """The server could not be reached or returned something that is not the API."""


class UProxAuthError(UProxError):
    """The server rejected the user name or password."""


class UProxUnsupportedError(UProxError):
    """The server or the selected API profile does not support the requested feature."""


class UProxApiError(UProxError):
    """The server returned an API error object ``{"code": N, "message": "..."}``."""

    def __init__(self, code: int | None, message: str, operation: str | None = None) -> None:
        self.code = code
        self.message = message
        self.operation = operation
        super().__init__(f"{operation or 'request'} failed: [{code}] {message}")


class UProxSessionExpiredError(UProxApiError):
    """The session (UserSID) is no longer valid: the server answered with code 1."""


class UProxOperationNotFoundError(UProxApiError):
    """The server does not know the requested operation (older API version)."""
