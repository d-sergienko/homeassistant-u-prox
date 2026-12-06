"""Profile for servers with the 2018 API (document version 3.035).

Built from the WSDL of that release, not verified on a live server. Those
servers have no ``VersionGet`` and no output control operations.
"""

from __future__ import annotations

from ..detect import ServerInfo
from .base import ApiProfile, Capability


class LegacyProfile(ApiProfile):
    """U-Prox IP web service as described by the 2018 documentation."""

    key = "legacy"
    title = "U-Prox IP (2018 API)"
    tested_versions = ()
    supported_capabilities = frozenset(Capability) - {Capability.OUTPUT_CONTROL}
    assumed_capabilities = frozenset(Capability) - {Capability.OUTPUT_CONTROL}

    @classmethod
    def score(cls, server: ServerInfo) -> int | None:
        version = server.version_tuple
        if version is None:
            # No VersionGet: either the 2018 API, or not a U-Prox server at all;
            # logging in tells the two apart.
            return 10
        if version < (1, 6):
            return 20
        return None
