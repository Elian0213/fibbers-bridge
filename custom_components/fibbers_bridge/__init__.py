"""Fibbers Bridge: services and websocket commands for what Home Assistant doesn't
expose, for any card or automation (contract in docs/API.md).

Four kinds of entry: a bank (bank/), the household the banks share (household/),
a Philips TV (philips/) and the plain services entry. Apple TV (appletv/) and the probe journal (probe/) need no entry
of their own. Every action is registered once, in `async_setup` (services.py).
"""

from __future__ import annotations

from types import ModuleType

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import CONF_KIND, DOMAIN, KIND_BANK, KIND_HOUSEHOLD, REMOVED_OPTIONS, RENAMED_OPTIONS
from .runtime import bridge_data
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    data = bridge_data(hass)
    async_setup_services(hass)

    @callback
    def _cancel_lanes(_: Event) -> None:
        for lane in data.touch_lanes.values():
            lane.cancel()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _cancel_lanes)
    return True


def _area(entry: ConfigEntry) -> ModuleType | None:
    """The module that sets up this kind of entry; imported when first needed."""
    kind = entry.data.get(CONF_KIND)
    if kind == KIND_BANK:
        from .bank import entry as area  # noqa: PLC0415
    elif kind == KIND_HOUSEHOLD:
        from .household import entry as area  # noqa: PLC0415
    elif CONF_HOST in entry.data:
        from .philips import entry as area  # noqa: PLC0415
    else:
        return None  # the plain services entry
    return area


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    area = _area(entry)
    return await area.async_setup_entry(hass, entry) if area else True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Global services stay across reloads."""
    area = _area(entry)
    return await area.async_unload_entry(hass, entry) if area else True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """1.2: the bank options 0.11 renamed take their new names, and the ones the
    wallets and plans used go."""
    if entry.version > 1:
        return False  # a newer version's entry
    if entry.minor_version < 2:
        options = dict(entry.options)
        if entry.data.get(CONF_KIND) == KIND_BANK:
            for old, new in RENAMED_OPTIONS.items():
                if old in options:
                    options.setdefault(new, options.pop(old))
            for gone in REMOVED_OPTIONS:
                options.pop(gone, None)
        hass.config_entries.async_update_entry(entry, options=options, minor_version=2)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    if (remove := getattr(_area(entry), "async_remove_entry", None)) is not None:
        await remove(hass, entry)
