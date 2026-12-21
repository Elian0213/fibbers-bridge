"""What the TV, Apple TV and probe areas keep while Home Assistant runs.

Per-entry objects live on `entry.runtime_data`; this holds what spans entries.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .philips.fanout import Fanout

if TYPE_CHECKING:
    from .appletv.touch import TouchLane
    from .philips.ambilight import AmbilightSync
    from .probe.notebook import ProbeJournal


@dataclass(slots=True)
class BridgeData:
    syncs: dict[str, AmbilightSync] = field(default_factory=dict)  # by target light
    subscribers: Fanout = field(default_factory=Fanout)  # Ambilight colour streams
    probe_subscribers: Fanout = field(default_factory=Fanout)
    touch_lanes: dict[str, TouchLane] = field(default_factory=dict)  # by Apple TV device
    key_locks: dict[str, asyncio.Lock] = field(default_factory=dict)  # by TV host
    journal: ProbeJournal | None = None


DATA: HassKey[BridgeData] = HassKey(f"{DOMAIN}_bridge")


def bridge_data(hass: HomeAssistant) -> BridgeData:
    if (data := hass.data.get(DATA)) is None:
        data = hass.data[DATA] = BridgeData()
    return data
