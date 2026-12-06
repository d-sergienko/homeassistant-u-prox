"""Fixtures for the U-Prox tests."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.u_prox.const import CONF_PASSWORD_HASH, DOMAIN

from .common import SetupEntry, wait_push
from .fake_server import HOST, USERNAME, FakeUProxServer


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: Any) -> None:
    """Load custom_components/ in every test."""


@pytest.fixture
async def fake_server(socket_enabled: None) -> AsyncGenerator[FakeUProxServer]:
    """Run a fake U-Prox server on localhost."""
    server = FakeUProxServer()
    await server.start()
    yield server
    await server.close()


@pytest.fixture
def config_entry(fake_server: FakeUProxServer) -> MockConfigEntry:
    """Return a config entry pointing to the fake server."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=f"U-Prox ({HOST})",
        unique_id=f"{HOST}:{fake_server.port}",
        data={
            **fake_server.connection,
            "username": USERNAME,
            CONF_PASSWORD_HASH: fake_server.password_hash,
        },
    )


@pytest.fixture
async def setup_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> AsyncGenerator[SetupEntry]:
    """Return a function that sets the entry up; it is unloaded at the end of the test."""

    async def setup() -> MockConfigEntry:
        config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        return config_entry

    yield setup
    if config_entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(config_entry.entry_id)
        await hass.async_block_till_done()


@pytest.fixture
async def loaded_entry(setup_entry: SetupEntry) -> MockConfigEntry:
    """Return the entry, set up, with the push connection up."""
    entry = await setup_entry()
    assert entry.state is ConfigEntryState.LOADED
    await wait_push(entry)
    return entry
