"""Tests of the integration set up against the fake server."""

from __future__ import annotations

import asyncio
import copy
from typing import Any
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components.u_prox import async_remove_config_entry_device, untested_version_issue
from custom_components.u_prox.api import ItemKind, password_hash
from custom_components.u_prox.const import DOMAIN, EVENT_ACCESS
from custom_components.u_prox.coordinator import Identifier, hub_identifier, item_identifier
from custom_components.u_prox.diagnostics import async_get_config_entry_diagnostics

from .common import (
    DOOR_1_MODE,
    DOOR_2_ACCESS_IN,
    DOOR_2_EVENT,
    DOOR_2_MODE,
    FREE_RELAY_SWITCH,
    SetupEntry,
    entity_id,
    find_entity,
    wait_for,
    wait_push,
)
from .fake_server import (
    CONTROLLER_2,
    DOOR_1,
    DOOR_2,
    ENTRY_GRANTED,
    LOCK_RELAY,
    FakeUProxServer,
)


def _device(hass: HomeAssistant, entry: MockConfigEntry, identifier: Identifier) -> dr.DeviceEntry:
    device = dr.async_get(hass).async_get_device_by_identifier(identifier, entry.entry_id)
    assert device is not None, identifier
    return device


def _domains(hass: HomeAssistant, entry: MockConfigEntry) -> set[str]:
    """Return the platforms that have entities of the entry."""
    return {e.domain for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}


def _disabled_by(hass: HomeAssistant, entity: str) -> er.RegistryEntryDisabler | None:
    return er.async_get(hass).async_get(entity).disabled_by


async def _enable(hass: HomeAssistant, entry: MockConfigEntry, entity: str) -> None:
    """Enable an entity that is disabled by default; the entry is reloaded."""
    er.async_get(hass).async_update_entity(entity, disabled_by=None)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await wait_push(entry)


async def _call(hass: HomeAssistant, entity: str, service: str, **data: Any) -> None:
    """Call a service of the entity's platform for the entity."""
    await hass.services.async_call(
        entity.split(".")[0], service, {ATTR_ENTITY_ID: entity, **data}, blocking=True
    )


