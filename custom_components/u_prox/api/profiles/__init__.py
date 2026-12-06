"""API profiles: one adapter per generation of the U-Prox API."""

from __future__ import annotations

from ..detect import ServerInfo
from ..errors import UProxUnsupportedError
from .base import ApiProfile, Capability
from .legacy import LegacyProfile
from .v1_6 import V16Profile

# Newest first. Add a profile here to support a new API generation.
PROFILES: tuple[type[ApiProfile], ...] = (V16Profile, LegacyProfile)

PROFILE_AUTO = "auto"


def profile_keys() -> list[str]:
    """Return the keys of all known profiles."""
    return [profile.key for profile in PROFILES]


def select_profile(server: ServerInfo, override: str | None = None) -> ApiProfile:
    """Return the profile for the server, or the one forced by ``override``."""
    if override and override != PROFILE_AUTO:
        for profile in PROFILES:
            if profile.key == override:
                return profile(server)
        raise UProxUnsupportedError(f"Unknown API profile {override!r}")

    scored = [
        (score, profile) for profile in PROFILES if (score := profile.score(server)) is not None
    ]
    if not scored:
        raise UProxUnsupportedError(f"Unsupported server version {server.version!r}")
    _, best = max(scored, key=lambda pair: pair[0])
    return best(server)


__all__ = [
    "PROFILES",
    "PROFILE_AUTO",
    "ApiProfile",
    "Capability",
    "profile_keys",
    "select_profile",
]
