"""Tests of the API client library (no Home Assistant involved)."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime

import aiohttp
import pytest

from custom_components.u_prox.api import (
    AccessDirection,
    Capability,
    DoorMode,
    HealthStatus,
    ItemKind,
    PushUpdate,
    ServerInfo,
    UProxAuthError,
    UProxClient,
    UProxConnectionError,
    UProxUnsupportedError,
    build_base_url,
    parse_help_operations,
    password_hash,
    select_profile,
    server_language,
)
from custom_components.u_prox.api.parse import parse_ms_date
from custom_components.u_prox.const import event_category

from .common import wait_for
from .fake_server import (
    CONTROLLER_1,
    CONTROLLER_2,
    DOOR_1,
    DOOR_2,
    USERNAME,
    FakeUProxServer,
    load_fixture,
)

V1_6 = ServerInfo("1.6.7988", None)
PROFILE = select_profile(V1_6)


@pytest.fixture
async def client(fake_server: FakeUProxServer) -> AsyncGenerator[UProxClient]:
    """Return a client of the fake server, not connected yet."""
    connection = fake_server.connection
    async with aiohttp.ClientSession() as session:
        yield UProxClient(
            session,
            build_base_url(connection["host"], connection["port"], connection["ssl"]),
            USERNAME,
            fake_server.password_hash,
        )


@pytest.fixture
async def connected(client: UProxClient) -> UProxClient:
    """Return a client of the fake server, logged in."""
    await client.connect()
    return client


def test_password_hash_matches_documentation() -> None:
    """The documented hash of the default admin password."""
    assert password_hash("admin") == "88020F057FE7287D8D57494382356F97"


def test_build_base_url() -> None:
    assert build_base_url("10.0.0.1", 40001, False) == "http://10.0.0.1:40001"
    assert build_base_url(" host/ ", 443, True) == "https://host:443"
    assert build_base_url("fe80::1", 40001, False) == "http://[fe80::1]:40001"


@pytest.mark.parametrize(
    ("locale", "expected"),
    [
        ("en", "en"),
        ("en-GB", "en"),
        ("uk", "ua"),
        ("UK", "ua"),
        ("de", None),
        ("pt_BR", None),
    ],
)
def test_server_language(locale: str, expected: str | None) -> None:
    """The server calls Ukrainian "ua"; other languages fall back to its default."""
    assert server_language(locale) == expected


def test_parse_ms_date() -> None:
    expected = datetime(2026, 12, 6, 14, 54, 59, tzinfo=UTC)
    assert parse_ms_date("/Date(1796568899000)/") == expected
    assert parse_ms_date("/Date(1796568899000+0300)/") == expected
    assert parse_ms_date(r"\/Date(1796568899000-0500)\/") == expected
    assert parse_ms_date("garbage") is None
    assert parse_ms_date(None) is None


@pytest.mark.parametrize(
    ("hardware_state", "mode", "is_open"),
    [
        (0x000, DoorMode.NORMAL, False),
        (0x001, DoorMode.NORMAL, True),
        (0x100, DoorMode.BLOCKED, False),
        (0x101, DoorMode.BLOCKED, True),
        (0x200, DoorMode.FREE_PASS, False),
        (0x201, DoorMode.FREE_PASS, True),
        (0x300, DoorMode.BLOCKED, False),
    ],
)
def test_door_state_decoding(hardware_state: int, mode: DoorMode, is_open: bool) -> None:
    door = PROFILE.parse_door({"Token": 1, "Name": "D", "HardwareState": hardware_state})
    assert door.mode is mode
    assert door.is_open is is_open


def test_parse_fixture_items() -> None:
    data = load_fixture()
    controllers = PROFILE.parse_list(ItemKind.CONTROLLER, data)
    assert {c.name for c in controllers} == {
        "Controller 3",
        "Controller 1",
        "Controller 2",
    }
    controller = next(c for c in controllers if c.token == CONTROLLER_1)
    assert controller.type_name == "U-Prox IP400"
    assert controller.firmware == "8.48"
    assert controller.health is HealthStatus.TROUBLE
    assert controller.mains_controlled

    doors = PROFILE.parse_list(ItemKind.DOOR, data)
    door = next(d for d in doors if d.token == DOOR_2)
    assert door.controller_token == CONTROLLER_2
    assert door.direction_of(door.entrance_token) is AccessDirection.IN
    assert door.direction_of(12345) is None

    outputs = PROFILE.parse_list(ItemKind.OUTPUT, data)
    lock_relays = [o for o in outputs if o.is_door_lock]
    assert {o.connected_to_token for o in lock_relays} == {320, 330, DOOR_1, DOOR_2}

    events = PROFILE.parse_events(data)
    assert [e.token for e in events] == sorted(e.token for e in events)
    assert events[0].card == "5678"
    assert events[0].user_name == "Resident 1"


@pytest.mark.parametrize(
    ("version", "operations", "profile", "tested"),
    [
        ("1.6.7988", None, "v1_6", True),
        ("1.6.9000", None, "v1_6", True),
        ("1.7.0", None, "v1_6", False),
        ("2.0.1", None, "v1_6", False),
        ("1.5.100", None, "legacy", False),
        (None, None, "legacy", False),
    ],
)
def test_profile_selection(
    version: str | None, operations: frozenset[str] | None, profile: str, tested: bool
) -> None:
    selected = select_profile(ServerInfo(version, operations))
    assert selected.key == profile
    assert selected.tested is tested


def test_profile_override() -> None:
    assert select_profile(V1_6, "legacy").key == "legacy"
    assert select_profile(V1_6, "auto").key == "v1_6"
    with pytest.raises(UProxUnsupportedError):
        select_profile(V1_6, "nonexistent")


def test_capabilities_follow_operations() -> None:
    operations = frozenset(load_fixture()["operations"])
    full = select_profile(ServerInfo(V1_6.version, operations))
    assert Capability.OUTPUT_CONTROL in full.capabilities
    reduced = select_profile(
        ServerInfo(V1_6.version, operations - {"DeviceOutputActivate", "DoorBlockAll"})
    )
    assert Capability.OUTPUT_CONTROL not in reduced.capabilities
    assert Capability.ALL_DOORS not in reduced.capabilities
    assert Capability.DOOR_MODES in reduced.capabilities
    legacy = select_profile(ServerInfo(None, None))
    assert Capability.OUTPUT_CONTROL not in legacy.capabilities


def test_parse_help_operations() -> None:
    html = '<a href="help/operations/DoorLock">x</a><a href="/json/help/operations/VersionGet">'
    assert parse_help_operations(html) == {"DoorLock", "VersionGet"}


def test_event_categories() -> None:
    assert event_category(8, True) == "access_granted"
    assert event_category(2, False) == "access_denied"
    assert event_category(98, True) == "passage"
    assert event_category(999, True) == "access_granted"
    assert event_category(999, False) == "other"
    assert event_category(None, None) == "other"


def test_parse_push_ignores_noise() -> None:
    update = PROFILE.parse_push(
        {"EventColumns": ["a"], "NextToken": 5, "UserSID": "1", "Language": ""}
    )
    assert not update
    update = PROFILE.parse_push({"Version": V1_6.version})
    assert update.version == V1_6.version


async def test_client_connect_and_snapshot(
    client: UProxClient, fake_server: FakeUProxServer
) -> None:
    auth = await client.connect()
    assert auth.can("SecurityDoorControl")
    assert client.server.version == fake_server.version
    assert client.profile.key == "v1_6"
    snapshot = await client.fetch_snapshot()
    assert len(snapshot.controllers) == 3
    assert len(snapshot.doors) == 4
    assert snapshot.lock_output_for_door(DOOR_2) is not None
    assert await client.fetch_latest_event_token() == fake_server.latest_event_token
    await client.close()
    assert fake_server.ops_called("Logout")


async def test_client_invalid_auth(client: UProxClient, fake_server: FakeUProxServer) -> None:
    fake_server.password_hash = password_hash("another")
    with pytest.raises(UProxAuthError):
        await client.connect()


async def test_client_cannot_connect(client: UProxClient, fake_server: FakeUProxServer) -> None:
    await fake_server.close()
    with pytest.raises(UProxConnectionError):
        await client.connect()


async def test_client_relogin_after_session_expired(
    connected: UProxClient, fake_server: FakeUProxServer
) -> None:
    first_sid = connected.auth.user_sid
    fake_server.expire_sessions()
    snapshot = await connected.fetch_snapshot()
    assert snapshot.doors
    assert connected.auth.user_sid != first_sid
    assert len(fake_server.ops_called("Authenticate")) == 2


async def test_detection_of_legacy_server(
    client: UProxClient, fake_server: FakeUProxServer
) -> None:
    fake_server.version = None  # no VersionGet
    fake_server.help_enabled = False
    await client.connect()
    assert client.server.version is None
    assert client.server.operations is None
    assert client.profile.key == "legacy"
    assert not client.has(Capability.OUTPUT_CONTROL)
    with pytest.raises(UProxUnsupportedError):
        await client.set_output(1, 0, True)


async def test_door_commands(connected: UProxClient, fake_server: FakeUProxServer) -> None:
    for mode in (DoorMode.BLOCKED, DoorMode.FREE_PASS, DoorMode.NORMAL):
        await connected.set_door_mode(DOOR_1, mode)
    for direction in AccessDirection:
        await connected.door_access(DOOR_1, direction)
    for operation in ("DoorBlock", "DoorUnlock", "DoorLock", "DoorAccessIn", "DoorAccessOut"):
        assert fake_server.tokens_called(operation) == [DOOR_1]
    assert fake_server.door(DOOR_1)["HardwareState"] == 0


async def test_push_connection(connected: UProxClient, fake_server: FakeUProxServer) -> None:
    updates: list[PushUpdate] = []
    connection = connected.create_push_connection(updates.append)
    await connection.connect()
    await connected.subscribe_push(connection)
    assert fake_server.hub_sessions == [connected.auth.user_sid]
    await connected.fetch_snapshot(subscribe=True)
    await connected.set_door_mode(330, DoorMode.BLOCKED)
    await wait_for(lambda: any(ItemKind.DOOR in u.items for u in updates))
    door_updates = [u for u in updates if ItemKind.DOOR in u.items]
    assert door_updates[-1].items[ItemKind.DOOR][0].mode is DoorMode.BLOCKED
    assert any(u.version == fake_server.version for u in updates)
    await connection.close()
    assert connection.close_reason == "closed"
    assert not connection.connected
