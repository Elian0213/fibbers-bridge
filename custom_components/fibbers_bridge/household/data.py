"""What the bank entries and the household entry share while they're loaded.

One transaction database, the bank coordinators, the household coordinator and
the household as the bank entries make it up. The database opens with the first
of these entries and closes with the last.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.util.hass_dict import HassKey

from ..bank.settings import settings
from ..bank.store import FILENAME, TransactionStore
from ..const import CONF_KIND, DOMAIN, KIND_BANK, KIND_HOUSEHOLD
from ..finance.household import Household, build
from ..finance.payday import Period
from ..finance.transactions import Names, names
from .config import HouseholdConfig

if TYPE_CHECKING:
    from ..bank.coordinator import BankCoordinator
    from .coordinator import HouseholdCoordinator


def _no_holiday(_: date) -> str | None:
    return None


@dataclass(slots=True)
class FinanceData:
    db: TransactionStore
    banks: dict[str, BankCoordinator] = field(default_factory=dict)  # by entry id
    household: HouseholdCoordinator | None = None
    home: Household = field(default_factory=Household)
    config: HouseholdConfig | None = None  # None: no household entry yet, the defaults apply
    period: Period | None = None  # the household's pay period, once worked out
    holiday: Callable[[date], str | None] = _no_holiday  # the household country's holiday names
    overrides: dict[str, str] = field(default_factory=dict)  # transaction key → category set by hand
    unsub_stop: CALLBACK_TYPE | None = None


FINANCE: HassKey[FinanceData] = HassKey(f"{DOMAIN}_finance")


def finance(hass: HomeAssistant) -> FinanceData | None:
    return hass.data.get(FINANCE)


async def async_finance(hass: HomeAssistant) -> FinanceData:
    """The shared state; the first caller opens the database."""
    if (data := hass.data.get(FINANCE)) is not None:
        return data
    data = hass.data[FINANCE] = FinanceData(TransactionStore(hass.config.path(FILENAME)))

    async def on_stop(_: Event) -> None:
        data.unsub_stop = None
        await _async_close(hass, data)

    data.unsub_stop = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, on_stop)
    await data.db.async_open()
    data.overrides = await data.db.async_overrides()
    return data


async def async_release(hass: HomeAssistant) -> None:
    """An entry let go; the last one closes the database."""
    if (data := hass.data.get(FINANCE)) is None or data.banks or data.household is not None:
        return
    if data.unsub_stop is not None:
        data.unsub_stop()
    await _async_close(hass, data)


async def _async_close(hass: HomeAssistant, data: FinanceData) -> None:
    if hass.data.get(FINANCE) is data:
        hass.data.pop(FINANCE)
        await data.db.async_close()


def entries_of(hass: HomeAssistant, kind: str) -> list[ConfigEntry]:
    """This integration's entries of one kind, oldest first."""
    return sorted(
        (e for e in hass.config_entries.async_entries(DOMAIN) if e.data.get(CONF_KIND) == kind),
        key=lambda e: (e.created_at, e.entry_id),
    )


def bank_entries(hass: HomeAssistant) -> list[ConfigEntry]:
    return entries_of(hass, KIND_BANK)


def household_entry(hass: HomeAssistant) -> ConfigEntry | None:
    return next(iter(entries_of(hass, KIND_HOUSEHOLD)), None)


@callback
def async_banks_changed(hass: HomeAssistant) -> None:
    """A bank entry synced or re-derived: the household works itself out again."""
    if (data := hass.data.get(FINANCE)) is not None and data.household is not None:
        data.household.async_recompute()


@callback
def async_rebuild_home(hass: HomeAssistant) -> None:
    """Bank entries or the household's settings changed: rebuild the household
    and let every bank sort its transactions again."""
    if (data := hass.data.get(FINANCE)) is None:
        return
    config = data.config or HouseholdConfig()
    banks = sorted(data.banks.values(), key=lambda c: (c.config_entry.created_at, c.config_entry.entry_id))
    data.home = build(
        (bank.member for bank in banks),
        config.joint_name,
        config.savings_prefix,
        settings(hass).own_ibans(),
        config.savings_account,
    )
    for bank in banks:
        bank.rederive()


def account_names(hass: HomeAssistant) -> Names:
    """How transactions name the household's accounts and categories."""
    store = settings(hass)
    data = hass.data.get(FINANCE)
    return names(
        data.home if data else Household(), store.savings_pattern, store.labels(), store.savings_names()
    )