async def test_setup_creates_devices_and_entities(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    entry = loaded_entry
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert len(devices) == 1 + 3 + 4  # server, controllers, doors
    door = _device(hass, entry, item_identifier(entry, ItemKind.DOOR, DOOR_2))
    controller = _device(hass, entry, item_identifier(entry, ItemKind.CONTROLLER, CONTROLLER_2))
    assert door.name == "Door 2"
    assert door.via_device_id == controller.id
    assert controller.model == "U-Prox IP400"
    assert controller.serial_number == "002D00000003"

    states = {
        ("select", DOOR_2_MODE): "normal",
        ("sensor", f"controller_{CONTROLLER_2}_health"): "trouble",
        ("binary_sensor", "push"): "on",
        ("binary_sensor", f"door_{DOOR_2}_lock_released"): "off",
        ("button", DOOR_2_ACCESS_IN): "unknown",
    }
    for (platform, suffix), state in states.items():
        assert hass.states.get(entity_id(hass, entry, platform, suffix)).state == state, suffix
    # Door control is the mode select and the buttons only: no lock entity.
    assert "lock" not in _domains(hass, entry)
    # Free relays and all-doors buttons exist but are disabled.
    for platform, suffix in (
        ("switch", FREE_RELAY_SWITCH),
        ("button", "all_doors_blocked"),
    ):
        assert (
            _disabled_by(hass, entity_id(hass, entry, platform, suffix))
            is er.RegistryEntryDisabler.INTEGRATION
        )
    # Door lock relays are not switches.
    lock_relay = f"controller_{CONTROLLER_2}_output_{LOCK_RELAY}"
    assert find_entity(hass, entry, "switch", lock_relay) is None


async def test_select_mode_waits_for_push(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_server: FakeUProxServer
) -> None:
    mode = entity_id(hass, loaded_entry, "select", DOOR_1_MODE)
    for option, operation in (
        ("blocked", "DoorBlock"),
        ("free_pass", "DoorUnlock"),
        ("normal", "DoorLock"),
    ):
        await _call(hass, mode, "select_option", option=option)
        assert fake_server.tokens_called(operation) == [DOOR_1]
        assert hass.states.get(mode).state == option


async def test_access_buttons(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_server: FakeUProxServer
) -> None:
    buttons = {
        operation: entity_id(hass, loaded_entry, "button", f"door_{DOOR_1}_{key}")
        for operation, key in (("DoorAccessIn", "access_in"), ("DoorAccessOut", "access_out"))
    }
    # No exit reader: "out" is created disabled.
    assert _disabled_by(hass, buttons["DoorAccessOut"]) is er.RegistryEntryDisabler.INTEGRATION
    await _enable(hass, loaded_entry, buttons["DoorAccessOut"])
    for operation, button in buttons.items():
        await _call(hass, button, "press")
        assert fake_server.tokens_called(operation) == [DOOR_1]


async def test_lock_relay_push(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_server: FakeUProxServer
) -> None:
    sensor = entity_id(hass, loaded_entry, "binary_sensor", f"door_{DOOR_2}_lock_released")
    relay = fake_server.output(LOCK_RELAY)
    relay["ModificationStatus"] = 1
    for hardware_state, state in ((1, "on"), (0, "off")):
        relay["HardwareState"] = hardware_state
        await fake_server.push_items("DeviceOutput", [relay])
        await wait_for(lambda state=state: hass.states.get(sensor).state == state)


async def test_access_event(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_server: FakeUProxServer
) -> None:
    events = async_capture_events(hass, EVENT_ACCESS)
    event_entity = entity_id(hass, loaded_entry, "event", DOOR_2_EVENT)
    new_event = fake_server.new_event(Message=ENTRY_GRANTED)
    await fake_server.add_event(new_event)
    await wait_for(lambda: bool(events))

    data = events[0].data
    assert data["door"] == "Door 2"
    assert data["direction"] == "in"
    assert data["category"] == "access_granted"
    assert data["card"] == "5678"
    assert data["user"] == "Resident 1"
    assert data["device_id"] is not None

    state = hass.states.get(event_entity)
    assert state.attributes["event_type"] == "access_granted"
    assert state.attributes["card"] == "5678"

    # The same event again is ignored.
    await fake_server.push({"Event": [new_event]})
    await asyncio.sleep(0.1)
    await hass.async_block_till_done()
    assert len(events) == 1


async def test_polling_without_push(
    hass: HomeAssistant, setup_entry: SetupEntry, fake_server: FakeUProxServer
) -> None:
    fake_server.push_enabled = False
    entry = await setup_entry()
    coordinator = entry.runtime_data.coordinator
    assert not coordinator.push_connected
    assert hass.states.get(entity_id(hass, entry, "binary_sensor", "push")).state == "off"

    mode = entity_id(hass, entry, "select", DOOR_1_MODE)
    await _call(hass, mode, "select_option", option="blocked")
    assert hass.states.get(mode).state == "blocked"

    # Events are polled too.
    events = async_capture_events(hass, EVENT_ACCESS)
    new_event = fake_server.new_event()
    fake_server.data["Event"].append(new_event)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert [e.data["event_token"] for e in events] == [new_event["Token"]]


async def test_session_expiry_renews_push(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_server: FakeUProxServer
) -> None:
    coordinator = loaded_entry.runtime_data.coordinator
    fake_server.expire_sessions()
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.last_update_success
    assert len(fake_server.ops_called("Authenticate")) == 2
    # The push connection is rebuilt for the new session.
    await wait_for(lambda: len(fake_server.hub_sessions) == 2 and coordinator.push_connected, 15)
    assert fake_server.hub_sessions[-1] in fake_server.sessions


async def test_unload_logs_out(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_server: FakeUProxServer
) -> None:
    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert loaded_entry.state is ConfigEntryState.NOT_LOADED
    assert fake_server.ops_called("Logout")
    assert not fake_server.sessions


async def test_invalid_credentials_start_reauth(
    hass: HomeAssistant, setup_entry: SetupEntry, fake_server: FakeUProxServer
) -> None:
    fake_server.password_hash = password_hash("another")
    entry = await setup_entry()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert any(flow["context"]["source"] == "reauth" for flow in flows)


async def test_server_down_retries(setup_entry: SetupEntry, fake_server: FakeUProxServer) -> None:
    await fake_server.close()
    assert (await setup_entry()).state is ConfigEntryState.SETUP_RETRY


async def test_untested_version_raises_issue(
    hass: HomeAssistant, setup_entry: SetupEntry, fake_server: FakeUProxServer
) -> None:
    fake_server.version = "1.7.1"
    entry = await setup_entry()
    issue = ir.async_get(hass).async_get_issue(DOMAIN, untested_version_issue(entry))
    assert issue is not None
    assert issue.translation_placeholders["version"] == "1.7.1"
    assert entry.data["server_version"] == "1.7.1"


async def test_no_door_control_rights(
    hass: HomeAssistant, setup_entry: SetupEntry, fake_server: FakeUProxServer
) -> None:
    fake_server.deny_door_control()
    entry = await setup_entry()
    assert not {"select", "button"} & _domains(hass, entry)
    assert entity_id(hass, entry, "sensor", f"door_{DOOR_2}_health")


async def test_diagnostics_redact_secrets(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    diagnostics = await async_get_config_entry_diagnostics(hass, loaded_entry)
    assert diagnostics["entry"]["data"]["password_hash"] == "**REDACTED**"
    assert diagnostics["entry"]["data"]["username"] == "**REDACTED**"
    assert diagnostics["server"]["profile"] == "v1_6"
    assert len(diagnostics["snapshot"]["Door"]) == 4
    assert diagnostics["push_connected"] is True


async def test_mode_confirmed_by_late_push(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_server: FakeUProxServer
) -> None:
    """The service call returns only after the push confirms the new mode."""
    fake_server.door_push_delay = 0.3
    mode = entity_id(hass, loaded_entry, "select", DOOR_1_MODE)
    await _call(hass, mode, "select_option", option="blocked")
    assert hass.states.get(mode).state == "blocked"


async def test_mode_not_confirmed(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    fake_server: FakeUProxServer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_server.door_push_delay = None  # the controller ignores the command
    mode = entity_id(hass, loaded_entry, "select", DOOR_1_MODE)
    lists_before = len(fake_server.ops_called("DoorGetList"))
    with patch("custom_components.u_prox.coordinator.COMMAND_CONFIRM_TIMEOUT", 0.2):
        await _call(hass, mode, "select_option", option="blocked")
    await hass.async_block_till_done()
    assert hass.states.get(mode).state == "normal"
    assert "has not switched yet" in caplog.text
    # A resync is requested to show the real state.
    await wait_for(lambda: len(fake_server.ops_called("DoorGetList")) > lists_before)


async def test_command_failure(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_server: FakeUProxServer
) -> None:
    fake_server.fail_ops["DoorBlock"] = 7
    with pytest.raises(HomeAssistantError) as err:
        await _call(
            hass,
            entity_id(hass, loaded_entry, "select", DOOR_1_MODE),
            "select_option",
            option="blocked",
        )
    assert err.value.translation_key == "command_failed"
    assert "DoorBlock failed" in err.value.translation_placeholders["error"]


async def test_door_added_and_removed_by_push(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_server: FakeUProxServer
) -> None:
    entry = loaded_entry
    new_door = copy.deepcopy(fake_server.door(DOOR_2))
    new_door.update(Token=230, Name="New gate", EntranceToken=231, ModificationStatus=0)
    await fake_server.push_items("Door", [new_door])
    await wait_for(lambda: find_entity(hass, entry, "select", "door_230_mode") is not None)
    mode = entity_id(hass, entry, "select", "door_230_mode")
    assert hass.states.get(mode).state == "normal"

    device = _device(hass, entry, item_identifier(entry, ItemKind.DOOR, 230))
    controller = _device(hass, entry, item_identifier(entry, ItemKind.CONTROLLER, CONTROLLER_2))
    assert device.name == "New gate"
    assert device.via_device_id == controller.id
    assert not await async_remove_config_entry_device(hass, entry, device)

    # Renamed on the server.
    new_door.update(Name="Main gate", ModificationStatus=1)
    await fake_server.push_items("Door", [new_door])
    await wait_for(lambda: dr.async_get(hass).async_get(device.id).name == "Main gate")

    # Deleted on the server: unavailable, and the device may be removed.
    new_door["ModificationStatus"] = 2
    await fake_server.push_items("Door", [new_door])
    await wait_for(lambda: hass.states.get(mode).state == "unavailable")
    assert await async_remove_config_entry_device(hass, entry, device)


async def test_server_upgrade_reloads(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_server: FakeUProxServer
) -> None:
    fake_server.version = "1.6.8100"
    await fake_server.push({"Version": "1.6.8100"})
    await wait_for(
        lambda: (
            loaded_entry.state is ConfigEntryState.LOADED
            and loaded_entry.runtime_data.client.server.version == "1.6.8100"
        ),
    )
    assert loaded_entry.data["server_version"] == "1.6.8100"
    hub = _device(hass, loaded_entry, hub_identifier(loaded_entry))
    assert hub.sw_version == "1.6.8100"


async def test_output_switch(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_server: FakeUProxServer
) -> None:
    """Free relays become switches (fake server only: never toggled on the live one)."""
    switch = entity_id(hass, loaded_entry, "switch", FREE_RELAY_SWITCH)
    await _enable(hass, loaded_entry, switch)
    assert hass.states.get(switch).state == "off"

    for service, operation, state in (
        ("turn_on", "DeviceOutputActivate", "on"),
        ("turn_off", "DeviceOutputDeactivate", "off"),
    ):
        await _call(hass, switch, service)
        (call,) = fake_server.ops_called(operation)
        assert (call["DeviceToken"], call["OutputIndex"]) == (CONTROLLER_2, 1)
        await wait_for(lambda state=state: hass.states.get(switch).state == state)


async def test_ukrainian_language(
    hass: HomeAssistant, setup_entry: SetupEntry, fake_server: FakeUProxServer
) -> None:
    """Ukrainian Home Assistant: Ukrainian names, and server texts asked for in "ua"."""
    hass.config.language = "uk"
    fake_server.push_enabled = False
    entry = await setup_entry()

    languages = {body.get("Language") for op, body in fake_server.calls if op != "Authenticate"}
    assert languages == {"ua"}
    for platform, suffix, name in (
        ("select", DOOR_2_MODE, "Door 2 Режим"),
        ("button", DOOR_2_ACCESS_IN, "Door 2 Впустити"),
    ):
        state = hass.states.get(entity_id(hass, entry, platform, suffix))
        assert state.attributes["friendly_name"] == name
