"""Unloading a Philips entry closes its HTTP client."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.philips.ambilight import sources
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant


async def test_unload_closes_the_client(hass: HomeAssistant) -> None:
    client = MagicMock()
    client.aclose = AsyncMock()
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_HOST: "192.0.2.10"})
    entry.add_to_hass(hass)
    with patch(
        "custom_components.fibbers_bridge.philips.ambilight._build_client", return_value=client
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    client.aclose.assert_awaited_once()
    assert sources(hass) == []
