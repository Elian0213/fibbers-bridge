"""The sensor platform: a bank's finance sensors, or a Philips TV's colour sensor."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_KIND, KIND_BANK

PARALLEL_UPDATES = 0  # coordinator and push entities: nothing to throttle

if TYPE_CHECKING:  # HA 2025.3+; only a type here, so older cores still load
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    if entry.data.get(CONF_KIND) == KIND_BANK:
        from .bank.sensor import async_setup_entry as setup  # noqa: PLC0415
    else:
        from .philips.sensor import async_setup_entry as setup  # noqa: PLC0415
    await setup(hass, entry, async_add_entities)
