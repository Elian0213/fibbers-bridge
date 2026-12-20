"""What the bank entries share: the database, the household and its coordinator.

`Banks` holds the transaction database (open while a bank entry is loaded) and
the loaded entries. The household is rebuilt whenever an entry comes or goes.

The oldest enabled bank entry hosts the household. Its `HouseholdCoordinator`
works out incomes, fixed costs and the household's pay period whenever a bank
entry updates, from what the entries hold; it never reads a bank. When the host
goes, the next entry takes over.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
import logging

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from . import fixed_costs, income, merchants, payday
from .bank import HOUSEHOLD, BankCoordinator, household
from .banklogic import Classified
from .const import (
    BANK_MAX_PERIODS,
    CONF_ACCOUNTS,
    CONF_KIND,
    DOMAIN,
    KIND_BANK,
    OPT_FIXED_COSTS,
    OPT_MAIN_EARNER,
)
from .household import account_key, build
from .store import FILENAME, TransactionStore

_LOGGER = logging.getLogger(__name__)

INCOME_KINDS = ("salary", "extra_income")

BANKS = "banks"  # hass.data[DOMAIN] key


@dataclass(slots=True)
class Banks:
    """The database every bank entry shares, open while one of them is loaded."""

    db: TransactionStore
    coordinators: dict[str, BankCoordinator] = field(default_factory=dict)
    host: HouseholdCoordinator | None = None  # on the oldest enabled bank entry
    unsub_stop: CALLBACK_TYPE | None = None


async def async_banks(hass: HomeAssistant) -> Banks:
    """The shared state; the first caller opens the database."""
    domain = hass.data.setdefault(DOMAIN, {})
    if (banks := domain.get(BANKS)) is not None:
        return banks
    banks = domain[BANKS] = Banks(TransactionStore(hass.config.path(FILENAME)))

    async def on_stop(_: Event) -> None:
        banks.unsub_stop = None
        await _async_close(hass, banks)

    banks.unsub_stop = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, on_stop)
    await banks.db.async_open()
    return banks


@callback
def async_rebuild_household(hass: HomeAssistant) -> None:
    """A bank entry came or went: rebuild the household and re-sort every entry."""
    coordinators = sorted(
        hass.data[DOMAIN][BANKS].coordinators.values(),
        key=lambda c: (c.config_entry.created_at, c.config_entry.entry_id),
    )
    hass.data[DOMAIN][HOUSEHOLD] = build(c.member for c in coordinators)
    for coordinator in coordinators:
        coordinator.rederive()


async def async_release(hass: HomeAssistant, entry_id: str | None) -> None:
    """An entry is done with the database; the last one closes it."""
    if (banks := hass.data.get(DOMAIN, {}).get(BANKS)) is None:
        return
    if banks.coordinators.pop(entry_id or "", None) is not None:
        if banks.host is not None and (gone := banks.host.config_entry.entry_id) == entry_id:
            banks.host = None
            async_handover(hass, gone)
        async_rebuild_household(hass)
    if not banks.coordinators:
        if banks.unsub_stop is not None:
            banks.unsub_stop()
        await _async_close(hass, banks)


async def _async_close(hass: HomeAssistant, banks: Banks) -> None:
    if hass.data.get(DOMAIN, {}).get(BANKS) is banks:
        hass.data[DOMAIN].pop(BANKS)
        await banks.db.async_close()


async def async_forget_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """A bank entry was removed: delete its transactions, except those of accounts
    another bank entry also links, and let the next entry host the household."""
    others = {
        account_key(a)
        for other in hass.config_entries.async_entries(DOMAIN)
        if other.entry_id != entry.entry_id and other.data.get(CONF_KIND) == KIND_BANK
        for a in other.data.get(CONF_ACCOUNTS) or []
    }
    banks = await async_banks(hass)
    try:
        await banks.db.async_forget(
            {account_key(a) for a in entry.data.get(CONF_ACCOUNTS) or []} - others
        )
    finally:
        await async_release(hass, None)
    async_handover(hass, entry.entry_id, removed=True)


def host_entry_id(hass: HomeAssistant, exclude: str | None = None) -> str | None:
    """The oldest enabled bank entry: the one that hosts the household."""
    entries = [
        e
        for e in hass.config_entries.async_entries(DOMAIN)
        if e.data.get(CONF_KIND) == KIND_BANK and e.disabled_by is None and e.entry_id != exclude
    ]
    oldest = min(entries, key=lambda e: (e.created_at, e.entry_id), default=None)
    return oldest.entry_id if oldest else None


@callback
def async_handover(hass: HomeAssistant, gone: str, *, removed: bool = False) -> None:
    """The host unloaded: when another entry hosts now (this one was disabled or
    removed), it reloads to take the household on."""
    banks: Banks | None = hass.data.get(DOMAIN, {}).get(BANKS)
    new = host_entry_id(hass, exclude=gone if removed else None)
    if banks is None or banks.host is not None or new in (None, gone):
        return
    if (entry := hass.config_entries.async_get_entry(new)) and entry.state is ConfigEntryState.LOADED:
        hass.config_entries.async_schedule_reload(new)


@callback
def async_household_changed(hass: HomeAssistant) -> None:
    banks: Banks | None = hass.data.get(DOMAIN, {}).get(BANKS)
    if banks is not None and banks.host is not None and banks.host.data is not None:
        banks.host.async_recompute()


@dataclass(slots=True)
class HouseholdData:
    today: date
    period: payday.Period
    incomes: list[income.Income]
    main: income.Income | None
    fixed_costs: list[fixed_costs.FixedCost]
    pairs: list[tuple[str, Classified]]  # (account key, classified), every entry, once
    bounds: list[tuple[date, date]]  # household periods, oldest first; the last ends today


class HouseholdCoordinator(DataUpdateCoordinator[HouseholdData]):
    """Derives the household from every loaded bank entry."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, banks: Banks) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} household", update_interval=None
        )
        self._banks = banks

    async def _async_update_data(self) -> HouseholdData:
        return self._compute()

    @callback
    def async_recompute(self) -> None:
        self.async_set_updated_data(self._compute())

    @property
    def _host(self) -> BankCoordinator:
        return self._banks.coordinators[self.config_entry.entry_id]

    def _members(self) -> list[BankCoordinator]:
        """Loaded entries with data, oldest first."""
        return sorted(
            (c for c in self._banks.coordinators.values() if c.view is not None),
            key=lambda c: (c.config_entry.created_at, c.config_entry.entry_id),
        )

    def _compute(self) -> HouseholdData:
        today = dt_util.now().date()
        host = self._host
        options = self.config_entry.options
        members = self._members()

        pairs: dict[str, tuple[str, Classified]] = {}
        incomes: list[income.Income] = []
        for member in members:
            view = member.view
            assert view is not None
            for account, item in view.pairs:
                pairs.setdefault(item.key, (account, item))
            received = [item.tx for _, item in view.pairs if item.kind in INCOME_KINDS]
            for rule in member.income_rules:
                if (found := income.expected(rule, received, today, member.is_holiday)) is not None:
                    incomes.append(found)

        main = income.main_earner(incomes, options.get(OPT_MAIN_EARNER))
        period = income.household_period(today, main, host.payday_rule.day)
        if period.from_salary and main is not None:
            bounds = payday.period_bounds(list(main.starts), today, BANK_MAX_PERIODS)
        else:
            bounds = payday.day_number_bounds(today, host.payday_rule.day, BANK_MAX_PERIODS)

        debits = self._debits(pairs.values())
        try:
            edits = fixed_costs.parse_edits(options.get(OPT_FIXED_COSTS, ""))
        except fixed_costs.EditsError as err:
            _LOGGER.warning("Fixed-cost edits ignored: %s", err)
            edits = fixed_costs.Edits()
        costs = fixed_costs.apply(fixed_costs.detect(debits, today), edits, debits)
        return HouseholdData(
            today=today,
            period=period,
            incomes=incomes,
            main=main,
            fixed_costs=costs,
            pairs=list(pairs.values()),
            bounds=bounds,
        )

    def _debits(self, pairs: Iterable[tuple[str, Classified]]) -> list[fixed_costs.Debit]:
        home = household(self.hass)
        out = []
        for account, item in pairs:
            if item.kind != "spend":
                continue
            known = home.account(account)
            name = merchants.clean_name(item.tx["shop"])
            out.append(
                fixed_costs.Debit(
                    key=item.key,
                    day=date.fromisoformat(item.tx["d"]),
                    amount=-item.tx["a"],
                    name=name,
                    group=item.tx.get("iban") or name.lower(),
                    owner=known.person if known else None,
                )
            )
        return out
