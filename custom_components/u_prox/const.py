"""Constants of the U-Prox integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "u_prox"
MANUFACTURER: Final = "U-Prox"

CONF_PASSWORD_HASH: Final = "password_hash"
CONF_API_PROFILE: Final = "api_profile"
CONF_SERVER_VERSION: Final = "server_version"
CONF_SCAN_INTERVAL: Final = "scan_interval"
CONF_RESYNC_INTERVAL: Final = "resync_interval"

DEFAULT_SCAN_INTERVAL: Final = 30  # seconds, polling while push is down
DEFAULT_RESYNC_INTERVAL: Final = 10  # minutes, full resync while push is up
MIN_SCAN_INTERVAL: Final = 5
MAX_SCAN_INTERVAL: Final = 3600
MIN_RESYNC_INTERVAL: Final = 1
MAX_RESYNC_INTERVAL: Final = 1440

PUSH_RECONNECT_MIN: Final = 5.0  # seconds
PUSH_RECONNECT_MAX: Final = 60.0
COMMAND_CONFIRM_TIMEOUT: Final = 10.0  # seconds to wait for the pushed state (live: ~3 s)
MAX_CATCHUP_EVENTS: Final = 200

# Rights (Authenticate → Credentials) that allow controlling doors.
RIGHTS_DOOR_CONTROL: Final = ("SecurityDoorControl", "AdminDoorControl")

EVENT_ACCESS: Final = f"{DOMAIN}_access"


def signal_access_event(entry_id: str) -> str:
    """Return the dispatcher signal for access events of a config entry."""
    return f"{DOMAIN}_{entry_id}_access_event"


# Event categories (event entity types) by U-Prox message code.
CATEGORY_ACCESS_GRANTED: Final = "access_granted"
CATEGORY_ACCESS_DENIED: Final = "access_denied"
CATEGORY_EXIT_BUTTON: Final = "exit_button"
CATEGORY_PASSAGE: Final = "passage"
CATEGORY_NOT_PASSED: Final = "not_passed"
CATEGORY_MODE_CHANGED: Final = "mode_changed"
CATEGORY_OPENED_BY_OPERATOR: Final = "opened_by_operator"
CATEGORY_OTHER: Final = "other"

EVENT_CATEGORIES: Final = (
    CATEGORY_ACCESS_GRANTED,
    CATEGORY_ACCESS_DENIED,
    CATEGORY_EXIT_BUTTON,
    CATEGORY_PASSAGE,
    CATEGORY_NOT_PASSED,
    CATEGORY_MODE_CHANGED,
    CATEGORY_OPENED_BY_OPERATOR,
    CATEGORY_OTHER,
)

MESSAGE_CATEGORIES: Final[dict[int, str]] = {
    2: CATEGORY_ACCESS_DENIED,  # Access denied: unknown card
    8: CATEGORY_ACCESS_GRANTED,  # Entry granted
    10: CATEGORY_ACCESS_DENIED,  # Entry denied
    34: CATEGORY_EXIT_BUTTON,  # Access granted: exit button pressed
    36: CATEGORY_NOT_PASSED,  # The door remained closed
    40: CATEGORY_MODE_CHANGED,  # Switched to normal mode
    42: CATEGORY_MODE_CHANGED,  # Switched to free pass mode
    44: CATEGORY_MODE_CHANGED,  # Switched to blocked mode
    46: CATEGORY_OPENED_BY_OPERATOR,  # Lock opened by an operator command
    98: CATEGORY_PASSAGE,  # Entry completed
    132: CATEGORY_PASSAGE,  # Entry completed without a card
}


def event_category(message_code: int | None, access_granted: bool | None) -> str:
    """Return the event category for a U-Prox message."""
    if message_code is not None and message_code in MESSAGE_CATEGORIES:
        return MESSAGE_CATEGORIES[message_code]
    if access_granted:
        return CATEGORY_ACCESS_GRANTED
    return CATEGORY_OTHER
