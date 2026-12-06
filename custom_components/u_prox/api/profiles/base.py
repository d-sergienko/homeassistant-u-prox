"""Base API profile: operations, requests and parsing shared by all versions.

A profile adapts the client to one generation of the U-Prox API. Subclasses
override only what differs; parsing is tolerant to missing and extra fields.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from enum import StrEnum
import logging
from typing import Any, ClassVar

from ..detect import ServerInfo
from ..models import (
    AccessDirection,
    AccessEvent,
    BatteryLevel,
    Controller,
    DeviceInput,
    DeviceOutput,
    Door,
    DoorMode,
    HealthStatus,
    Item,
    ItemKind,
    ModificationStatus,
    PushUpdate,
    SignalStrength,
)
from ..parse import as_enum, as_int, as_mapping, as_str, parse_ms_date

_LOGGER = logging.getLogger(__name__)


class Capability(StrEnum):
    """Features the integration can use on a server."""

    DOOR_MODES = "door_modes"
    DOOR_ACCESS = "door_access"
    ALL_DOORS = "all_doors"
    INPUTS = "inputs"
    OUTPUTS = "outputs"
    OUTPUT_CONTROL = "output_control"
    EVENTS = "events"
    PUSH = "push"


LIST_OPERATIONS: Mapping[ItemKind, str] = {
    ItemKind.CONTROLLER: "DeviceGetList",
    ItemKind.DOOR: "DoorGetList",
    ItemKind.INPUT: "DeviceInputGetList",
    ItemKind.OUTPUT: "DeviceOutputGetList",
}

DOOR_MODE_OPERATIONS: Mapping[DoorMode, str] = {
    DoorMode.NORMAL: "DoorLock",
    DoorMode.BLOCKED: "DoorBlock",
    DoorMode.FREE_PASS: "DoorUnlock",
}

ALL_DOORS_OPERATIONS: Mapping[DoorMode, str] = {
    mode: f"{operation}All" for mode, operation in DOOR_MODE_OPERATIONS.items()
}

ACCESS_OPERATIONS: Mapping[AccessDirection, str] = {
    AccessDirection.IN: "DoorAccessIn",
    AccessDirection.OUT: "DoorAccessOut",
}

# By the requested relay state.
OUTPUT_OPERATIONS: Mapping[bool, str] = {
    True: "DeviceOutputActivate",
    False: "DeviceOutputDeactivate",
}

EVENTS_OPERATION = "EventGetList"

# Operations a capability needs. PUSH uses the SignalR hub, not a JSON operation.
REQUIRED_OPERATIONS: Mapping[Capability, tuple[str, ...]] = {
    Capability.DOOR_MODES: tuple(DOOR_MODE_OPERATIONS.values()),
    Capability.DOOR_ACCESS: tuple(ACCESS_OPERATIONS.values()),
    Capability.ALL_DOORS: tuple(ALL_DOORS_OPERATIONS.values()),
    Capability.INPUTS: (LIST_OPERATIONS[ItemKind.INPUT],),
    Capability.OUTPUTS: (LIST_OPERATIONS[ItemKind.OUTPUT],),
    Capability.OUTPUT_CONTROL: tuple(OUTPUT_OPERATIONS.values()),
    Capability.EVENTS: (EVENTS_OPERATION,),
    Capability.PUSH: (),
}

type Request = tuple[str, dict[str, Any]]


def _parse_each[T](raw_items: Any, parse: Callable[[Mapping[str, Any]], T], what: str) -> list[T]:
    """Parse every object of a list; skip what is not an item or cannot be parsed."""
    items: list[T] = []
    for raw in raw_items or []:
        if not isinstance(raw, Mapping) or "Token" not in raw:
            continue
        try:
            items.append(parse(raw))
        except Exception:
            _LOGGER.exception("Cannot parse %s %s", what, raw)
    return items


class ApiProfile:
    """Adapter for one generation of the API."""

    key: ClassVar[str] = "base"
    title: ClassVar[str] = "U-Prox"
    # Version prefixes (major, minor) the profile was verified against.
    tested_versions: ClassVar[tuple[tuple[int, ...], ...]] = ()
    # Capabilities the profile implements.
    supported_capabilities: ClassVar[frozenset[Capability]] = frozenset(Capability)
    # Capabilities assumed when the server does not list its operations.
    assumed_capabilities: ClassVar[frozenset[Capability]] = frozenset(Capability)

    def __init__(self, server: ServerInfo) -> None:
        self.server = server
        self.capabilities = self._resolve_capabilities()

    @classmethod
    def score(cls, server: ServerInfo) -> int | None:
        """Return how well the profile fits the server; None if it does not."""
        return None

    @property
    def tested(self) -> bool:
        """Return True if the server version is one the profile was verified on."""
        version = self.server.version_tuple
        if version is None:
            return False
        return any(version[: len(prefix)] == prefix for prefix in self.tested_versions)

    def has(self, capability: Capability) -> bool:
        """Return True if the server supports the capability."""
        return capability in self.capabilities

    def _resolve_capabilities(self) -> frozenset[Capability]:
        operations = self.server.operations
        if operations is None:
            return self.assumed_capabilities & self.supported_capabilities
        return frozenset(
            capability
            for capability in self.supported_capabilities
            if all(op in operations for op in REQUIRED_OPERATIONS[capability])
        )

    # Requests -----------------------------------------------------------------

    def list_request(self, kind: ItemKind, *, subscribe: bool = False) -> Request:
        """Return the request that lists all items of a kind."""
        return LIST_OPERATIONS[kind], {
            "Limit": 0,
            "StartToken": 0,
            "SubscriptionEnabled": subscribe,
        }

    def latest_event_request(self) -> Request:
        """Return the request for the newest event only."""
        return EVENTS_OPERATION, {"Limit": -1, "StartToken": 0}

    def events_request(self, *, after_token: int, limit: int, subscribe: bool = False) -> Request:
        """Return the request for events newer than ``after_token`` (ascending)."""
        return EVENTS_OPERATION, {
            "Limit": max(limit, 0),
            "StartToken": after_token + 1,
            "SubscriptionEnabled": subscribe,
        }

    def door_mode_request(self, door_token: int, mode: DoorMode) -> Request:
        """Return the request that switches a door to a mode."""
        return DOOR_MODE_OPERATIONS[mode], {"Token": door_token}

    def all_doors_request(self, mode: DoorMode) -> Request:
        """Return the request that switches all doors to a mode."""
        return ALL_DOORS_OPERATIONS[mode], {}

    def door_access_request(self, door_token: int, direction: AccessDirection) -> Request:
        """Return the request for a one-time pass."""
        return ACCESS_OPERATIONS[direction], {"Token": door_token}

    def output_request(self, controller_token: int, index: int, active: bool) -> Request:
        """Return the request that switches a controller output."""
        return OUTPUT_OPERATIONS[active], {"DeviceToken": controller_token, "OutputIndex": index}

    # Parsing ------------------------------------------------------------------

    def parse_list(self, kind: ItemKind, response: Mapping[str, Any]) -> list[Item]:
        """Parse the items of a ``*GetList`` response or push message."""
        parse: Callable[[Mapping[str, Any]], Item] = {
            ItemKind.CONTROLLER: self.parse_controller,
            ItemKind.DOOR: self.parse_door,
            ItemKind.INPUT: self.parse_input,
            ItemKind.OUTPUT: self.parse_output,
        }[kind]
        return _parse_each(response.get(kind.value), parse, kind.value)

    def _common(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "token": as_int(raw.get("Token")),
            "name": as_str(raw.get("Name")),
            "health": as_enum(HealthStatus, raw.get("HealthStatus"), HealthStatus.UNKNOWN),
            "hardware_state": as_int(raw.get("HardwareState")),
            "group_name": as_str(raw.get("GroupName")),
            "modification_status": as_enum(
                ModificationStatus,
                raw.get("ModificationStatus"),
                ModificationStatus.ADDED,
            ),
            "raw": dict(raw),
        }

    def parse_controller(self, raw: Mapping[str, Any]) -> Controller:
        """Parse a ``Device``."""
        return Controller(
            **self._common(raw),
            type_code=as_int(raw.get("TypeCode")),
            type_name=as_str(raw.get("TypeName")),
            serial=as_str(raw.get("Serial")),
            firmware=as_str(raw.get("VersionText")),
            battery_controlled=bool(raw.get("BatteryControlled")),
            battery_level=as_enum(BatteryLevel, raw.get("BatteryLevel"), BatteryLevel.UNKNOWN),
            mains_controlled=bool(raw.get("MainsPowerControlled")),
            mains_failure=bool(raw.get("MainsPowerFailure")),
            tamper=bool(raw.get("TamperAlarm")),
            signal_strength=as_enum(
                SignalStrength, raw.get("SignalStrength"), SignalStrength.UNKNOWN
            ),
            master_token=as_int(raw.get("MasterToken")),
            is_new=bool(raw.get("IsNew")),
        )

    def parse_door(self, raw: Mapping[str, Any]) -> Door:
        """Parse a ``Door``."""
        return Door(
            **self._common(raw),
            controller_token=as_int(raw.get("DeviceToken")),
            entrance_token=as_int(raw.get("EntranceToken")),
            exit_token=as_int(raw.get("ExitToken")),
            door_type=as_int(raw.get("DoorType")),
            floor_index=as_int(raw.get("FloorIndex")),
        )

    def _io_common(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        connected = as_mapping(raw.get("ConnectedTo"))
        return {
            **self._common(raw),
            "controller_token": as_int(raw.get("DeviceToken")),
            "index": as_int(raw.get("DeviceIndex")),
            "caption": as_str(raw.get("Caption")),
            "usage": as_int(raw.get("Usage")),
            "connected_to_token": as_int(connected.get("Token")),
            "connected_to_name": as_str(connected.get("Name")),
        }

    def parse_input(self, raw: Mapping[str, Any]) -> DeviceInput:
        """Parse a ``DeviceInput``."""
        return DeviceInput(**self._io_common(raw))

    def parse_output(self, raw: Mapping[str, Any]) -> DeviceOutput:
        """Parse a ``DeviceOutput``."""
        return DeviceOutput(
            **self._io_common(raw),
            working_mode=as_int(raw.get("WorkingMode")),
            impulse_duration=as_int(raw.get("ImpulseDuration")),
        )

    def parse_events(self, response: Mapping[str, Any]) -> list[AccessEvent]:
        """Parse the events of an ``EventGetList`` response, oldest first."""
        events = _parse_each(response.get("Event"), self.parse_event, "event")
        return sorted(events, key=lambda event: event.token)

    def parse_event(self, raw: Mapping[str, Any]) -> AccessEvent:
        """Parse one ``Event``."""
        message = as_mapping(raw.get("Message"))
        device = as_mapping(raw.get("Device"))
        sender = as_mapping(raw.get("Sender"))
        user = as_mapping(raw.get("User"))
        department = as_mapping(raw.get("Department"))
        granted = message.get("AccessGranted")
        return AccessEvent(
            token=as_int(raw.get("Token")),
            issued=parse_ms_date(raw.get("Issued")),
            message_code=as_int(message.get("Code"), -1) if message else None,
            message_name=as_str(message.get("Name")),
            access_granted=bool(granted) if granted is not None else None,
            card=as_str(raw.get("CardCode"))[-4:],
            controller_token=as_int(device.get("Token")) or None,
            controller_name=as_str(device.get("Name")),
            sender_token=as_int(sender.get("Token")) or None,
            sender_name=as_str(sender.get("Name")),
            user_token=as_int(user.get("Token")) or None,
            user_name=as_str(user.get("Name")),
            department_name=as_str(department.get("Name")),
        )

    def latest_event_token(self, response: Mapping[str, Any]) -> int:
        """Return the newest event token of an ``EventGetList`` response."""
        return max((event.token for event in self.parse_events(response)), default=0)

    def parse_push(self, payload: Mapping[str, Any]) -> PushUpdate:
        """Parse an ``onMessage`` payload of the SignalR hub."""
        update = PushUpdate()
        for kind in ItemKind:
            if kind.value in payload:
                items = self.parse_list(kind, payload)
                if items:
                    update.items[kind] = items
        if "Event" in payload:
            update.events = self.parse_events(payload)
        update.version = as_str(payload.get("Version")) or None
        return update
