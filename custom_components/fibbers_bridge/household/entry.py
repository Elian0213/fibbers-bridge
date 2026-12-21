"""Setting up the household entry: the household's settings and sensors."""

from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from ..bank.settings import CATEGORIES_CHANGE, LANGUAGE, async_load_settings, settings
from ..const import PLATFORMS
from .config import from_options
from .coordinator import HouseholdConfigEntry, HouseholdCoordinator, holiday_names
from .data import FinanceData, async_finance, async_rebuild_home, async_release


async def async_setup_entry(hass: HomeAssistant, entry: HouseholdConfigEntry) -> bool:
    await async_load_settings(hass)
    data = await async_finance(hass)
    await _async_apply(hass, entry, data)
    coordinator = data.household = entry.runtime_data = HouseholdCoordinator(hass, entry, data)

    async def release() -> None:
        data.household = data.config = data.period = None
        async_rebuild_home(hass)
        await async_release(hass)

    entry.async_on_unload(release)
    entry.async_on_unload(settings(hass).async_listen(lambda changed: _settings_changed(hass, entry, changed)))
    await coordinator.async_config_entry_first_refresh()
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: HouseholdConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_apply(hass: HomeAssistant, entry: HouseholdConfigEntry, data: FinanceData) -> None:
    """Read the options; load the holidays when the country changed."""
    before = data.config.holiday_country if data.config else None
    data.config = from_options(entry.options, hass.config.country)
    if data.config.holiday_country != before:
        data.holiday = await hass.async_add_executor_job(
            holiday_names, data.config.holiday_country, dt_util.now().year, settings(hass).language
        )
    async_rebuild_home(hass)


async def _async_options_updated(hass: HomeAssistant, entry: HouseholdConfigEntry) -> None:
    """New settings apply without a reload: the banks sort again, the household recomputes."""
    data = await async_finance(hass)
    await _async_apply(hass, entry, data)
    entry.runtime_data.async_recompute()


@callback
def _settings_changed(hass: HomeAssistant, entry: HouseholdConfigEntry, changed: set[str]) -> None:
    """A category that comes or goes adds or drops its sensor, and the language
    reloads the holiday names: both by a reload. Anything else recomputes."""
    if changed & {CATEGORIES_CHANGE, LANGUAGE}:
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return
    async_rebuild_home(hass)
    entry.runtime_data.async_recompute()
