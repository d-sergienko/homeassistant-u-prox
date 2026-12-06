"""Profile for U-Prox Web 1.6 (verified on 1.6.7988)."""

from __future__ import annotations

from ..detect import ServerInfo
from .base import ApiProfile


class V16Profile(ApiProfile):
    """U-Prox Web 1.6 and, until a newer profile exists, later versions."""

    key = "v1_6"
    title = "U-Prox Web 1.6"
    tested_versions = ((1, 6),)

    @classmethod
    def score(cls, server: ServerInfo) -> int | None:
        version = server.version_tuple
        if version is None:
            return None
        if version[:2] == (1, 6):
            return 100
        if version > (1, 6):
            return 50  # newer than verified: best effort
        return None
