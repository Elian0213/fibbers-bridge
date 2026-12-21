"""Setting up, reloading and removing a bank entry."""

from __future__ import annotations

from homeassistant.config_entries import SOURCE_SYSTEM
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError

from ..const import CONF_ACCOUNTS, DOMAIN, PLATFORMS
from ..finance.household import account_key
from ..household.data import (
    async_banks_changed,
    async_finance,
    async_rebuild_home,
    async_release,
    bank_entries,
    household_entry,
)
from .api import InvalidPrivateKey
from .coordinator import BankConfigEntry, BankCoordinator, async_remove_bank
from .settings import async_load_settings


async def async_setup_entry(hass: HomeAssistant, entry: BankConfigEntry) -> bool:
    """Start syncing one bank login; its accounts join the household."""
    await async_load_settings(hass)
    data = await async_finance(hass)
    coordinator = data.banks[entry.entry_id] = BankCoordinator(hass, entry, data)

    async def release() -> None:
        data.banks.pop(entry.entry_id, None)
        async_rebuild_home(hass)
        async_banks_changed(hass)
        await async_release(hass)

    entry.async_on_unload(release)
    async_rebuild_home(hass)
    try:
        await coordinator.async_setup()
    except InvalidPrivateKey as err:
        # Not a re-auth case: a new consent can't fix a broken key.
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="key_unusable", translation_placeholders={"error": str(err)}
        ) from err
    entry.async_on_unload(coordinator.async_shutdown_listeners)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    entry.async_on_unload(coordinator.async_add_listener(lambda: async_banks_changed(hass)))
    async_banks_changed(hass)
    if household_entry(hass) is None:
        hass.async_create_task(
            hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_SYSTEM}),
            eager_start=False,
        )
    entry.async_on_unload(entry.add_update_listener(_async_reload_on_options))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: BankConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: BankConfigEntry) -> None:
    """Drop the entry's stored transactions (except accounts another bank entry
    also links) and close the Enable Banking session, which revokes the bank
    consent where the bank allows."""
    await async_remove_bank(hass, entry)
    others = {
        account_key(a)
        for other in bank_entries(hass)
        if other.entry_id != entry.entry_id
        for a in other.data.get(CONF_ACCOUNTS) or []
    }
    data = await async_finance(hass)
    try:
        await data.db.async_forget({account_key(a) for a in entry.data.get(CONF_ACCOUNTS) or []} - others)
    finally:
        await async_release(hass)


@callback
def _options_changed(entry: BankConfigEntry) -> bool:
    coordinator = getattr(entry, "runtime_data", None)
    return coordinator is None or dict(entry.options) != coordinator.options_snapshot


async def _async_reload_on_options(hass: HomeAssistant, entry: BankConfigEntry) -> None:
    """Reload when the options change (a re-auth reloads by itself)."""
    if _options_changed(entry):
        await hass.config_entries.async_reload(entry.entry_id)
