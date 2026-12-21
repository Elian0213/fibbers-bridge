"""What the bank entries share: the database, the household and its coordinator.

`Banks` holds the transaction database (open while a bank entry is loaded) and
the loaded entries. The household is rebuilt whenever an entry comes or goes.

The oldest enabled bank entry hosts the household. Its `HouseholdCoordinator`
works out incomes, fixed costs, the household's pay period, savings and the day
budget whenever a bank entry updates, from what the entries hold; it never reads
a bank. Each day's budget is kept in the database, for last week's view; a day
of this week or last week that wasn't kept is rebuilt from the transactions up
to that day. When the host goes, the next entry takes over.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from ..const import (
    BANK_MAX_PERIODS,
    CONF_ACCOUNTS,
    CONF_KIND,
    DEFAULT_JOINT_NAME,
    DEFAULT_SAVINGS_NAME,
    DEFAULT_TIGHT_THRESHOLD,
    DOMAIN,
    KIND_BANK,
    OPT_FIXED_COSTS,
    OPT_GOAL_AMOUNT,
    OPT_GOAL_DATE,
    OPT_JOINT_NAME,
    OPT_MAIN_EARNER,
    OPT_SAVINGS_ANCHOR_AMOUNT,
    OPT_SAVINGS_ANCHOR_DATE,
    OPT_SAVINGS_NAME,
    OPT_TIGHT_THRESHOLD,
)
from .coordinator import (
    HOUSEHOLD,
    HOUSEHOLD_PERIOD,
    OVERRIDES,
    BankCoordinator,
    household,
    period_view,
)
from .logic import day_budget, fixed_costs, health, income, merchants, payday, savings
from .logic.classify import Classified, matches_any
from .logic.fixed_costs import Due
from .logic.household import account_key, build
from .settings import LANGUAGE, async_load_settings, settings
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
    unsub_settings: CALLBACK_TYPE | None = None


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
    store = await async_load_settings(hass)
    banks.unsub_settings = store.async_listen(lambda changed: _settings_changed(hass, changed))
    await banks.db.async_open()
    domain[OVERRIDES] = await banks.db.async_overrides()
    return banks


@callback
def _settings_changed(hass: HomeAssistant, changed: set[str]) -> None:
    """The household's settings changed: re-sort every entry. An entry whose
    category sensors no longer match the categories reloads to add or drop them."""
    if (banks := hass.data.get(DOMAIN, {}).get(BANKS)) is None:
        return
    categories = settings(hass).categories
    stale = [
        c
        for c in banks.coordinators.values()
        if c.sensor_categories != categories or LANGUAGE in changed  # holiday names load at setup
    ]
    for coordinator in stale:
        hass.config_entries.async_schedule_reload(coordinator.config_entry.entry_id)
    if len(stale) < len(banks.coordinators):
        async_rebuild_household(hass)


@callback
def async_rebuild_household(hass: HomeAssistant) -> None:
    """A bank entry came or went: rebuild the household and re-sort every entry."""
    coordinators = sorted(
        hass.data[DOMAIN][BANKS].coordinators.values(),
        key=lambda c: (c.config_entry.created_at, c.config_entry.entry_id),
    )
    host = coordinators[0].config_entry.options if coordinators else {}
    hass.data[DOMAIN][HOUSEHOLD] = build(
        (c.member for c in coordinators),
        str(host.get(OPT_JOINT_NAME) or DEFAULT_JOINT_NAME),
        str(host.get(OPT_SAVINGS_NAME) or DEFAULT_SAVINGS_NAME),
        settings(hass).own_ibans(),
    )
    for coordinator in coordinators:
        coordinator.rederive()


async def async_release(hass: HomeAssistant, entry_id: str | None) -> None:
    """An entry is done with the database; the last one closes it."""
    if (banks := hass.data.get(DOMAIN, {}).get(BANKS)) is None:
        return
    if banks.coordinators.pop(entry_id or "", None) is not None:
        if banks.host is not None and (gone := banks.host.config_entry.entry_id) == entry_id:
            banks.host = None
            hass.data[DOMAIN].pop(HOUSEHOLD_PERIOD, None)
            async_handover(hass, gone)
        async_rebuild_household(hass)
    if not banks.coordinators:
        if banks.unsub_stop is not None:
            banks.unsub_stop()
        await _async_close(hass, banks)


async def _async_close(hass: HomeAssistant, banks: Banks) -> None:
    if hass.data.get(DOMAIN, {}).get(BANKS) is banks:
        hass.data[DOMAIN].pop(BANKS)
        if banks.unsub_settings is not None:
            banks.unsub_settings()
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
    balances: dict[str, float]  # per account
    currency: str
    flows: list[savings.Flow]  # into savings (+) and out (−)
    savings: dict[str, Any]  # balance, pace, last withdrawal and months
    plan: day_budget.Plan
    spent: dict[date, float]  # variable spending per day
    day_budget: dict[str, Any]  # day_budget.view for today
    health: dict[str, Any]  # verdict, signals, advice
    fixed_due: list[Due] = field(default_factory=list)  # this period's fixed-cost list
    due_months: dict[str, str] = field(default_factory=dict)  # fixed-cost payment key → month it was for

    def day_budget_on(self, day: date) -> dict[str, Any]:
        return {**day_budget.view(self.plan, day, self.spent), "currency": self.currency}


@dataclass(slots=True)
class _Derived:
    period: payday.Period
    incomes: list[income.Income]
    main: income.Income | None
    costs: list[fixed_costs.FixedCost]
    dues: list[fixed_costs.Due]
    due_months: dict[str, str]
    pairs: list[tuple[str, Classified]]
    bounds: list[tuple[date, date]]
    balances: dict[str, float]
    currency: str
    flows: list[savings.Flow]
    saved: dict[str, Any]
    spent: dict[date, float]
    plan: day_budget.Plan


class HouseholdCoordinator(DataUpdateCoordinator[HouseholdData]):
    """Derives the household from every loaded bank entry."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, banks: Banks) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} household", update_interval=None
        )
        self._banks = banks
        self._history: dict[date, float] = {}  # the day budget as it was
        self._rebuilt: dict[date, float] = {}  # days without one kept, worked out afterwards
        self._rebuilt_for: tuple[Any, ...] = ()

    async def _async_setup(self) -> None:
        stored = await self._banks.db.async_budgets()
        self._history = {date.fromisoformat(day): budget for day, budget in stored.items()}

    async def _async_update_data(self) -> HouseholdData:
        return self._compute()

    @callback
    def async_recompute(self) -> None:
        self.async_set_updated_data(self._compute())

    @callback
    def _remember(self, day: date, budget: float | None) -> None:
        """Keep today's budget, for the days to come to look back on."""
        if budget is None or self._history.get(day) == budget:
            return
        self._history[day] = budget
        self.config_entry.async_create_background_task(
            self.hass,
            self._banks.db.async_set_budget(day.isoformat(), budget),
            f"{DOMAIN} day budget history",
        )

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
        d = self._derive(today)
        self._share_period(d.period)
        self._remember(today, d.plan.budget(today))
        plan = day_budget.plan(d.plan.inputs, self._history, self._rebuild(today, d))
        today_view = day_budget.view(plan, today, d.spent)
        return HouseholdData(
            today=today,
            period=d.period,
            incomes=d.incomes,
            main=d.main,
            fixed_costs=d.costs,
            pairs=d.pairs,
            bounds=d.bounds,
            balances=d.balances,
            currency=d.currency,
            flows=d.flows,
            savings=d.saved,
            plan=plan,
            spent=d.spent,
            day_budget=today_view,
            health=self._health(plan, today_view, d.period, d.incomes, d.dues, d.saved, d.flows),
            fixed_due=d.dues,
            due_months=d.due_months,
        )

    def _share_period(self, period: payday.Period) -> None:
        """Every entry's period-based numbers follow the household's period."""
        store = self.hass.data[DOMAIN]
        if store.get(HOUSEHOLD_PERIOD) == period:
            return
        store[HOUSEHOLD_PERIOD] = period
        for member in self._banks.coordinators.values():
            self.hass.loop.call_soon(member.rederive)

    def _rebuild(self, today: date, now: _Derived) -> dict[date, float]:
        """This week's and last week's days without a kept budget, as they ended."""
        key = (today, len(now.pairs), len(now.flows), round(sum(now.balances.values()), 2))
        if key != self._rebuilt_for:
            self._rebuilt, self._rebuilt_for = {}, key
        first = min((item.tx["d"] for _, item in now.pairs), default=None)
        monday = today - timedelta(days=today.weekday() + day_budget.WEEK)
        for n in range((today - monday).days):
            day = monday + timedelta(days=n)
            if day in self._history or day in self._rebuilt or first is None or day.isoformat() < first:
                continue
            if (budget := self._derive(day, as_of=True).plan.budget(day)) is not None:
                self._rebuilt[day] = budget
        return self._rebuilt

    def _derive(self, today: date, *, as_of: bool = False) -> _Derived:
        """Everything the household's sensors show; with `as_of`, as it stood at
        the end of `today` (a past day): later transactions left out and the
        balances rolled back to then."""
        host = self._host
        options = self.config_entry.options
        members = self._members()
        last = today.isoformat() if as_of else "9999"

        pairs: dict[str, tuple[str, Classified]] = {}
        incomes: list[income.Income] = []
        balances: dict[str, float] = {}
        currency = "EUR"
        for member in members:
            view, data = member.view, member.data
            assert view is not None
            for account, item in view.pairs:
                if item.tx["d"] <= last:
                    pairs.setdefault(item.key, (account, item))
            for account, (amount, unit) in data.balances.items():
                later = sum(tx["a"] for tx in member.stored(account).values() if tx["d"] > last)
                balances.setdefault(account, round(amount - later, 2))
                currency = unit
            received = [
                item.tx for _, item in view.pairs if item.kind in INCOME_KINDS and item.tx["d"] <= last
            ]
            for rule in member.income_rules:
                if (found := income.expected(rule, received, today, member.is_holiday)) is not None:
                    incomes.append(found)

        incomes += income.detect_allowances(self._unmatched_income(pairs.values()), today, host.is_holiday)
        main = income.main_earner(incomes, options.get(OPT_MAIN_EARNER))
        period = income.household_period(today, main, host.fallback_payday())
        if period.from_salary and main is not None:
            bounds = payday.period_bounds(list(main.starts), today, BANK_MAX_PERIODS)
        else:
            bounds = payday.day_number_bounds(today, host.fallback_payday(), BANK_MAX_PERIODS)

        debits = self._debits(pairs.values())
        try:
            edits = fixed_costs.parse_edits(options.get(OPT_FIXED_COSTS, ""))
        except fixed_costs.EditsError as err:
            if not as_of:
                _LOGGER.warning("Fixed-cost edits ignored: %s", err)
            edits = fixed_costs.Edits()
        costs = fixed_costs.apply(fixed_costs.detect(debits, today), edits, debits)
        period_end = max(period.next_payday, today + timedelta(days=1)) - timedelta(days=1)
        dues = fixed_costs.schedule(costs, debits, period.start, period_end, today)
        flows = [f for f in self._flows(members, pairs.values()) if f[0].isoformat() <= last]
        saved = self._savings(flows, balances, period, main, today)
        fixed_keys = {key for cost in costs for key in cost.keys}
        spent: dict[date, float] = {}
        for _, item in pairs.values():
            if item.kind in ("spend", "refund") and item.key not in fixed_keys:
                day = date.fromisoformat(item.tx["d"])
                spent[day] = spent.get(day, 0.0) - item.tx["a"]
        plan = self._plan(today, period, main, incomes, costs, dues, balances, saved, spent)
        return _Derived(
            period, incomes, main, costs, dues, fixed_costs.due_months(costs, debits), list(pairs.values()), bounds, balances, currency, flows, saved,
            spent, plan,
        )

    def _health(
        self,
        plan: day_budget.Plan,
        view: dict[str, Any],
        period: payday.Period,
        incomes: list[income.Income],
        dues: list[fixed_costs.Due],
        saved: dict[str, Any],
        flows: list[savings.Flow],
    ) -> dict[str, Any]:
        today = plan.inputs.today
        tomorrow = today + timedelta(days=1)
        unpaid = [d for d in dues if d.unpaid]
        return health.evaluate(
            health.Inputs(
                last_week_spent=view["last_week"]["spent"],
                last_week_budget=view["last_week"]["budget"],
                last_week_days_over=view["last_week"]["days_over"],
                last_week_spent_budgeted=view["last_week"]["spent_budgeted"],
                today_left=view["today"]["left"],
                per_day=plan.budget(tomorrow) or 0.0,
                until=plan.segment(tomorrow).end,
                goal=saved["goal"],
                shortfall=saved["shortfall"],
                needed_per_payday=saved["needed_per_payday"],
                next_payday=max(period.next_payday, tomorrow),
                fixed_open=fixed_costs.summary(dues)["to_keep"],
                fixed_open_count=len(unpaid),
                current=plan.inputs.available - plan.inputs.spent_today,
                withdrawn=-sum(a for d, a in flows if a < 0 and d >= period.start),
                late=[
                    health.Late(i.person, (today - i.next_date).days) for i in incomes if i.late
                ],
            )
        )

    def _plan(
        self,
        today: date,
        period: payday.Period,
        main: income.Income | None,
        incomes: list[income.Income],
        costs: list[fixed_costs.FixedCost],
        dues: list[fixed_costs.Due],
        balances: dict[str, float],
        saved: dict[str, Any],
        spent: dict[date, float],
    ) -> day_budget.Plan:
        host = self._host
        home = household(self.hass)
        # A late salary still ends the period: tomorrow, at the earliest.
        end = max(period.next_payday, today + timedelta(days=1)) - timedelta(days=1)
        rule = main.payday if main else payday.PaydayRule(day=host.fallback_payday())
        after_end = payday.next_payday_after(end + timedelta(days=1), rule, host.is_holiday)
        per_period = sum(i.amount or 0.0 for i in incomes)
        next_period = day_budget.NextPeriod(
            end + timedelta(days=1),
            after_end - timedelta(days=1),
            per_period - fixed_costs.per_month(costs) - (saved["needed_per_payday"] or 0.0),
        )
        current = sum(balances[k] for k in home.keys("person", "joint") if k in balances)
        expected = [
            day_budget.Expected(income.arrives(i, today), i.person, i.amount)
            for i in income.upcoming(incomes, today, next_period.end)
            if i.amount
        ]
        inputs = day_budget.Inputs(
            today=today,
            available=current + spent.get(today, 0.0),
            spent_today=spent.get(today, 0.0),
            period_start=period.start,
            period_end=end,
            incomes=tuple(expected),
            fixed_costs=tuple(costs),
            dues=tuple(dues),
            savings_needed=saved["needed_this_period"] or 0.0,
            next_period=next_period,
            tight_below=float(
                self.config_entry.options.get(OPT_TIGHT_THRESHOLD, DEFAULT_TIGHT_THRESHOLD)
            ),
            holiday=host.holiday_name,
            income_known=any(i.starts for i in incomes),
        )
        return day_budget.plan(inputs, self._history)

    def _flows(
        self, members: list[BankCoordinator], pairs: Iterable[tuple[str, Classified]]
    ) -> list[savings.Flow]:
        """The linked savings accounts' transactions, and transfers to unlinked ones."""
        home = household(self.hass)
        # An account two entries link is stored once, under the same keys.
        linked = {
            (account, key): tx
            for account in home.keys("savings")
            for member in members
            for key, tx in member.stored(account).items()
        }
        flows = [(date.fromisoformat(tx["d"]), tx["a"]) for tx in linked.values()]
        flows += [
            (date.fromisoformat(item.tx["d"]), -item.tx["a"])
            for _, item in pairs
            if item.kind == "savings" and item.tx.get("iban") not in home.savings_ibans
        ]
        return sorted(flows)

    def _savings(
        self,
        flows: list[savings.Flow],
        balances: dict[str, float],
        period: payday.Period,
        main: income.Income | None,
        today: date,
    ) -> dict[str, Any]:
        options = self.config_entry.options
        linked = [balances[k] for k in household(self.hass).keys("savings") if k in balances]
        anchor = None
        if (day := dt_util.parse_date(str(options.get(OPT_SAVINGS_ANCHOR_DATE) or ""))) is not None:
            anchor = savings.Anchor(float(options.get(OPT_SAVINGS_ANCHOR_AMOUNT) or 0), day)
        now = savings.balance(sum(linked) if linked else None, flows, anchor)
        goal = self._goal(
            float(options.get(OPT_GOAL_AMOUNT) or 0),
            dt_util.parse_date(str(options.get(OPT_GOAL_DATE) or "")),
            today,
        )
        paydays = self._paydays(period, main, goal)
        withdrawn = savings.last_withdrawal(flows)
        person = main.person if main else None
        return {
            "balance": now,
            **savings.pace(goal, now, flows, paydays, period.start, today),
            "last_withdrawal": withdrawn.isoformat() if withdrawn else None,
            "months": savings.months(flows, now or 0.0, today),
            **savings.totals(flows, today),
            "paydays_remaining": [{"date": d.isoformat(), "person": person} for d in paydays],
        }

    @staticmethod
    def _goal(amount: float, when: date | None, today: date) -> savings.Goal | None:
        return savings.Goal(amount, when) if amount > 0 and when is not None and when > today else None

    def _paydays(
        self, period: payday.Period, main: income.Income | None, goal: savings.Goal | None
    ) -> list[date]:
        """The household's paydays from the next one up to and including the goal date."""
        if goal is None:
            return []
        rule = main.payday if main else payday.PaydayRule(day=self._host.fallback_payday())
        return payday.paydays_through(period.next_payday, goal.day, rule, self._host.is_holiday)

    def budget(
        self, goal_amount: float | None, goal_date: date | None, per_day: list[float]
    ) -> dict[str, Any]:
        """The period and the savings goal, also for another amount or date, with
        where spending `per_day` from today ends on the goal date."""
        data = self.data
        today, period = data.today, data.period
        options = self.config_entry.options
        goal = self._goal(
            float(options.get(OPT_GOAL_AMOUNT) or 0) if goal_amount is None else goal_amount,
            goal_date or dt_util.parse_date(str(options.get(OPT_GOAL_DATE) or "")),
            today,
        )
        result: dict[str, Any] = {"period": period_view(period, today), "goal": None, "what_if": []}
        balance = data.savings["balance"]
        if goal is None or balance is None:
            return result
        paydays = self._paydays(period, data.main, goal)
        pace = savings.pace(goal, balance, data.flows, paydays, period.start, today)
        pace.pop("needed_this_period")
        # Nothing more spent from today: the savings, what the current accounts
        # hold, each payday's income, less the fixed costs due until then.
        per_payday = sum(i.amount or 0.0 for i in data.incomes)
        due = sum(c.amount * len(c.due(today, goal.day, today)) for c in data.fixed_costs)
        base = balance + data.plan.inputs.available + per_payday * len(paydays) - due
        days_left = (goal.day - today).days
        result["goal"] = {
            "balance": balance,
            **pace,
            "days_left": days_left,
            "base_at_goal": round(base, 2),
        }
        result["what_if"] = savings.what_if(base, goal.amount, days_left, per_day)
        return result

    def spending(self) -> list[tuple[date, float, str]]:
        """(day, amount, name) of every spending transaction, for `bank_savings`."""
        return [
            (date.fromisoformat(item.tx["d"]), -item.tx["a"], merchants.clean_name(item.tx["shop"]))
            for _, item in (self.data.pairs if self.data else [])
            if item.kind == "spend"
        ]

    def _unmatched_income(
        self, pairs: Iterable[tuple[str, Classified]]
    ) -> list[tuple[str, dict[str, Any]]]:
        """(owner, transaction) of money into a current account that no income rule
        claims: where unconfigured allowances are found."""
        home = household(self.hass)
        keywords = list(home.income_keywords)
        out = []
        for account, item in pairs:
            known = home.account(account)
            if item.tx["a"] <= 0 or known is None or known.role not in ("person", "joint"):
                continue
            if keywords and matches_any(item.tx, keywords):
                continue
            owner = home.joint_name if known.role == "joint" else known.person or known.label
            out.append((owner, item.tx))
        return out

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
