"""`resolve_atv`: device_id -> the core apple_tv entry's runtime_data.atv (internal API)."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fibbers_bridge.appletv.services import resolve_atv
from custom_components.fibbers_bridge.const import APPLE_TV_DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr


class _Manager:
    """Stand-in for core's AppleTVManager — all `resolve_atv` wants is `.atv`."""

    def __init__(self, atv: object) -> None:
        self.atv = atv


def _add_apple_tv_device(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    """Register an apple_tv config entry + a device wired to it; return device_id."""
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(APPLE_TV_DOMAIN, entry.entry_id)},
    )
    return device.id


async def test_resolves_via_runtime_data(hass: HomeAssistant) -> None:
    """HA 2024.6+ path: the manager lives on `entry.runtime_data`."""
    atv = object()
    entry = MockConfigEntry(domain=APPLE_TV_DOMAIN)
    device_id = _add_apple_tv_device(hass, entry)
    entry.runtime_data = _Manager(atv)

    assert resolve_atv(hass, device_id) is atv


async def test_non_apple_tv_entry_is_skipped(hass: HomeAssistant) -> None:
    """A device can carry entries from several integrations; ignore the others."""
    atv = object()
    other = MockConfigEntry(domain="light")
    other.add_to_hass(hass)
    apple = MockConfigEntry(domain=APPLE_TV_DOMAIN)
    apple.add_to_hass(hass)
    apple.runtime_data = _Manager(atv)

    registry = dr.async_get(hass)
    device = registry.async_get_or_create(
        config_entry_id=other.entry_id,
        identifiers={("light", "x")},
    )
    device = registry.async_get_or_create(
        config_entry_id=apple.entry_id,
        identifiers={("light", "x")},
    )

    assert resolve_atv(hass, device.id) is atv


async def test_no_live_connection_raises(hass: HomeAssistant) -> None:
    """Apple TV integration present, but no live pyatv object → clear error."""
    entry = MockConfigEntry(domain=APPLE_TV_DOMAIN)
    device_id = _add_apple_tv_device(hass, entry)
    entry.runtime_data = None  # no manager anywhere

    with pytest.raises(ServiceValidationError) as exc:
        resolve_atv(hass, device_id)
    assert exc.value.translation_key == "atv_not_found"


async def test_integration_not_set_up_raises(hass: HomeAssistant) -> None:
    """No apple_tv entries at all → the 'not set up' message, not a crash."""
    other = MockConfigEntry(domain="light")
    other.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id,
        identifiers={("light", "x")},
    )

    with pytest.raises(ServiceValidationError) as exc:
        resolve_atv(hass, device.id)
    assert exc.value.translation_key == "atv_not_set_up"


async def test_unknown_device_raises(hass: HomeAssistant) -> None:
    """A device_id the registry doesn't know is rejected up front."""
    with pytest.raises(ServiceValidationError) as exc:
        resolve_atv(hass, "does-not-exist")
    assert exc.value.translation_key == "unknown_device"
