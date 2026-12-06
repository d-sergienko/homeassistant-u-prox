"""Detection of the server version and of the operations it supports."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re

from .errors import UProxApiError, UProxConnectionError, UProxOperationNotFoundError
from .parse import as_str
from .transport import UProxTransport

_LOGGER = logging.getLogger(__name__)

_HELP_OPERATION_RE = re.compile(r'href="(?:[^"]*/)?help/operations/([A-Za-z0-9_]+)"')


@dataclass(frozen=True, slots=True)
class ServerInfo:
    """What is known about a server before logging in."""

    version: str | None
    operations: frozenset[str] | None

    @property
    def version_tuple(self) -> tuple[int, ...] | None:
        """Return the version as a tuple of numbers, e.g. ``(1, 6, 7988)``."""
        return parse_version(self.version)

    def supports(self, operation: str) -> bool | None:
        """Return whether the server lists the operation; None if unknown."""
        if self.operations is None:
            return None
        return operation in self.operations


def parse_version(version: str | None) -> tuple[int, ...] | None:
    """Parse ``"1.6.7988"`` into ``(1, 6, 7988)``; None if not a version."""
    if not version:
        return None
    numbers = re.findall(r"\d+", version)
    return tuple(int(number) for number in numbers) or None


def parse_help_operations(html: str) -> frozenset[str]:
    """Return the operation names listed on the WCF help page (``/json/help``)."""
    return frozenset(_HELP_OPERATION_RE.findall(html))


async def detect_server(transport: UProxTransport) -> ServerInfo:
    """Ask the server for its version and its list of operations.

    Connection errors on ``VersionGet`` are raised: the server is not reachable.
    Missing ``VersionGet`` (older API) or a disabled help page are not errors.
    """
    version: str | None = None
    try:
        data = await transport.call("VersionGet", {}, auth=False)
    except UProxOperationNotFoundError:
        _LOGGER.debug("VersionGet is not supported by the server")
    except UProxApiError as err:
        _LOGGER.debug("VersionGet failed: %s", err)
    else:
        version = as_str(data.get("Version")) or None

    operations: frozenset[str] | None = None
    try:
        html = await transport.get_text("/json/help")
    except (UProxOperationNotFoundError, UProxConnectionError) as err:
        _LOGGER.debug("Help page is not available: %s", err)
    else:
        operations = parse_help_operations(html) or None

    _LOGGER.debug(
        "Detected server version %s with %s operations",
        version,
        len(operations) if operations is not None else "unknown",
    )
    return ServerInfo(version=version, operations=operations)
