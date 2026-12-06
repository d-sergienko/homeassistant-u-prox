"""Tests of the config, reauth, reconfigure and options flows."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from homeassistant.config_entries import SOURCE_USER, ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.u_prox.const import (
    CONF_API_PROFILE,
    CONF_PASSWORD_HASH,
    CONF_RESYNC_INTERVAL,
    CONF_SCAN_INTERVAL,
    CONF_SERVER_VERSION,
    DOMAIN,
)

from .fake_server import HOST, PASSWORD, USERNAME, FakeUProxServer


def _user_input(server: FakeUProxServer, **overrides: Any) -> dict[str, Any]:
    return {
        **server.connection,
        "host": f" {HOST} ",  # stripped by the flow
        "username": USERNAME,
        "password": PASSWORD,
        **overrides,
    }


async def _submit_user(
    hass: HomeAssistant, server: FakeUProxServer, **overrides: Any
) -> ConfigFlowResult:
    """Start the user flow and submit the server settings."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["step_id"] == "user"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], _user_input(server, **overrides)
    )


async def test_user_flow_creates_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_server: FakeUProxServer
) -> None:
    """The flow creates the entry the other tests use, plus the server version."""
    result = await _submit_user(hass, fake_server)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert (result["title"], result["result"].unique_id) == (
        config_entry.title,
        config_entry.unique_id,
    )
    assert result["data"] == {**config_entry.data, CONF_SERVER_VERSION: fake_server.version}
    # The login of the connection test is closed; the new entry has its own session.
    assert [body["UserSID"] for body in fake_server.ops_called("Logout")] == ["1001"]
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(result["result"].entry_id)
    assert not fake_server.sessions


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"password": "wrong"}, "invalid_auth"),
        ({"port": 1}, "cannot_connect"),
    ],
)
async def test_user_flow_errors_and_recovery(
    hass: HomeAssistant, fake_server: FakeUProxServer, change: dict[str, Any], error: str
) -> None:
    result = await _submit_user(hass, fake_server, **change)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], _user_input(fake_server)
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_not_a_uprox_server(
    hass: HomeAssistant, fake_server: FakeUProxServer
) -> None:
    fake_server.operations.discard("Authenticate")
    fake_server.version = None
    result = await _submit_user(hass, fake_server)
    assert result["errors"] == {"base": "cannot_connect"}


async def test_user_flow_unexpected_error(
    hass: HomeAssistant, fake_server: FakeUProxServer
) -> None:
    with patch(
        "custom_components.u_prox.api.UProxClient.connect",
        side_effect=RuntimeError("boom"),
    ):
        result = await _submit_user(hass, fake_server)
    assert result["errors"] == {"base": "unknown"}


async def test_user_flow_without_door_rights(
    hass: HomeAssistant, fake_server: FakeUProxServer
) -> None:
    fake_server.deny_door_control()
    result = await _submit_user(hass, fake_server)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "no_door_control"
    assert result["description_placeholders"] == {"username": USERNAME}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_duplicate(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_server: FakeUProxServer
) -> None:
    config_entry.add_to_hass(hass)
    result = await _submit_user(hass, fake_server)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert not fake_server.calls


async def test_reauth_flow(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_server: FakeUProxServer
) -> None:
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_PASSWORD_HASH: "OLD"}
    )
    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": USERNAME, "password": "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": USERNAME, "password": PASSWORD}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_PASSWORD_HASH] == fake_server.password_hash
    await hass.async_block_till_done()


async def test_reconfigure_flow(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_server: FakeUProxServer
) -> None:
    expected = (config_entry.title, config_entry.unique_id, dict(config_entry.data))
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        title="U-Prox (old.example)",
        data={**config_entry.data, "host": "old.example"},
        unique_id="old:1",
    )
    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**fake_server.connection, "port": 1}
    )
    assert result["errors"] == {"base": "cannot_connect"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], fake_server.connection
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    title, unique_id, data = expected
    assert (config_entry.title, config_entry.unique_id) == (title, unique_id)
    assert config_entry.data == {**data, CONF_SERVER_VERSION: fake_server.version}
    await hass.async_block_till_done()


async def test_options_flow(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    config_entry = loaded_entry
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_SCAN_INTERVAL: 60, CONF_RESYNC_INTERVAL: 5, CONF_API_PROFILE: "legacy"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert config_entry.options == {
        CONF_SCAN_INTERVAL: 60,
        CONF_RESYNC_INTERVAL: 5,
        CONF_API_PROFILE: "legacy",
    }
    # Reloaded with the forced profile.
    assert config_entry.runtime_data.client.profile.key == "legacy"
