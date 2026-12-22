"""The household's numbers, worked out from every bank entry; never reads a bank.

Incomes, the pay period, fixed costs, savings, the day budget, money health and
spending per category, whenever a bank entry updates or the household's settings
change. Each day's budget is kept in the database for last week's view; a day of
this week or last week that wasn't kept is rebuilt from the transactions up to it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from ..const import BANK_MAX_PERIODS, DOMAIN
from ..finance import classify, day_budget, fixed_costs, health, income, merchants, payday, savings
from ..finance.classify import Classified
from ..finance.fixed_costs import Due
from ..finance.household import Household
from ..finance.kinds import DEFAULT_CURRENCY, INCOME_KINDS, SPEND_KINDS, money
from ..finance.payday import Period
from ..finance.rules import matches_any
from .config import HouseholdConfig
from .data import FinanceData, account_names

if TYPE_CHECKING:
    from ..bank.coordinator import BankCoordinator

_LOGGER = logging.getLogger(__name__)

type HouseholdConfigEntry = ConfigEntry[HouseholdCoordinator]


@dataclass(slots=True)
class HouseholdData:
    today: date
    period: Period
    incomes: list[income.Income]
    main: income.Income | None
    fixed_costs: list[fixed_costs.FixedCost]
    fixed_due: list[Due]  # this period's fixed-cost list
    due_months: dict[str, str]  # fixed-cost payment key → month it was for
    pairs: list[tuple[str, Classified]]  # (account key, classified), every bank, once
    bounds: list[tuple[date, date]]  # household periods, oldest first; the last ends today
    balances: dict[str, float]  # per account
    currency: str
    flows: list[savings.Flow]  # into savings (+) and out (−)
    savings: dict[str, Any]
    plan: day_budget.Plan
    spent: dict[date, float]  # variable spending per day
    day_budget: dict[str, Any]  # day_budget.view for today
    health: dict[str, Any]
    categories: dict[str, dict[str, Any]] = field(default_factory=dict)  # this period, per category

    def day_budget_on(self, day: date) -> dict[str, Any]:
        return {**day_budget.view(self.plan, day, self.spent), "currency": self.currency}


@dataclass(slots=True)
class _Derived:
    period: Period
    incomes: list[income.Income]
    main: income.Income | None
    costs: list[fixed_costs.FixedCost]
    dues: list[Due]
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
    config_entry: HouseholdConfigEntry

    def __init__(self, hass: HomeAssistant, entry: HouseholdConfigEntry, data: FinanceData) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} household", update_interval=None)
        self._finance = data
        self._history: dict[date, float] = {}  # the day budget as it was
        self._rebuilt: dict[date, float] = {}  # days without one kept, worked out afterwards
        self._rebuilt_for: tuple[Any, ...] = ()

    @property
    def config(self) -> HouseholdConfig:
        return self._finance.config or HouseholdConfig()

    @property
    def home(self) -> Household:
        return self._finance.home

    async def _async_setup(self) -> None:
        stored = await self._finance.db.async_budgets()
        self._history = {date.fromisoformat(day): budget for day, budget in stored.items()}

    async def _async_update_data(self) -> HouseholdData:
        return self._compute()

    @callback
    def async_recompute(self) -> None:
        if self.data is not None:
            self.async_set_updated_data(self._compute())

    @callback
    def _remember(self, day: date, budget: float | None) -> None:
        """Keep today's budget, for the days to come to look back on."""
        if budget is None or self._history.get(day) == budget:
            return
        self._history[day] = budget
        self.config_entry.async_create_background_task(
            self.hass, self._finance.db.async_set_budget(day.isoformat(), budget), f"{DOMAIN} day budget history"
        )

    def _members(self) -> list[BankCoordinator]:
        """Bank entries with data, oldest first."""
        return sorted(
            (c for c in self._finance.banks.values() if c.view is not None),
            key=lambda c: (c.config_entry.created_at, c.config_entry.entry_id),
        )

    def _is_holiday(self, day: date) -> bool:
        return self._finance.holiday(day) is not None

    def _fallback_payday(self, members: list[BankCoordinator]) -> int:
        """The payday's day number while no salary is known: the main earner's bank's."""
        chosen = next((m for m in members if m.person == self.config.main_earner), None)
        return (chosen or members[0]).payday_day() if members else payday.DEFAULT_RULE.day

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
            fixed_due=d.dues,
            due_months=d.due_months,
            pairs=d.pairs,
            bounds=d.bounds,
            balances=d.balances,
            currency=d.currency,
            flows=d.flows,
            savings=d.saved,
            plan=plan,
            spent=d.spent,
            day_budget=today_view,
            health=self._health(plan, today_view, d),
            categories=self._categories(d, today),
        )

    def _share_period(self, period: Period) -> None:
        """Every bank's period-based numbers follow the household's period."""
        if self._finance.period == period:
            return
        self._finance.period = period
        for bank in self._finance.banks.values():
            self.hass.loop.call_soon(bank.rederive)

    def _rebuild(self, today: date, now: _Derived) -> dict[date, float]:
        """This week's and last week's days without a kept budget, as they ended."""
        key = (today, len(now.pairs), len(now.flows), money(sum(now.balances.values())))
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
        config = self.config
        members = self._members()
        last = today.isoformat() if as_of else "9999"

        pairs: dict[str, tuple[str, Classified]] = {}
        incomes: list[income.Income] = []
        balances: dict[str, float] = {}
        currency = DEFAULT_CURRENCY
        for member in members:
            view = member.view
            if view is None:
                continue
            for account, item in view.pairs:
                if item.tx["d"] <= last:
                    pairs.setdefault(item.key, (account, item))
            for account, (amount, unit) in member.data.balances.items():
                later = sum(tx["a"] for tx in member.stored(account).values() if tx["d"] > last)
                balances.setdefault(account, money(amount - later))
                currency = unit
            received = [item.tx for _, item in view.pairs if item.kind in INCOME_KINDS and item.tx["d"] <= last]
            for rule in member.income_rules:
                if (found := income.expected(rule, received, today, self._is_holiday)) is not None:
                    incomes.append(found)

        home = self._finance.home
        amounts = {
            home.owner(account): bank.income_amount
            for account in home.accounts
            if (bank := self._finance.banks.get(account.entry_id)) is not None
        }
        incomes += income.detect_allowances(
            self._unmatched_income(pairs.values()), today, self._is_holiday, amounts
        )
        main = income.main_earner(incomes, config.main_earner)
        fallback = self._fallback_payday(members)
        period = income.household_period(today, main, fallback)
        if period.from_salary and main is not None:
            bounds = payday.period_bounds(list(main.starts), today, BANK_MAX_PERIODS)
        else:
            bounds = payday.day_number_bounds(today, fallback, BANK_MAX_PERIODS)

        debits = self._debits(pairs.values())
        costs = fixed_costs.apply(fixed_costs.detect(debits, today), config.fixed_edits, debits)
        dues = fixed_costs.schedule(costs, debits, period.start, period.last_day(today), today)
        flows = [f for f in self._flows(members, pairs.values()) if f[0].isoformat() <= last]
        pay_rule = main.payday if main else payday.PaydayRule(day=fallback)
        saved = self._savings(flows, balances, period, main, pay_rule, today)
        fixed_keys = {key for cost in costs for key in cost.keys}
        spent: dict[date, float] = {}
        for _, item in pairs.values():
            if item.kind in SPEND_KINDS and item.key not in fixed_keys:
                day = date.fromisoformat(item.tx["d"])
                spent[day] = spent.get(day, 0.0) - item.tx["a"]
        plan = self._plan(today, period, pay_rule, incomes, costs, dues, balances, saved, spent)
        return _Derived(
            period=period,
            incomes=incomes,
            main=main,
            costs=costs,
            dues=dues,
            due_months=fixed_costs.due_months(costs, debits),
            pairs=list(pairs.values()),
            bounds=bounds,
            balances=balances,
            currency=currency,
            flows=flows,
            saved=saved,
            spent=spent,
            plan=plan,
        )

    def _categories(self, d: _Derived, today: date) -> dict[str, dict[str, Any]]:
        names = account_names(self.hass)
        return classify.category_totals(
            [item for _, item in d.pairs],
            self._finance_categories(),
            d.period.start,
            d.period.last_day(today) + timedelta(days=1),
            accounts={item.key: names.account(account) for account, item in d.pairs},
        )

    def _finance_categories(self) -> list[str]:
        return self.config.rules.keys

    def _health(self, plan: day_budget.Plan, view: dict[str, Any], d: _Derived) -> dict[str, Any]:
        today = plan.inputs.today
        tomorrow = today + timedelta(days=1)
        last_week = view["last_week"]
        return health.evaluate(
            health.Inputs(
                last_week_left=last_week["left"],
                last_week_budget=last_week["budget"],
                last_week_days_over=last_week["days_over"],
                last_week_days_compared=last_week["days_compared"],
                today_left=view["today"]["left"],
                per_day=plan.budget(tomorrow) or 0.0,
                until=plan.segment(tomorrow).end,
                goal=d.saved["goal"],
                shortfall=d.saved["shortfall"],
                needed_per_payday=d.saved["needed_per_payday"],
                next_payday=max(d.period.next_payday, tomorrow),
                fixed_open=fixed_costs.summary(d.dues)["to_keep"],
                fixed_open_count=sum(1 for due in d.dues if due.unpaid),
                fixed_short=day_budget.shortfall(plan.inputs),
                withdrawn=-sum(a for day, a in d.flows if a < 0 and day >= d.period.start),
                late=[health.Late(i.person, (today - i.next_date).days) for i in d.incomes if i.late],
            )
        )

    def _plan(
        self,
        today: date,
        period: Period,
        rule: payday.PaydayRule,
        incomes: list[income.Income],
        costs: list[fixed_costs.FixedCost],
        dues: list[Due],
        balances: dict[str, float],
        saved: dict[str, Any],
        spent: dict[date, float],
    ) -> day_budget.Plan:
        home = self._finance.home
        end = period.last_day(today)
        after_end = payday.next_payday_after(end + timedelta(days=1), rule, self._is_holiday)
        per_period = sum(i.amount or 0.0 for i in incomes)
        next_period = day_budget.NextPeriod(
            end + timedelta(days=1),
            after_end - timedelta(days=1),
            income=per_period,
            bills=fixed_costs.per_month(costs),
            to_savings=saved["needed_per_payday"] or 0.0,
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
            tight_below=self.config.tight_threshold,
            holiday=self._finance.holiday,
            income_known=any(i.starts for i in incomes),
        )
        return day_budget.plan(inputs, self._history)

    def _flows(self, members: list[BankCoordinator], pairs: Iterable[tuple[str, Classified]]) -> list[savings.Flow]:
        """The linked savings accounts' transactions, and transfers to unlinked ones."""
        home = self._finance.home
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
        period: Period,
        main: income.Income | None,
        rule: payday.PaydayRule,
        today: date,
    ) -> dict[str, Any]:
        linked = [balances[k] for k in self._finance.home.keys("savings") if k in balances]
        now = savings.balance(sum(linked) if linked else None, flows, self.config.anchor)
        goal = self.config.goal(today)
        paydays = self._paydays(period, goal, rule)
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

    def _paydays(self, period: Period, goal: savings.Goal | None, rule: payday.PaydayRule) -> list[date]:
        """The household's paydays from the next one up to and including the goal date."""
        if goal is None:
            return []
        return payday.paydays_through(period.next_payday, goal.day, rule, self._is_holiday)

    def budget(self, goal_amount: float | None, goal_date: date | None, per_day: list[float]) -> dict[str, Any]:
        """The period and the savings goal, also for another amount or date, with
        where spending `per_day` from today ends on the goal date."""
        data = self.data
        today, period = data.today, data.period
        goal = self.config.goal(today, goal_amount, goal_date)
        result: dict[str, Any] = {"period": period.view(today), "goal": None, "what_if": []}
        balance = data.savings["balance"]
        if goal is None or balance is None:
            return result
        rule = data.main.payday if data.main else payday.PaydayRule(day=self._fallback_payday(self._members()))
        paydays = self._paydays(period, goal, rule)
        pace = savings.pace(goal, balance, data.flows, paydays, period.start, today)
        pace.pop("needed_this_period")
        # Nothing more spent from today: the savings, what the current accounts
        # hold, each payday's income, less the fixed costs due until then.
        per_payday = sum(i.amount or 0.0 for i in data.incomes)
        due = sum(c.amount * len(c.due(today, goal.day, today)) for c in data.fixed_costs)
        base = balance + data.plan.inputs.available + per_payday * len(paydays) - due
        days_left = (goal.day - today).days
        result["goal"] = {"balance": balance, **pace, "days_left": days_left, "base_at_goal": money(base)}
        result["what_if"] = savings.what_if(base, goal.amount, days_left, per_day)
        return result

    def spending(self) -> list[tuple[date, float, str]]:
        """(day, amount, name) of every spending transaction, for `bank_savings`."""
        return [
            (date.fromisoformat(item.tx["d"]), -item.tx["a"], merchants.clean_name(item.tx["shop"]))
            for _, item in (self.data.pairs if self.data else [])
            if item.kind == "spend"
        ]

    def _unmatched_income(self, pairs: Iterable[tuple[str, Classified]]) -> list[tuple[str, dict[str, Any]]]:
        """(owner, transaction) of money into a current account that no income rule
        claims: where unconfigured allowances are found."""
        home = self._finance.home
        keywords = list(home.income_keywords)
        out = []
        for account, item in pairs:
            known = home.account(account)
            if item.tx["a"] <= 0 or known is None or known.role not in ("person", "joint"):
                continue
            if keywords and matches_any(item.tx, keywords):
                continue
            out.append((home.owner(known), item.tx))
        return out

    def _debits(self, pairs: Iterable[tuple[str, Classified]]) -> list[fixed_costs.Debit]:
        home = self._finance.home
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


def holiday_names(country: str, year: int, language: str | None) -> Callable[[date], str | None]:
    """A public holiday's name around `year` in `language` when the calendar has
    it, else its own; reads the calendar from disk, so run it in the executor."""
    import holidays  # noqa: PLC0415

    years = range(year - 2, year + 13)
    try:
        calendar = holidays.country_holidays(country, years=years, expand=False)
    except NotImplementedError:
        _LOGGER.warning("No public holidays known for %s; only weekends move a payday", country)
        return lambda _: None
    short = (language or "").split("-")[0].lower()
    wanted = next((s for s in calendar.supported_languages if s.split("_")[0].lower() == short), None)
    if wanted and wanted != calendar.default_language:
        calendar = holidays.country_holidays(country, years=years, expand=False, language=wanted)
    return calendar.get
