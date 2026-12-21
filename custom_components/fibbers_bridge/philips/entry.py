"""Setting up and unloading a Philips TV entry: an Ambilight colour source."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from ..const import DOMAIN, PLATFORMS
from .ambilight import AmbilightSource, stop_all_syncs

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data[DOMAIN]["sources"][entry.entry_id] = AmbilightSource(hass, entry.entry_id, entry.data)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _LOGGER.debug("Fibbers Bridge: Ambilight source %s ready", entry.data[CONF_HOST])
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    await stop_all_syncs(hass, entry.entry_id)
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded and (source := hass.data[DOMAIN]["sources"].pop(entry.entry_id, None)):
        await source.async_close()
    return unloaded
