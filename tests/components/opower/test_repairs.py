"""Test the Opower repairs."""

from unittest.mock import AsyncMock

from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.opower.const import DOMAIN
from homeassistant.components.recorder import Recorder
from homeassistant.components.repairs import DOMAIN as REPAIRS_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component


async def test_unsupported_utility_fix_flow(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the unsupported utility fix flow."""
    assert await async_setup_component(hass, REPAIRS_DOMAIN, {REPAIRS_DOMAIN: {}})

    mock_config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "utility": "Unsupported Utility",
            "username": "test-user",
            "password": "test-password",
        },
        title="My Unsupported Utility",
    )
    mock_config_entry.add_to_hass(hass)

    # Setting up the component with an unsupported utility should
    # fail and create an issue
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert (
        mock_config_entry.reason
        == "The utility Unsupported Utility is no longer supported"
    )

    # Verify the issue was created correctly
    issue_id = f"unsupported_utility_{mock_config_entry.entry_id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == "unsupported_utility"
    assert issue.is_fixable is True
    assert issue.config_entry_id == mock_config_entry.entry_id
    assert issue.data == {
        "entry_id": mock_config_entry.entry_id,
        "utility": "Unsupported Utility",
        "title": "My Unsupported Utility",
    }

    http_client = await hass_client()

    # Start the repair flow
    data = await start_repair_fix_flow(http_client, DOMAIN, issue_id)
    flow_id = data["flow_id"]

    # The flow should go directly to the confirm step
    assert data["step_id"] == "confirm"
    assert data["description_placeholders"] == {
        "utility": "Unsupported Utility",
        "title": "My Unsupported Utility",
    }

    # Submit the confirmation form
    data = await process_repair_fix_flow(http_client, flow_id, json={})

    # The flow should complete and create an empty entry, signaling success
    assert data["type"] == "create_entry"

    await hass.async_block_till_done()

    # Check that the config entry has been removed
    assert hass.config_entries.async_get_entry(mock_config_entry.entry_id) is None
    # Check that the issue has been resolved
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)


async def test_unsupported_utility_fix_flow_already_removed(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test fix flow succeeds cleanly if the config entry was already removed."""
    assert await async_setup_component(hass, REPAIRS_DOMAIN, {REPAIRS_DOMAIN: {}})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "utility": "Unsupported Utility",
            "username": "test-user",
            "password": "test-password",
        },
        title="My Unsupported Utility",
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    issue_id = f"unsupported_utility_{entry.entry_id}"
    http_client = await hass_client()
    data = await start_repair_fix_flow(http_client, DOMAIN, issue_id)
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    result = await process_repair_fix_flow(http_client, data["flow_id"], json={})
    assert result["type"] == "create_entry"


async def test_unsupported_utility_issue_deleted_on_setup(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test stale unsupported_utility issue is deleted when setup succeeds."""
    issue_id = f"unsupported_utility_{mock_config_entry.entry_id}"
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=mock_config_entry.entry_id,
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key="unsupported_utility",
        translation_placeholders={"utility": "Old Utility"},
    )
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
