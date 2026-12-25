"""Setting up the household entry: the household's settings and sensors."""

from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from ..const import HOUSEHOLD_PLATFORMS, SUB_CATEGORY
from ..finance.rules import ADDED_KEYWORDS, NOW_WHOLE_WORDS
from .config import from_entry
from .coordinator import HouseholdConfigEntry, HouseholdCoordinator, holiday_names
from .data import FinanceData, async_finance, async_rebuild_home, async_release


async def async_setup_entry(hass: HomeAssistant, entry: HouseholdConfigEntry) -> bool:
    data = await async_finance(hass)
    await _async_apply(hass, entry, data)
    coordinator = data.household = entry.runtime_data = HouseholdCoordinator(hass, entry, data)

    async def release() -> None:
        data.household = data.config = data.period = None
        async_rebuild_home(hass)
        await async_release(hass)

    entry.async_on_unload(release)
    await coordinator.async_config_entry_first_refresh()
    entry.async_on_unload(entry.add_update_listener(_async_updated))
    await hass.config_entries.async_forward_entry_setups(entry, HOUSEHOLD_PLATFORMS)
    # The day budget names the number and the button, which may have come after it.
    coordinator.async_update_listeners()
    return True


@callback
def async_correct_keywords(hass: HomeAssistant, entry: HouseholdConfigEntry) -> None:
    """The corrections to the default keywords, in the categories made from them.
    A keyword the household already has somewhere stays where it is."""
    categories = [s for s in entry.subentries.values() if s.subentry_type == SUB_CATEGORY]
    known = {keyword for s in categories for keyword in s.data.get("keywords") or ()}
    for subentry in categories:
        before = list(subentry.data.get("keywords") or ())
        after = [NOW_WHOLE_WORDS.get(keyword, keyword) for keyword in before]
        after += [k for k in ADDED_KEYWORDS.get(subentry.data["key"], ()) if k not in known]
        if after != before:
            hass.config_entries.async_update_subentry(
                entry, subentry, data={**subentry.data, "keywords": after}
            )


async def async_unload_entry(hass: HomeAssistant, entry: HouseholdConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, HOUSEHOLD_PLATFORMS)


async def _async_apply(hass: HomeAssistant, entry: HouseholdConfigEntry, data: FinanceData) -> None:
    """Read the options and subentries; load the holidays when the country changed."""
    before = data.config.holiday_country if data.config else None
    data.config = from_entry(entry, hass.config.country)
    if data.config.holiday_country != before:
        data.holiday = await hass.async_add_executor_job(
            holiday_names, data.config.holiday_country, dt_util.now().year, hass.config.language
        )
    async_rebuild_home(hass)


async def _async_updated(hass: HomeAssistant, entry: HouseholdConfigEntry) -> None:
    """Options or a subentry changed: the banks sort again and the household
    recomputes, without a reload. A category that came, went or was renamed
    needs its sensor added, dropped or renamed: that one reloads."""
    data = await async_finance(hass)
    before = data.config.labels() if data.config else {}
    await _async_apply(hass, entry, data)
    if data.config is not None and data.config.labels() != before:
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return
    entry.runtime_data.async_recompute()
