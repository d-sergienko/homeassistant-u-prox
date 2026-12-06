"""Data models of the U-Prox API, independent of the API version."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum, StrEnum
from typing import Any, ClassVar

# Bits of Door.HardwareState, as decoded by the U-Prox web UI.
DOOR_STATE_OPEN_MASK = 0xFF
DOOR_STATE_BLOCKED = 0x100
DOOR_STATE_FREE_PASS = 0x200


class HealthStatus(IntEnum):
    """Health status shared by all equipment (``HealthStatus``)."""

    DISABLED = 0
    UNKNOWN = 1
    DISCONNECTED = 2
    ALARM = 3
    NORMAL = 4
    TROUBLE = 5


class BatteryLevel(IntEnum):
    """Controller battery level (``BatteryLevel``)."""

    UNKNOWN = 0
    CRITICAL = 1
    LOW = 2
    NORMAL = 3
    ABSENT = 4


class SignalStrength(IntEnum):
    """Radio signal strength of wireless devices (``SignalStrength``)."""

    UNKNOWN = 0
    WEAK = 1
    NORMAL = 2
    GOOD = 3


class ModificationStatus(IntEnum):
    """Kind of change carried by a list item or a push message."""

    ADDED = 0
    MODIFIED = 1
    DELETED = 2


class DoorMode(StrEnum):
    """Operating mode of a door (access point)."""

    NORMAL = "normal"  # access by cards (DoorLock)
    BLOCKED = "blocked"  # nobody passes, not even with a valid card (DoorBlock)
    FREE_PASS = "free_pass"  # the lock is kept open (DoorUnlock)


class AccessDirection(StrEnum):
    """Direction of a one-time pass."""

    IN = "in"
    OUT = "out"


class ItemKind(StrEnum):
    """Collections kept in a snapshot. The values are the API list keys."""

    CONTROLLER = "Device"
    DOOR = "Door"
    INPUT = "DeviceInput"
    OUTPUT = "DeviceOutput"


@dataclass(frozen=True, slots=True, kw_only=True)
class Item:
    """Common part of every equipment item."""

    kind: ClassVar[ItemKind]
    token: int
    name: str
    health: HealthStatus = HealthStatus.UNKNOWN
    hardware_state: int = 0
    group_name: str = ""
    modification_status: ModificationStatus = ModificationStatus.ADDED
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @property
    def deleted(self) -> bool:
        """Return True if the server reported this item as deleted."""
        return self.modification_status is ModificationStatus.DELETED


@dataclass(frozen=True, slots=True, kw_only=True)
class Controller(Item):
    """A controller (``Device`` in the API)."""

    kind = ItemKind.CONTROLLER
    type_code: int = 0
    type_name: str = ""
    serial: str = ""
    firmware: str = ""
    battery_controlled: bool = False
    battery_level: BatteryLevel = BatteryLevel.UNKNOWN
    mains_controlled: bool = False
    mains_failure: bool = False
    tamper: bool = False
    signal_strength: SignalStrength = SignalStrength.UNKNOWN
    master_token: int = 0
    is_new: bool = False

    @property
    def connected(self) -> bool:
        """Return True unless the server lost the connection to the controller."""
        return self.health not in (HealthStatus.DISCONNECTED, HealthStatus.DISABLED)


@dataclass(frozen=True, slots=True, kw_only=True)
class Door(Item):
    """A door, turnstile or barrier (access point pair)."""

    kind = ItemKind.DOOR
    controller_token: int = 0
    entrance_token: int = 0
    exit_token: int = 0
    door_type: int = 0
    floor_index: int = 0

    @property
    def mode(self) -> DoorMode:
        """Return the operating mode. Blocking wins, like in the U-Prox web UI."""
        if self.hardware_state & DOOR_STATE_BLOCKED:
            return DoorMode.BLOCKED
        if self.hardware_state & DOOR_STATE_FREE_PASS:
            return DoorMode.FREE_PASS
        return DoorMode.NORMAL

    @property
    def is_open(self) -> bool:
        """Return True if the door sensor reports the door as open."""
        return (self.hardware_state & DOOR_STATE_OPEN_MASK) == 1

    def direction_of(self, access_point_token: int | None) -> AccessDirection | None:
        """Return the pass direction for an access point (reader) token."""
        if not access_point_token:
            return None
        if access_point_token == self.entrance_token:
            return AccessDirection.IN
        if access_point_token == self.exit_token:
            return AccessDirection.OUT
        return None


@dataclass(frozen=True, slots=True, kw_only=True)
class DeviceIo(Item):
    """Common part of controller inputs and outputs."""

    controller_token: int = 0
    index: int = 0
    caption: str = ""
    usage: int = 0
    connected_to_token: int = 0
    connected_to_name: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class DeviceInput(DeviceIo):
    """A controller input (zone)."""

    kind = ItemKind.INPUT

    @property
    def is_active(self) -> bool:
        """Return True if the input is not in its normal state.

        The meaning of the raw values is not documented. On the reference server
        inputs wired to doors report 0 and unused inputs report 2.
        """
        return self.hardware_state != 0


@dataclass(frozen=True, slots=True, kw_only=True)
class DeviceOutput(DeviceIo):
    """A controller output (relay)."""

    kind = ItemKind.OUTPUT
    working_mode: int = 0
    impulse_duration: int = 0

    USAGE_FREE = 0
    USAGE_DOOR_LOCK = 1

    @property
    def is_active(self) -> bool:
        """Return True if the relay is energized."""
        return self.hardware_state == 1

    @property
    def is_door_lock(self) -> bool:
        """Return True if the relay drives the lock of a door."""
        return self.usage == self.USAGE_DOOR_LOCK and bool(self.connected_to_token)


@dataclass(frozen=True, slots=True, kw_only=True)
class AccessEvent:
    """An entry of the event log."""

    token: int
    issued: datetime | None
    message_code: int | None
    message_name: str
    access_granted: bool | None
    card: str = ""  # last 4 characters of the card code
    controller_token: int | None = None
    controller_name: str = ""
    sender_token: int | None = None
    sender_name: str = ""
    user_token: int | None = None
    user_name: str = ""
    department_name: str = ""


@dataclass(frozen=True, slots=True)
class AuthInfo:
    """Result of a successful ``Authenticate``."""

    user_sid: str
    user_token: int
    credentials: dict[str, bool]

    def can(self, *rights: str) -> bool:
        """Return True if the user has at least one of the given rights."""
        return any(self.credentials.get(right, False) for right in rights)


@dataclass(slots=True)
class Snapshot:
    """The equipment known to the server, keyed by token."""

    controllers: dict[int, Controller] = field(default_factory=dict)
    doors: dict[int, Door] = field(default_factory=dict)
    inputs: dict[int, DeviceInput] = field(default_factory=dict)
    outputs: dict[int, DeviceOutput] = field(default_factory=dict)

    def collection(self, kind: ItemKind) -> dict[int, Any]:
        """Return the collection that stores items of the given kind."""
        return {
            ItemKind.CONTROLLER: self.controllers,
            ItemKind.DOOR: self.doors,
            ItemKind.INPUT: self.inputs,
            ItemKind.OUTPUT: self.outputs,
        }[kind]

    def copy(self) -> Snapshot:
        """Return a shallow copy whose collections can be changed independently."""
        snapshot = Snapshot()
        for kind in ItemKind:
            snapshot.collection(kind).update(self.collection(kind))
        return snapshot

    def apply(self, items: Iterable[Item]) -> None:
        """Store the items; drop those the server reports as deleted."""
        for item in items:
            collection = self.collection(item.kind)
            if item.deleted:
                collection.pop(item.token, None)
            else:
                collection[item.token] = item

    def door_for_access_point(self, access_point_token: int | None) -> Door | None:
        """Return the door owning the given access point (reader) token."""
        if not access_point_token:
            return None
        for door in self.doors.values():
            if access_point_token in (door.entrance_token, door.exit_token):
                return door
        return None

    def lock_output_for_door(self, door_token: int) -> DeviceOutput | None:
        """Return the relay that drives the lock of a door, if any."""
        for output in self.outputs.values():
            if output.is_door_lock and output.connected_to_token == door_token:
                return output
        return None


@dataclass(slots=True)
class PushUpdate:
    """Changes carried by one push message."""

    items: dict[ItemKind, list[Item]] = field(default_factory=dict)
    events: list[AccessEvent] = field(default_factory=list)
    version: str | None = None

    def __bool__(self) -> bool:
        return bool(self.items or self.events or self.version)
