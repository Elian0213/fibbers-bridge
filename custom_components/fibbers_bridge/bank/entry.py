"""Setting up, reloading and removing a bank entry."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError

from ..const import PLATFORMS
from .api import InvalidPrivateKey
from .coordinator import BankCoordinator, async_remove_bank
from .household_coordinator import (
    HouseholdCoordinator,
    async_banks,
    async_forget_entry,
    async_household_changed,
    async_rebuild_household,
    async_release,
    host_entry_id,
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Start syncing one bank and add its finance sensors; the oldest bank hosts the household."""
    banks = await async_banks(hass)
    coordinator = banks.coordinators[entry.entry_id] = BankCoordinator(hass, entry, banks.db)
    entry.async_on_unload(lambda: async_release(hass, entry.entry_id))
    async_rebuild_household(hass)
    try:
        await coordinator.async_setup()
    except InvalidPrivateKey as err:
        # Not a re-auth case: a new consent can't fix a broken key.
        raise ConfigEntryError(
            f"The stored Enable Banking key is unusable ({err}); remove the bank and add it again"
        ) from err
    entry.async_on_unload(coordinator.async_shutdown_listeners)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    entry.async_on_unload(coordinator.async_add_listener(lambda: async_household_changed(hass)))
    if host_entry_id(hass) == entry.entry_id:
        if (previous := banks.host) is not None:
            # An older entry came back: the one that stood in drops the household.
            hass.config_entries.async_schedule_reload(previous.config_entry.entry_id)
        banks.host = HouseholdCoordinator(hass, entry, banks)
        await banks.host.async_config_entry_first_refresh()
    else:
        async_household_changed(hass)
    entry.async_on_unload(entry.add_update_listener(_async_reload_on_options))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop the entry's stored transactions and close the Enable Banking session,
    which revokes the bank consent where the bank allows."""
    await async_remove_bank(hass, entry)
    await async_forget_entry(hass, entry)


async def _async_reload_on_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload when the options change (a re-auth reloads by itself)."""
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None or dict(entry.options) != coordinator.options_snapshot:
        await hass.config_entries.async_reload(entry.entry_id)
