"""The number platform: the household's."""

from __future__ import annotations

from .household.number import async_setup_entry as async_setup_entry

PARALLEL_UPDATES = 0  # nothing to throttle: they only change the household's own settings
