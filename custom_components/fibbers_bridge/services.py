"""Every action and websocket command, registered once in `async_setup`."""

from __future__ import annotations

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .actions import register_services
from .appletv import services as appletv
from .bank import services as bank
from .household import services as household
from .philips import services as philips
from .probe import services as probe

AREAS = (appletv, philips, probe, bank, household)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    for area in AREAS:
        register_services(hass, area.SERVICES)
        for command in area.WS_COMMANDS:
            websocket_api.async_register_command(hass, command)
