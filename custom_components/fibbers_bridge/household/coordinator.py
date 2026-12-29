"""The household's numbers, worked out from every bank entry; never reads a bank.

Incomes, the pay period, fixed costs, savings, the day budget, money health and
spending per category, whenever a bank entry updates or the household's settings
change. The budget each day starts with is kept in the database for last week's
view; a day that wasn't kept is rebuilt from the transactions up to it. When the
period, an income, an account's role or a fixed cost changes, the budgets kept since
the period started are thrown away: they were worked out from something else.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Callable, Coroutine, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
import hashlib
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from ..const import BANK_MAX_PERIODS, DOMAIN
from ..finance import (
    calculation,
    classify,
    day_budget,
    days,
    fixed_costs,
    health,
    income,
    insights,
    merchants,
    money_flow,
    moves,
    payday,
    periods,
    preview,
    questions,
    savings,
    set_aside,
    table,
    unbooked,
)
from ..finance.classify import Classified
from ..finance.dates import made_day
from ..finance.fixed_costs import Due, FixedCost
from ..finance.household import Household
from ..finance.kinds import DEFAULT_CURRENCY, INCOME_KINDS, SPEND_KINDS, money
from ..finance.payday import Period
from ..finance.questions import Question
from ..finance.rules import matches_any
from ..finance.savings import Choice, Standing
from ..finance.set_aside import Pot
from .config import HouseholdConfig
from .data import FinanceData, account_names, async_rederive, bank_entries, default_savings_name

if TYPE_CHECKING:
    from ..bank.coordinator import BankCoordinator

QUESTION_MONTHS = 3  # how far back a payment or a shop without a category is asked about

_LOGGER = logging.getLogger(__name__)

type HouseholdConfigEntry = ConfigEntry[HouseholdCoordinator]


@dataclass(slots=True)
class HouseholdData:
    """Everything the household's sensors and actions show."""

    today: date
    period: Period
    incomes: list[income.Income]
    main: income.Income | None
    fixed_costs: list[fixed_costs.FixedCost]
    fixed_due: list[Due]  # this period's fixed-cost list
    fixed_paid: dict[str, FixedCost]  # payment key → the cost it paid
    groups: dict[FixedCost, str]  # the fixed costs that belong together: rent, bank_fees
    due_months: dict[str, str]  # fixed-cost payment key → month it was for
    pairs: list[tuple[str, Classified]]  # (account key, classified), every bank, once
    bounds: list[tuple[date, date]]  # the household's periods, oldest first; the last ends today
    since: date | None  # the first payment
    balances: dict[str, float]
    currency: str
    flows: list[savings.Flow]
    savings: dict[str, Any]
    standing: Standing | None  # None without a goal
    choice: Choice | None  # the amount chosen to save this period, if any
    placed: dict[date, date]  # payday → the day its own amount was kept for
    spent: dict[date, float]  # variable spending per day, what isn't booked yet included
    unbooked: unbooked.Spending
    plan: day_budget.Plan
    aside: Pot = field(default_factory=Pot)  # the account set aside for fixed costs
    # Worked out for today only, not for a past day:
    lines: dict[str, calculation.LineId] = field(
        default_factory=dict
    )  # payment key → its line in the calculation
    day_budget: dict[str, Any] = field(default_factory=dict)  # day_budget.view
    health: dict[str, Any] = field(default_factory=dict)
    questions: list[Question] = field(
        default_factory=list
    )  # every open one, the most pressing kind first
    categories: dict[str, dict[str, Any]] = field(default_factory=dict)  # this period, per category

    @property
    def months(self) -> list[table.Column]:
        return table.month_columns(self.today, BANK_MAX_PERIODS)


def _week_before(day: date) -> date:
    """The Monday of the week before `day`'s: how far back the budgets are shown."""
    return day - timedelta(days=day.weekday() + day_budget.WEEK)


@dataclass(slots=True, frozen=True)
class _Payment:
    account: str
    item: Classified
    day: date  # it was made


@dataclass(slots=True, frozen=True)
class _Payments:
    """Every bank's payments with what doesn't depend on the day that is worked out, so
    today and the days before it that are worked out again share it."""

    source: tuple[
        Any, ...
    ]  # the banks' views, the household and its settings: other ones make another
    all: list[_Payment]  # on the current accounts, every bank, once
    received: list[
        tuple[income.IncomeRule, dict[str, dict[str, Any]]]
    ]  # what came in at each rule's bank
    unmatched: list[
        tuple[date, str, str, dict[str, Any]]
    ]  # money in no rule claims: day, owner, key, transaction
    amounts: dict[
        tuple[str, str], list[tuple[date, float]]
    ]  # (bank entry, account) → every payment on it
    debits: list[tuple[date, fixed_costs.Debit]]
    named: fixed_costs.Named
    flows: list[savings.Flow]
    aside: frozenset[str]  # the transfers to and from the account set aside for fixed costs, by key
    aside_flows: list[savings.Flow]  # and what they moved into it

    def until(self, day: date) -> _Payments:
        """What was made up to and including `day`."""
        last = day.isoformat()
        return replace(
            self,
            all=[payment for payment in self.all if payment.day <= day],
            received=[
                (rule, {key: tx for key, tx in came_in.items() if tx["d"] <= last})
                for rule, came_in in self.received
            ],
            unmatched=[one for one in self.unmatched if one[0] <= day],
            debits=[one for one in self.debits if one[0] <= day],
            flows=[flow for flow in self.flows if flow[0] <= day],
        )


class HouseholdCoordinator(DataUpdateCoordinator[HouseholdData]):
    config_entry: HouseholdConfigEntry

    def __init__(self, hass: HomeAssistant, entry: HouseholdConfigEntry, data: FinanceData) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} household", update_interval=None
        )
        self._finance = data
        self._choice: Choice | None = None  # the last amount chosen to save
        self._payday_amounts: dict[date, float] = {}  # chosen for a payday, by its day then
        self._declined: set[str] = set()  # the questions someone answered with no
        self._history: dict[date, float] = {}  # the day budget as it was
        self._rebuilt: dict[date, float] = {}  # days without one kept, worked out afterwards
        self._rebuilt_for: tuple[Any, ...] = ()
        self._plans: dict[
            date, tuple[float, bool]
        ] = {}  # each period's plan per day, and whether it's final
        self._late_plan: tuple[date, date, float] | None = (
            None  # (period start, today, plan) on a payday or after it
        )
        self._basis: str | None = None  # what the kept budgets depend on, see _budget_basis
        self._payments: _Payments | None = None
        self._unbooked = (
            unbooked.Spending()
        )  # as of today, also when a day before is worked out again
        self._rebuilding: asyncio.Task[None] | None = None

    @property
    def config(self) -> HouseholdConfig:
        return self._finance.config or HouseholdConfig()

    @property
    def home(self) -> Household:
        return self._finance.home

    async def _async_setup(self) -> None:
        stored = await self._finance.db.async_budgets()
        self._history = {date.fromisoformat(day): budget for day, budget in stored.items()}
        self._plans = {
            date.fromisoformat(day): plan
            for day, plan in (await self._finance.db.async_plans()).items()
        }
        self._basis = await self._finance.db.async_budget_basis()
        self._declined = await self._finance.db.async_declined()
        if (choice := await self._finance.db.async_savings_choice()) is not None:
            self._choice = Choice(date.fromisoformat(choice[0]), choice[1])
        self._payday_amounts = {
            date.fromisoformat(day): amount
            for day, amount in (await self._finance.db.async_payday_amounts()).items()
        }

    async def _async_update_data(self) -> HouseholdData:
        await self._async_rebuild()
        return self._compute()

    @callback
    def async_recompute(self) -> None:
        if self.data is not None:
            self.async_set_updated_data(self._compute())

    @callback
    def async_banks_changed(self) -> None:
        """Recompute, and when days before today have to be worked out again do those first,
        one at a time: together they'd keep Home Assistant waiting."""
        if self.data is None or self._rebuilding is not None:
            return  # what is running ends with the banks as they are then
        today = dt_util.now().date()
        before = (
            _week_before(today) + timedelta(days=n)
            for n in range((today - _week_before(today)).days)
        )
        if all(
            day in self._history or self.data.since is None or day < self.data.since
            for day in before
        ):
            self.async_recompute()
            return

        async def rebuild() -> None:
            try:
                await self._async_rebuild()
            finally:
                self._rebuilding = None
            self.async_recompute()

        self._rebuilding = self.config_entry.async_create_background_task(
            self.hass, rebuild(), f"{DOMAIN} past day budgets", eager_start=False
        )

    async def async_up_to_date(self) -> None:
        """Wait for the recompute after a bank changed."""
        if self._rebuilding is not None:
            await asyncio.wait([self._rebuilding])

    async def _async_rebuild(self) -> None:
        now = self._derive(dt_util.now().date())
        if self._all_banks():
            self._check_basis(now)
        for _ in self._rebuild_days(now, _week_before(now.today)):
            await asyncio.sleep(0)

    async def async_choose_savings(self, amount: float | None) -> None:
        """Still save `amount` this period instead of what the goal asks; None goes back to that."""
        start = self.data.period.start
        if amount is None:
            self._choice = None
            await self._finance.db.async_set_savings_choice(None)
            await self._async_keep_payday(start, None)  # the one it had as a payday
        else:
            saved = savings.net_between(self.data.flows, start, self.data.today)
            self._choice = Choice(start, money(saved + amount))
            await self._finance.db.async_set_savings_choice(
                (start.isoformat(), self._choice.target)
            )
        self.async_recompute()

    async def async_choose_payday(self, day: date, amount: float | None) -> None:
        """Save `amount` on this payday; None is the calculated amount again."""
        await self._async_keep_payday(day, amount)
        self.async_recompute()

    async def _async_keep_payday(self, day: date, amount: float | None) -> None:
        known = day if day in self._payday_amounts else self.data.placed.get(day)
        if known is None and amount is None:
            return
        if known is not None:
            self._payday_amounts.pop(known, None)
        if amount is not None:
            self._payday_amounts[day] = money(amount)
        await self._finance.db.async_set_payday_amount(
            day.isoformat(),
            None if amount is None else money(amount),
            instead_of=known.isoformat() if known else None,
        )

    async def async_decline(self, question: str) -> None:
        """Someone answered this question with no: don't ask again."""
        self._declined.add(question)
        await self._finance.db.async_decline(question)
        self.async_recompute()

    @callback
    def _remember(self, data: HouseholdData) -> None:
        """Keep the budget today started with, for the days to come to look back on.
        It can still change until every bank is done for today, not after."""
        if not self._all_banks(but_failed=True):
            return
        day, members = data.today, self._members()
        done = all(bank.data.done_on == day for bank in members)
        if self._all_banks():
            self._check_basis(data)
        elif day in self._history or not done:
            return  # what the whole household kept is better
        # Every bank done before the start: then it was fixed before it, too.
        if day in self._history and (
            self._finance.fixed == day or all(bank.done_at_start == day for bank in members)
        ):
            return
        if done:
            self._finance.fixed = day
        budget = day_budget.start_of_day(data.plan.inputs)[0].per_day
        if self._history.get(day) != budget:
            self._history[day] = budget
            self._store_budgets(self._finance.db.async_set_budget(day.isoformat(), budget))

    def _check_basis(self, data: HouseholdData) -> None:
        """Throw away the budgets kept since the period started when they were worked
        out from other settings."""
        basis = self._budget_basis(data)
        if basis == self._basis:
            return
        self._basis = basis
        start = data.period.start
        old = [day for day in self._history if day >= start]
        for day in old:
            del self._history[day]
        self._store_budgets(
            self._finance.db.async_set_budget_basis(basis, start.isoformat() if old else None)
        )
        if old:
            _LOGGER.info(
                "The day budgets since %s are worked out again: they were kept with another "
                "pay period, income, account role or fixed cost",
                start,
            )

    def _budget_basis(self, data: HouseholdData) -> str:
        """A hash of what every budget of the period depends on. The amount to save
        isn't in it: choosing another one doesn't change the days before."""
        edits = self.config.fixed_edits
        basis: tuple[Any, ...] = (
            data.period.start,
            data.period.next_payday,
            [member.income_rules for member in self._members()],
            sorted(
                (account.key, account.role, account.person or "") for account in self.home.accounts
            ),
            sorted(edits.ignore),
            sorted(edits.rename.items()),
            sorted(map(repr, edits.added)),
        )
        # Only when there is one: without it this text is what it was before there could be.
        if (aside := self.config.set_aside) is not None:
            basis = (*basis, repr(aside))
        return hashlib.sha256(repr(basis).encode()).hexdigest()

    def _store_budgets(self, write: Coroutine[Any, Any, None]) -> None:
        self.config_entry.async_create_background_task(
            self.hass, write, f"{DOMAIN} day budget history"
        )

    def _all_banks(self, *, but_failed: bool = False) -> bool:
        """Whether every bank is in: during a start or a reload the household is half of itself.
        With `but_failed` one that can't be set up doesn't count."""
        loaded = {member.config_entry.entry_id for member in self._members()}
        return bool(loaded) and all(
            entry.entry_id in loaded or (but_failed and entry.state is ConfigEntryState.SETUP_ERROR)
            for entry in bank_entries(self.hass)
            if entry.disabled_by is None
        )

    def _reported(self, today: date) -> date:
        """The last day every current account has all payments of: that of the bank furthest behind."""
        done = [day for member in self._members() if (day := member.data.complete_until)]
        return min(done, default=today - timedelta(days=1))

    def _reported_until(self, today: date) -> date | None:
        """`_reported`, or None while a bank isn't in or an account was never read."""
        known = self._all_banks() and all(member.data.complete_until for member in self._members())
        return self._reported(today) if known else None

    @staticmethod
    def _yesterday(data: HouseholdData, reported: date | None) -> dict[str, Any] | None:
        """What yesterday spent, next to its budget; None until every bank reported it."""
        day = data.today - timedelta(days=1)
        if reported is None or reported < day or data.since is None or data.since > day:
            return None
        return {
            "date": day.isoformat(),
            "spent": money(data.spent.get(day, 0.0)),
            "budget": data.plan.budget(day),
        }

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
        data = self._derive(today)
        self._share_period(data.period)
        self._remember(data)
        data.plan = day_budget.plan(
            data.plan.inputs, self._history, self._rebuild(data, _week_before(today))
        )
        data.lines, found = self._calculation(data)
        data.day_budget = {
            **day_budget.view(data.plan, today, data.spent),
            "calculation": found,
            "saving": self._saving(data),
        }
        data.savings["plan"] = self._savings_moves(data)
        data.savings["outlook"] = self._outlook(data)
        data.savings["moves"] = self._moves(data)
        data.health = self._health(data)
        data.categories = self._categories(data)
        data.questions = self._questions(data)
        data.day_budget["income_check"] = next(
            (
                {"question": asked.id, "person": asked.person}
                for asked in data.questions
                if asked.kind == "salary"
            ),
            None,
        )
        data.day_budget["insights"] = self._insights(data)
        reported = self._reported_until(today)
        data.day_budget["reported_until"] = reported.isoformat() if reported else None
        data.day_budget["yesterday"] = self._yesterday(data, reported)
        data.day_budget["unbooked"] = self._not_booked(data)
        self._keep_plan(data, reported)
        return data

    def _keep_plan(self, data: HouseholdData, reported: date | None) -> None:
        """Keep the plan per day of the running period, as `insights` has it. Once a period is over
        and its last day complete, that is its plan for good; it's never worked out afterwards."""
        if reported is None:
            return  # half a household
        changed: dict[date, tuple[float, bool]] = {}
        start, today = data.period.start, data.today
        plan = self._running_plan(data)
        if today >= data.period.next_payday:
            # The salary can still come today, and then the period ended yesterday.
            late, now = self._late_plan, plan
            plan = late[2] if late and late[0] == start and late[1] < today else None
            if now is not None:
                self._late_plan = start, today, now
        if plan is not None:
            changed[start] = plan, False
        for start, end in data.bounds[:-1]:
            if start in self._plans and end <= reported:
                changed[start] = self._plans[start][0], True
        for start, (per_day, settled) in changed.items():
            known = self._plans.get(start)
            if known == (per_day, settled) or (known and known[1]):
                continue
            self._plans[start] = per_day, settled
            self._store_budgets(
                self._finance.db.async_set_plan(start.isoformat(), per_day, settled)
            )

    @staticmethod
    def _running_plan(data: HouseholdData) -> float | None:
        found = data.day_budget["insights"]
        return found["plan"]["per_day"] if found and found["plan"] else None

    def _plan_on(self, day: date) -> float | None:
        """The plan per day of the period `day` was in; None when nobody kept it."""
        if day >= self.data.period.start:
            return self._running_plan(self.data)
        start = next((first for first, last in self.data.bounds if first <= day <= last), None)
        return self._plans[start][0] if start in self._plans else None

    def days(self, start: date, end: date) -> dict[str, Any]:
        """What each day from the first payment on spent and on what, next to the plan of its
        period; of one day also its payments' keys. From what is known, nothing is worked out again."""
        data = self.data
        counted: dict[date, list[Classified]] = {}
        fixed: list[str] = []
        for payment in self._known_payments(self._members()).all:
            if start <= payment.day <= end and payment.item.kind in SPEND_KINDS:
                if payment.item.key in data.fixed_paid:
                    fixed.append(payment.item.key)
                else:
                    counted.setdefault(payment.day, []).append(payment.item)
        found = days.view(
            start if data.since is None else max(start, data.since),
            end if data.since is not None else start - timedelta(days=1),
            reported=self._reported(data.today),
            spent=data.spent,
            unbooked=data.unbooked.on,
            counted=counted,
            plan=self._plan_on,
            label=self.config.rules.label,
        )
        return {
            "days": found,
            "keys": [item.key for item in counted.get(start, ())],
            "fixed": fixed,
            "first_day": data.since.isoformat() if data.since else None,
            "currency": data.currency,
        }

    def money_flow(self, start: date, end: date) -> list[money_flow.Entry]:
        """Every payment in the flow it belongs to, a move once, on the days from `start` to `end`."""
        accounts = {account.iban: account.key for account in self.home.accounts if account.iban}
        return money_flow.between(
            money_flow.entries(self.data.pairs, accounts, self.config.savings_pattern), start, end
        )

    def _share_period(self, period: Period) -> None:
        """Every bank's period-based numbers follow the household's period."""
        if self._finance.period == period:
            return
        self._finance.period = period
        self.hass.loop.call_soon(async_rederive, self.hass)

    def _rebuild(self, now: HouseholdData, since: date) -> dict[date, float]:
        """The days from `since` on without a kept budget, as they ended."""
        for _ in self._rebuild_days(now, since):
            pass
        return self._rebuilt

    def _rebuild_days(self, now: HouseholdData, since: date) -> Iterator[None]:
        """Those that aren't known yet, a day each step."""
        today = now.today
        key = (
            today,
            self._budget_basis(now),
            len(now.pairs),
            len(now.flows),
            money(sum(now.balances.values())),
            tuple(sorted(now.spent.items())),  # a read can also move a payment to another day
            (now.unbooked.total, now.unbooked.held),
        )
        if key != self._rebuilt_for:
            self._rebuilt, self._rebuilt_for = {}, key
        for n in range((today - since).days):
            day = since + timedelta(days=n)
            if day in self._history or day in self._rebuilt or now.since is None or day < now.since:
                continue
            if (budget := self._derive(day, as_of=True).plan.budget(day)) is not None:
                self._rebuilt[day] = budget
            yield

    def day_budget_on(self, day: date) -> dict[str, Any]:
        """The day budget as `day` sees it. The days of this period without a kept
        budget are rebuilt, also those from before last week."""
        data = self.data
        rebuilt = self._rebuild(data, max(data.period.start, _week_before(day)))
        plan = day_budget.plan(data.plan.inputs, self._history, rebuilt)
        return {**day_budget.view(plan, day, data.spent), "currency": data.currency}

    def _balances(
        self, members: list[BankCoordinator], known: _Payments, today: date, *, as_of: bool
    ) -> tuple[dict[str, float], str]:
        """What is on each account, and the currency; with `as_of` at the end of `today`."""
        balances: dict[str, float] = {}
        currency = DEFAULT_CURRENCY
        for account, member in self._read_last(members).items():
            amount, currency = member.data.balances[account]
            stored = known.amounts[member.config_entry.entry_id, account] if as_of else ()
            balances[account] = money(amount - sum(a for day, a in stored if day > today))
        return balances, currency

    def _incomes(self, known: _Payments, today: date) -> list[income.Income]:
        home = self.home
        amounts = {
            home.owner(account): bank.income_amount
            for account in home.accounts
            if (bank := self._finance.banks.get(account.entry_id)) is not None
        }
        unmatched = [(owner, key, tx) for _, owner, key, tx in known.unmatched]
        return income.find(known.received, unmatched, today, self._is_holiday, amounts)

    def _chosen(self, period: Period, placed: dict[date, date], *, as_of: bool) -> Choice | None:
        """The amount chosen to save in this period, else the one its payday had. A past day never
        depends on either: changing one doesn't change the days before."""
        if as_of:
            return None
        if self._choice is not None and self._choice.period_start == period.start:
            return self._choice
        if (kept := placed.get(period.start)) is not None:
            return Choice(period.start, self._payday_amounts[kept])
        return None

    def _placed(
        self, period: Period, bounds: list[tuple[date, date]], rule: payday.PaydayRule
    ) -> dict[date, date]:
        """Which payday, over or to come and also after the goal, has which amount."""
        if not self._payday_amounts:
            return {}
        until = max(self._payday_amounts) + timedelta(days=savings.PAYDAY_MOVES_DAYS)
        coming = payday.paydays_through(period.next_payday, until, rule, self._is_holiday)
        return savings.placed(self._payday_amounts, [*(start for start, _ in bounds), *coming])

    def _unplaced(
        self, placed: dict[date, date], first: date, start: date, goal: savings.Goal | None
    ) -> list[dict[str, Any]]:
        """The amounts that count for no payday, and why. One of before the `first` period known
        is over."""
        paydays = {kept: day for day, kept in placed.items()}
        found = []
        for kept, amount in sorted(self._payday_amounts.items()):
            day = paydays.get(kept)
            if day is None:
                reason = "no_payday" if kept >= first else None
            elif day <= start:
                reason = None
            elif goal is None:
                reason = "no_goal"
            else:
                reason = "after_goal" if day > goal.day else None
            if reason:
                found.append({"date": kept.isoformat(), "amount": amount, "reason": reason})
        return found

    def _derive(self, today: date, *, as_of: bool = False) -> HouseholdData:
        """What the household's numbers come from; with `as_of`, as it stood at the
        end of `today` (a past day): the payments made after it left out, and taken
        out of the balances."""
        config, members = self.config, self._members()
        known = self._known_payments(members)
        if as_of:
            known = known.until(today)
        pairs = {p.item.key: (p.account, p.item) for p in known.all}
        balances, currency = self._balances(members, known, today, as_of=as_of)

        incomes = self._incomes(known, today)
        main = income.main_earner(incomes, config.main_earner)
        fallback = self._fallback_payday(members)
        period = income.household_period(today, main, fallback)
        bounds = income.household_bounds(period, main, today, fallback, BANK_MAX_PERIODS)

        debits = [debit for _, debit in known.debits]
        costs = fixed_costs.apply(
            fixed_costs.detect(debits, today), config.fixed_edits, debits, known.named, today=today
        )
        dues = fixed_costs.schedule(costs, debits, period.start, period.last_day(today), today)
        groups = fixed_costs.groups(costs, {key: item.category for key, (_, item) in pairs.items()})
        fixed_paid = calculation.paid_by(costs, dues)

        pay_rule = main.payday if main else payday.PaydayRule(day=fallback)
        placed = self._placed(period, bounds, pay_rule)
        choice = self._chosen(period, placed, as_of=as_of)
        saved, standing = self._savings(
            known.flows, balances, period, main, pay_rule, today, choice, placed
        )
        first_start = min((start for start, _ in bounds), default=period.start)
        saved["unplaced"] = self._unplaced(
            placed, first_start, period.start, standing.goal if standing else None
        )

        in_it, for_it = self._set_aside(known, balances, dues, groups, period, today)
        if as_of:
            open_, pot = self._unbooked, Pot(in_it)
            back = open_.aside  # it was still there
            dues = set_aside.cover(dues, for_it, pot.balance)
        else:
            open_ = self._unbooked = self._open(
                members, known, dues, saved["needed_this_period"], today, (in_it, for_it)
            )
            pot = self._pot(members, incomes, in_it, for_it, today)
            back = pot.arriving
            dues = set_aside.cover(dues, for_it, pot.balance, open_.taken)

        spent, ordinary = periods.spent_per_day(((p.day, p.item) for p in known.all), fixed_paid)
        back += open_.held  # what left the balances and hasn't been spent on this day
        for day, amount in open_.days().items():
            if day <= today:
                spent[day] = spent.get(day, 0.0) + amount
            else:
                back += amount
        # By booking: that is how far back the bank goes, the days before it are incomplete.
        first = min((item.tx["d"] for _, item in pairs.values()), default=None)
        since = date.fromisoformat(first) if first else None
        usual = periods.usual_per_day(ordinary, bounds[:-1], since or today)
        plan = self._plan(
            today, period, pay_rule, incomes, costs, dues, balances, saved, spent, usual, back
        )
        return HouseholdData(
            today=today,
            period=period,
            incomes=incomes,
            main=main,
            fixed_costs=costs,
            fixed_due=dues,
            fixed_paid=fixed_paid,
            groups=groups,
            due_months=fixed_costs.due_months(costs, debits),
            pairs=list(pairs.values()),
            bounds=bounds,
            since=since,
            balances=balances,
            currency=currency,
            flows=known.flows,
            savings=saved,
            standing=standing,
            choice=choice,
            placed=placed,
            spent=spent,
            unbooked=open_,
            plan=plan,
            aside=pot,
        )

    def _set_aside(
        self,
        known: _Payments,
        balances: Mapping[str, float],
        dues: list[Due],
        groups: Mapping[FixedCost, str],
        period: Period,
        today: date,
    ) -> tuple[float, list[Due]]:
        """What is in the account set aside for fixed costs, as far as it's listed, and the
        costs it still has to pay."""
        if (aside := self.config.set_aside) is None:
            return 0.0, []
        if aside.anchor is not None and self.home.account(aside.account) is None:
            in_it = set_aside.balance_on(today, known.aside_flows, aside.anchor)
        else:
            in_it = balances.get(aside.account, 0.0)
            if today == dt_util.now().date() and self._emptied(aside.account):
                in_it = 0.0
        rent = {cost for cost, group in groups.items() if group == "rent"}
        return in_it, set_aside.to_pay(dues, aside.purpose, rent, today, period.last_day(today))

    def _emptied(self, account: str) -> bool:
        """Whether the last read said an account is empty, before a second one confirms it."""
        member = self._read_last(self._members()).get(account)
        return member is not None and account in member.data.emptied

    def _above(
        self,
        states: Mapping[str, unbooked.Open | None],
        current: set[str],
        incomes: Iterable[income.Income],
    ) -> list[float]:
        """What is in the balance of a current account and not listed, and isn't something else
        that came in: an income, or from another own account."""
        above = [
            one.above
            for key, one in states.items()
            if key in current and one is not None and one.above
        ]
        arrived = [amount for key, amount in self._unbooked.arrived if key in current]
        expected = [money(i.amount) for i in incomes if i.expected and i.amount]
        return set_aside.without(above, [*arrived, *expected])

    def _pot(
        self,
        members: list[BankCoordinator],
        incomes: list[income.Income],
        in_it: float,
        costs: list[Due],
        today: date,
    ) -> Pot:
        """What is in it today, with the money that shows on one side only."""
        if (aside := self.config.set_aside) is None:
            return Pot()
        current = self.home.keys("person", "joint")
        read_last = self._read_last(members)
        states = {key: member.data.unbooked.get(key) for key, member in read_last.items()}
        above = self._above(states, current, incomes)
        if self.home.account(aside.account) is None:
            return set_aside.on_its_way(
                in_it, costs, linked=False, left_current=self._unbooked.aside, above=above
            )
        its = states.get(aside.account)
        lots = [lot.amount for lot in its.lots] if its is not None else []
        if self._emptied(aside.account):
            lots = [read_last[aside.account].data.balances[aside.account][0]]
        # Listed on the other side only, and not in its balance already.
        to_it = [
            amount
            for _, amount in self._on_its_way(members, {aside.account}, today)
            if amount > in_it or (its is not None and its.above != amount)
        ]
        from_it = list(self._came_from(members, aside.account, current, today))
        to_current = [
            amount
            for key, amount in self._on_its_way(members, current, today, {aside.account})
            if (one := states.get(key)) is not None and one.above != amount
        ]
        return set_aside.on_its_way(
            in_it,
            costs,
            linked=True,
            left_current=self._unbooked.aside,
            above=above,
            # Listed on either side, so no longer in doubt.
            lots=set_aside.without(set_aside.without(lots, from_it), to_current),
            to_it=sum(to_it),
            from_it=sum(set_aside.without(from_it, lots)),  # the rest is off its balance already
            to_current=sum(to_current),
        )

    @staticmethod
    def _read_last(members: list[BankCoordinator]) -> dict[str, BankCoordinator]:
        """The bank that read each account last. When two link one and one of them fails, what
        that one knows is old: its payments may be booked in the other's."""
        found: dict[str, BankCoordinator] = {}
        for member in members:
            for key in member.data.balances:
                at = member.data.read_at.get(key)
                if key not in found or (at and at > found[key].data.read_at.get(key, at)):
                    found[key] = member
        return found

    def _open(
        self,
        members: list[BankCoordinator],
        known: _Payments,
        dues: list[Due],
        to_save: float | None,
        today: date,
        aside: tuple[float, list[Due]],
    ) -> unbooked.Spending:
        """What the current accounts paid that isn't booked yet, without what is no spending."""
        home = self._finance.home
        current = home.keys("person", "joint")
        accounts: dict[str, unbooked.Open | None] = {}
        for key, member in self._read_last(members).items():
            one = member.data.unbooked.get(key)
            if key in current or (one is not None and one.above):
                accounts[key] = one
        near = timedelta(days=unbooked.MIRROR_DAYS)
        expected = [
            (due.cost.account, money(due.amount))
            for due in dues
            if due.unpaid and (due.status == "late" or due.day <= today + near)
        ]
        if to_save:
            expected.append((self._saved_from((p.account, p.item) for p in known.all), to_save))
        in_it, for_it = aside
        pot = self.config.set_aside
        if (
            pot is not None
            and in_it
            and home.account(pot.account)
            and accounts.get(pot.account) is None
        ):
            # What is unlisted in it isn't known: all that is in it can have come just now.
            accounts[pot.account] = unbooked.Open(above=in_it)
        misses = money(sum(due.amount for due in for_it) - in_it)
        return unbooked.spending(
            accounts,
            self._halfway(members, accounts, today - near),
            expected,
            (misses, set_aside.amounts(for_it)),
        )

    def _saved_from(self, payments: Iterable[tuple[str, Classified]]) -> str | None:
        """The current account the last transfer to savings left."""
        current = self.home.keys("person", "joint")
        found = (
            (made_day(item.tx), account)
            for account, item in payments
            if item.kind == "savings" and item.tx["a"] < 0 and account in current
        )
        return max(found, default=(None, None))[1]

    def _halfway(
        self,
        members: list[BankCoordinator],
        accounts: Mapping[str, unbooked.Open | None],
        since: date,
    ) -> Iterator[tuple[str, float]]:
        """(account, amount) of the transfers since then that only the account they went to lists."""
        ibans = {
            a.iban: a.key
            for a in self.home.accounts
            if a.iban and (one := accounts.get(a.key)) and one.lots
        }
        if not ibans:
            return
        stored = {key: member.stored(key) for key, member in self._read_last(members).items()}
        gone = {
            key: Counter(
                -tx["a"]
                for tx in stored.get(key, {}).values()
                if tx["a"] < 0 and made_day(tx) >= since
            )
            for key in ibans.values()
        }
        for rows in stored.values():
            for tx in rows.values():
                key = ibans.get(tx.get("iban") or "")
                if key is None or tx["a"] <= 0 or made_day(tx) < since:
                    continue
                if gone[key][tx["a"]]:
                    gone[key][tx["a"]] -= 1
                else:
                    yield key, tx["a"]

    def _moves(self, data: HouseholdData) -> list[dict[str, Any]]:
        """The next transfers. `key` is the account to move to, None for the savings."""
        names = account_names(self.hass)
        plan = [row for row in data.savings["plan"] if not row["done"]]
        going_out, saving = self._going_out(data)
        if data.plan.inputs.savings_needed and saving is None:
            plan = plan[1:]  # this period's is the first, and it left already
        plan = [row for row in plan if row["amount"]]
        found = moves.upcoming(
            plan, self._short(data, going_out), self._ready(data), self._aside_name()
        )
        return [
            {**move, "account": key and names.account(key), "key": key}
            for move in found
            for key in (move["account"],)
        ]

    def _aside_name(self) -> str | None:
        """What the account set aside for fixed costs is called."""
        if (aside := self.config.set_aside) is None:
            return None
        return self.config.savings_names.get(aside.account) or default_savings_name(
            self.hass, aside.account
        )

    def _aside_line(self) -> calculation.Aside | None:
        aside = self.config.set_aside
        return None if aside is None else calculation.Aside(self._aside_name(), aside.purpose)

    def set_aside_for(self, due: Due) -> dict[str, Any] | None:
        """What is ready for this cost in the account set aside, and for all of its group."""
        if not due.covered:
            return None
        group = self.data.groups.get(due.cost)
        same = [
            d
            for d in self.data.fixed_due
            if d.unpaid and (d is due or (group and self.data.groups.get(d.cost) == group))
        ]
        ready, costs = money(sum(d.covered for d in same)), money(sum(d.amount for d in same))
        return {
            "account": self._aside_name(),
            "amount": money(due.covered),
            "all": money(due.covered) == money(due.amount),
            "group_amount": ready,
            "group_all": ready == costs,
            "group_count": len(same),
        }

    def _ready(self, data: HouseholdData) -> list[moves.Expected]:
        """What can go back from the account set aside. What is on its way has left it already."""
        if self._reported_until(data.today) is None:
            return []
        leaving, found = data.aside.leaving, []
        for due in sorted(data.fixed_due, key=lambda due: due.day):
            gone = min(leaving, due.covered)
            leaving = money(leaving - gone)
            found.append(moves.Expected(due.cost.account, due.day, money(due.covered - gone)))
        return moves.set_aside(found, data.today)

    def _going_out(self, data: HouseholdData) -> tuple[list[moves.Expected], moves.Expected | None]:
        """What the accounts still pay this period, and this period's saving among it: None
        when there is none, or when it left its account and isn't booked everywhere yet."""
        inputs = data.plan.inputs
        costs = [
            moves.Expected(due.cost.account, due.day, money(due.amount - due.covered))
            for due in data.fixed_due
            if due.unpaid and due.amount > due.covered
        ]
        if not inputs.savings_needed:
            return moves.without(costs, data.unbooked.taken), None
        saving = moves.Expected(
            self._saved_from(data.pairs), inputs.savings_day, inputs.savings_needed
        )
        # A bill of the same amount goes first: in doubt the saving is still to do.
        left = moves.without([*costs, saving], data.unbooked.taken)
        if saving not in left:
            return left, None
        savings_accounts = self.home.saving_keys()
        on_its_way = [
            *((key, amount) for key, amount in data.unbooked.arrived if key in savings_accounts),
            *self._on_its_way(self._members(), savings_accounts, data.today),
        ]
        if any(amount >= saving.amount for _, amount in on_its_way):
            left.remove(saving)
            return left, None
        return left, saving

    def _short(self, data: HouseholdData, going_out: list[moves.Expected]) -> list[moves.Short]:
        """The current accounts that can't pay `going_out` and get no money in time; none while
        a bank isn't in or an account was never read.

        The balances are as the bank has them: what is paid and not booked yet is off them."""
        if self._reported_until(data.today) is None:
            return []
        current = self.home.keys("person", "joint")
        balances = {
            a.key: data.balances[a.key]
            for a in self.home.accounts
            if a.key in current and a.key in data.balances
        }
        # Money that is in a balance and not listed yet, which can be an income or a transfer.
        members = self._members()
        above = [
            (key, one.above)
            for key, member in self._read_last(members).items()
            if key in balances and (one := member.data.unbooked.get(key)) is not None and one.above
        ]
        came_in = {
            item.key: (item.tx["d"], account) for account, item in data.pairs if item.tx["a"] > 0
        }
        coming_in = [
            moves.Expected(
                max((came_in[key] for key in found.keys if key in came_in), default=("", None))[1],
                found.next_date,
                found.amount,
            )
            for found in data.incomes
            if found.expected and found.amount
        ]
        on_its_way = list(self._on_its_way(members, set(balances), data.today))
        for money_in in above:
            if money_in in on_its_way:
                on_its_way.remove(money_in)
            else:
                coming_in = moves.without(coming_in, [money_in])
        for key, amount in on_its_way:
            balances[key] = money(balances[key] + amount)
        return moves.short(
            balances, going_out, coming_in, data.today, data.period.last_day(data.today)
        )

    def _on_its_way(
        self,
        members: list[BankCoordinator],
        to: set[str],
        today: date,
        left: set[str] | None = None,
    ) -> Iterator[tuple[str, float]]:
        """(account, amount) of the last days' transfers to one of these accounts that only the
        account they left lists; with `left` only from those."""
        since = today - timedelta(days=unbooked.MIRROR_DAYS)
        ibans = {a.iban: a.key for a in self.home.accounts if a.iban and a.key in to}
        stored = {key: member.stored(key) for key, member in self._read_last(members).items()}
        arrived = {
            key: Counter(
                tx["a"]
                for tx in stored.get(key, {}).values()
                if tx["a"] > 0 and made_day(tx) >= since
            )
            for key in to
        }
        for rows in (rows for key, rows in stored.items() if left is None or key in left):
            for tx in rows.values():
                key = ibans.get(tx.get("iban") or "")
                if key is None or tx["a"] >= 0 or made_day(tx) < since:
                    continue
                if arrived[key][-tx["a"]]:
                    arrived[key][-tx["a"]] -= 1
                else:
                    yield key, money(-tx["a"])

    def _came_from(
        self, members: list[BankCoordinator], account: str, current: set[str], today: date
    ) -> Iterator[float]:
        """The last days' transfers from this account that only the one they came in on lists."""
        since = today - timedelta(days=unbooked.MIRROR_DAYS)
        iban = next((a.iban for a in self.home.accounts if a.key == account), None)
        stored = {key: member.stored(key) for key, member in self._read_last(members).items()}
        gone = Counter(
            -tx["a"]
            for tx in stored.get(account, {}).values()
            if tx["a"] < 0 and made_day(tx) >= since
        )
        for key in current:
            for tx in stored.get(key, {}).values():
                if iban is None or tx.get("iban") != iban or tx["a"] <= 0 or made_day(tx) < since:
                    continue
                if gone[tx["a"]]:
                    gone[tx["a"]] -= 1
                else:
                    yield money(tx["a"])

    def _not_booked(self, data: HouseholdData) -> dict[str, Any] | None:
        """What is paid and not booked yet, per account; None when no account's is known."""
        if not data.unbooked.known:
            return None
        names = account_names(self.hass)
        return {
            "total": data.unbooked.total,
            "today": data.unbooked.on(data.today),
            "accounts": [
                {
                    "key": key,
                    "account": names.account(key),
                    "amount": money(sum(lot.amount for lot in lots)),
                }
                for key, lots in data.unbooked.lots.items()
            ],
        }

    def _known_payments(self, members: list[BankCoordinator]) -> _Payments:
        """Made again when a bank read or sorted its payments, or the household changed."""
        views = [(member, view) for member in members if (view := member.view) is not None]
        source = (*(view for _, view in views), self.home, self._finance.config)
        if (
            (known := self._payments) is not None
            and len(known.source) == len(source)
            and all(a is b for a, b in zip(known.source, source))
        ):
            return known
        pairs: dict[str, _Payment] = {}
        received: list[tuple[income.IncomeRule, dict[str, dict[str, Any]]]] = []
        amounts: dict[tuple[str, str], list[tuple[date, float]]] = {}
        for member, view in views:
            made = {item.key: made_day(item.tx) for _, item in view.pairs}
            for account, item in view.pairs:
                if item.key not in pairs:
                    pairs[item.key] = _Payment(account, item, made[item.key])
            for account in member.data.balances:
                amounts[member.config_entry.entry_id, account] = [
                    (made.get(f"{account}:{key}") or made_day(tx), tx["a"])
                    for key, tx in member.stored(account).items()
                ]
            came_in = {i.key: i.tx for _, i in view.pairs if i.kind in INCOME_KINDS}
            received += [(rule, came_in) for rule in member.income_rules]
        every = list(pairs.values())
        aside = self._aside_transfers(members)
        debits = self._debits(every)
        self._payments = _Payments(
            source=source,
            all=every,
            received=received,
            unmatched=self._unmatched_income(every),
            amounts=amounts,
            debits=debits,
            named=fixed_costs.named(self.config.fixed_edits, (debit.name for _, debit in debits)),
            flows=self._flows(members, every),
            aside=frozenset(aside),
            aside_flows=sorted(aside.values()),
        )
        return self._payments

    def _aside_transfers(self, members: list[BankCoordinator]) -> dict[str, savings.Flow]:
        """{payment key: (day, what it moved into it)} of the other own accounts' transfers to and
        from the account set aside for fixed costs."""
        if (aside := self.config.set_aside) is None:
            return {}
        linked = self.home.account(aside.account)
        found = {}
        for account, member in self._read_last(members).items():
            for key, tx in member.stored(account).items() if account != aside.account else ():
                if linked is not None:
                    same = linked.iban is not None and tx.get("iban") == linked.iban
                else:
                    number = merchants.savings_number(tx, self.config.savings_pattern)
                    same = number is not None and merchants.savings_key(number) == aside.account
                if same:
                    found[f"{account}:{key}"] = made_day(tx), -tx["a"]
        return found

    def _categories(self, data: HouseholdData) -> dict[str, dict[str, Any]]:
        names = account_names(self.hass)
        return classify.category_totals(
            [item for _, item in data.pairs],
            self.config.rules.keys,
            data.period.start,
            data.period.last_day(data.today) + timedelta(days=1),
            accounts={item.key: names.account(account) for account, item in data.pairs},
        )

    def _usual(self, data: HouseholdData, *, by_month: bool) -> table.Usual | None:
        """The usual month, by the month a bill was for (rent paid a day early isn't
        less rent), or the usual pay period."""
        if by_month:
            return table.usual(data.pairs, data.months, data.flows, data.since, data.due_months)
        return table.usual(
            data.pairs, table.period_columns(data.bounds, BANK_MAX_PERIODS), data.flows, data.since
        )

    def spending_table(
        self, data: HouseholdData, columns: list[table.Column], *, by_month: bool, due: bool
    ) -> dict[str, Any]:
        """The spending per category in `columns`, each named as the household has it;
        with `due` a fixed cost counts in the month it was for."""
        settings = self.config
        result = table.spending_table(
            data.pairs,
            columns,
            settings.rules.keys,
            data.flows,
            self._usual(data, by_month=by_month),
            due_months=data.due_months if due else None,
            balance=data.savings["balance"],
            pct=settings.table_pct,
            minimum=settings.table_min,
            total_pct=settings.table_total_pct,
        )
        for row in result["rows"]:
            category = settings.rules.category(row["category"])
            row["label"] = settings.rules.label(row["category"])
            row["icon"] = category.icon if category else None
        return result

    def _questions(self, data: HouseholdData) -> list[Question]:
        since = table.month_columns(data.today, QUESTION_MONTHS)[0].start
        items = [item for _, item in data.pairs]
        own = questions.own_accounts(items, self._declined, self._holders(items))
        asked = {key for question in own for key in question.keys}
        salaries = {i.person: i for i in data.incomes if i.kind == "salary"}
        awaited = [
            questions.Awaited(
                member.config_entry.entry_id,
                salaries[member.person],
                tuple(i for _, i in member.view.pairs if i.key not in asked),
            )
            for member in self._members()
            if member.view is not None and member.person in salaries
        ]
        return [
            *questions.salaries(awaited, self._declined),
            *own,
            *questions.one_offs(items, data.fixed_paid, since, self._declined),
            *questions.shops((item for item in items if item.key not in asked), since),
        ]

    def _holders(self, items: list[Classified]) -> dict[str, str]:
        """The members' full names and whose they are."""
        home = self.home
        owners = {
            a.iban: home.owner(a) for a in home.accounts if a.iban and a.role in ("person", "joint")
        }
        return questions.holders(items, owners, home.persons)

    def _insights(self, data: HouseholdData) -> dict[str, Any] | None:
        today, inputs = data.today, data.plan.inputs
        return insights.evaluate(
            insights.Inputs(
                today=today,
                since=data.since,
                reported=self._reported(today),
                period_start=data.period.start,
                last_day=inputs.last_day,
                remaining=day_budget.remaining(inputs) if inputs.income_known else None,
                spent=data.spent,
                usual_per_day=inputs.usual_per_day,
                flows=data.flows,
                dues=data.fixed_due,
                short=day_budget.shortfall(inputs),
                table=self.spending_table(data, data.months[-2:], by_month=True, due=True),
                so_far=table.so_far(data.pairs, data.months, data.since, data.fixed_paid),
                questions=len(data.questions[: questions.MAX_QUESTIONS]),
            )
        )

    def _calculation(
        self, data: HouseholdData
    ) -> tuple[dict[str, calculation.LineId], dict[str, Any] | None]:
        """The payments in each line, and the day budget as one sum; None while no
        income is known."""
        if not data.plan.inputs.income_known:
            return {}, None
        home = self._finance.home
        current = {key for key in home.keys("person", "joint") if key in data.balances}
        ibans = {a.iban for a in home.accounts if a.key in current and a.iban}
        aside, aside_keys = self._aside_line(), self._known_payments(self._members()).aside
        # A bill is paid when the bank books it, as in the list of the period's bills.
        booked = [
            calculation.Booked(
                key=item.key,
                day=date.fromisoformat(item.tx["d"])
                if item.key in data.fixed_paid
                else made_day(item.tx),
                amount=item.tx["a"],
                kind=item.kind,
                internal=item.kind == "own" and item.tx.get("iban") in ibans,
                set_aside=item.kind == "own" and item.key in aside_keys,
            )
            for account, item in data.pairs
            if account in current
        ]
        rent = {cost for cost, group in data.groups.items() if group == "rent"}
        earner = data.main.person if data.main else None
        # Spent before the period is in what the accounts held when it started.
        since = data.period.start
        before = data.unbooked.on(None) + sum(
            a for day, a in data.unbooked.days().items() if since <= day < data.today
        )
        return (
            calculation.lines_of(
                booked, data.incomes, data.fixed_paid, rent, data.period.start, data.today, aside
            ),
            calculation.calculation(
                data.plan, booked, data.incomes, data.fixed_paid, rent, earner, before, aside
            ),
        )

    def _health(self, data: HouseholdData) -> dict[str, Any]:
        today, plan = data.today, data.plan
        tomorrow = today + timedelta(days=1)
        saving = data.day_budget["saving"]
        return health.evaluate(
            health.Inputs(
                last_week=day_budget.kept_last_week(plan, today, data.spent),
                today_left=data.day_budget["today"]["left"],
                budget=plan.budget(today) or 0.0,
                per_day=plan.budget(tomorrow) or 0.0,
                until=plan.segment(tomorrow).end,
                goal=data.savings["goal"],
                shortfall=data.savings["shortfall"],
                needed_this_period=data.savings["needed_this_period"],
                save_by=plan.inputs.savings_day,
                next_payday_amount=data.savings["next_payday_amount"],
                next_payday=max(data.period.next_payday, tomorrow),
                fixed_open=fixed_costs.summary(data.fixed_due)["to_keep"],
                fixed_open_count=sum(1 for due in data.fixed_due if due.unpaid),
                fixed_short=day_budget.shortfall(plan.inputs),
                withdrawn=-sum(a for day, a in data.flows if a < 0 and day >= data.period.start),
                **day_budget.usual(plan),
                chosen_short=saving["shortfall"]
                if saving and saving["chosen"] and saving["amount"]
                else 0.0,
                late=[
                    health.Late(i.person, (today - i.next_date).days)
                    for i in data.incomes
                    if i.late
                ],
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
        usual: float | None,
        back: float,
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
            to_savings=saved["next_payday_amount"] or 0.0,
        )
        current = sum(balances[k] for k in home.keys("person", "joint") if k in balances)
        expected = [
            day_budget.Expected(income.arrives(i, today), i.person, i.amount)
            for i in income.upcoming(incomes, today, next_period.end)
            if i.amount
        ]
        inputs = day_budget.Inputs(
            today=today,
            available=current + back + spent.get(today, 0.0),
            spent_today=spent.get(today, 0.0),
            period_start=period.start,
            period_end=end,
            incomes=tuple(expected),
            dues=tuple(dues),
            savings_needed=saved["needed_this_period"] or 0.0,
            next_period=next_period,
            usual_per_day=usual,
            tight_below=self.config.tight_threshold,
            holiday=self._finance.holiday,
            income_known=any(i.starts for i in incomes),
        )
        return day_budget.plan(inputs, self._history)

    def _flows(
        self, members: list[BankCoordinator], payments: Iterable[_Payment]
    ) -> list[savings.Flow]:
        """The linked savings accounts' transactions, and transfers to unlinked ones."""
        home = self._finance.home
        # An account two entries link is stored once, under the same keys.
        linked = {
            (account, key): tx
            for account in home.saving_keys()
            for member in members
            for key, tx in member.stored(account).items()
        }
        flows = [(made_day(tx), tx["a"]) for tx in linked.values()]
        flows += [
            (p.day, -p.item.tx["a"])
            for p in payments
            if p.item.kind == "savings" and p.item.tx.get("iban") not in home.savings_ibans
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
        choice: Choice | None,
        placed: dict[date, date],
    ) -> tuple[dict[str, Any], Standing | None]:
        linked = [balances[k] for k in self._finance.home.saving_keys() if k in balances]
        now = savings.balance(sum(linked) if linked else None, flows, self.config.anchor)
        goal = self.config.goal(today)
        paydays = self._paydays(period, goal, rule)
        withdrawn = savings.last_withdrawal(flows)
        person = main.person if main else None
        pace = savings.pace(goal, now, flows, paydays, period.start, today, choice)
        standing = savings.standing(
            goal, now, flows, paydays, period.start, today, self._own_amounts(placed)
        )
        view = {
            "balance": now,
            "balance_source": "bank" if linked else "transfers",
            **pace,
            **savings.ahead(standing, standing.still(choice) if standing else 0.0),
            "last_withdrawal": withdrawn.isoformat() if withdrawn else None,
            "months": savings.months(flows, now or 0.0, today),
            **savings.totals(flows, today),
            "paydays_remaining": [{"date": d.isoformat(), "person": person} for d in paydays],
        }
        return view, standing

    def _own_amounts(self, placed: dict[date, date]) -> dict[date, float]:
        return {day: self._payday_amounts[kept] for day, kept in placed.items()}

    def _saving(self, data: HouseholdData) -> dict[str, Any] | None:
        """What this period still saves, chosen or calculated; None without a goal."""
        if (now := data.standing) is None:
            return None
        inputs = data.plan.inputs
        return {
            "amount": data.savings["needed_this_period"],
            "calculated": money(now.calculated),
            "chosen": data.choice is not None,
            "most": day_budget.most_to_save(inputs),
            "shortfall": day_budget.shortfall(inputs, inputs.savings_needed),
            "saved": now.saved,
            "date": inputs.savings_day.isoformat(),
            "per_payday": data.savings["needed_per_payday"],
            "paydays_left": now.paydays,
            "goal_date": now.goal.day.isoformat(),
        }

    def _savings_moves(self, data: HouseholdData) -> list[dict[str, Any]]:
        if (now := data.standing) is None:
            return []
        inputs = data.plan.inputs
        paydays = [
            date.fromisoformat(payday["date"]) for payday in data.savings["paydays_remaining"]
        ]
        normal = inputs.next_period if inputs.income_known else None
        return savings.moves(
            now,
            inputs.savings_needed,
            inputs.savings_day,
            data.flows,
            paydays,
            data.period.start,
            None if normal is None else normal.room,
        )

    def preview(self, *, spend: float | None, save: float | None) -> dict[str, Any] | None:
        """The period after spending an amount today, or still saving one; None when
        there is no goal to save for."""
        inputs, now = self.data.plan.inputs, self.data.standing
        if save is None:
            return preview.spend(inputs, now, spend or 0.0)
        return None if now is None else preview.save(inputs, now, save)

    def preview_payday(self, day: date, amount: float) -> dict[str, Any] | None:
        """A payday to come with this amount, next to how it is now; None when it isn't one."""
        inputs, now = self.data.plan.inputs, self.data.standing
        paydays = [one["date"] for one in self.data.savings["paydays_remaining"]]
        after = inputs.next_period
        if now is None or after is None or day.isoformat() not in paydays:
            return None
        index, still = paydays.index(day.isoformat()), now.still(self.data.choice)
        if index:
            rule = self._payday_rule(self.data)
            following = payday.next_payday_after(day, rule, self._is_holiday)
            after = replace(after, start=day, end=following - timedelta(days=1))

        def at(own: float | None) -> dict[str, Any]:
            return preview.payday(inputs, now, after, index, own, still)

        return {
            "before": at(now.chosen[index]),
            "after": at(amount),
            "period": {
                "start": after.start.isoformat(),
                "end": after.end.isoformat(),
                "days": after.days,
            },
            "calculated": at(None)["amount"],
            "most": money(max(0.0, after.room)) if inputs.income_known else None,
            "paydays_left": now.paydays,
            "goal_date": now.goal.day.isoformat(),
        }

    def _outlook(self, data: HouseholdData) -> dict[str, Any] | None:
        """Where the savings end at the pace of the spending; None without a goal."""
        if (now := data.standing) is None:
            return None
        inputs = data.plan.inputs
        rule = self._payday_rule(data)

        def following(day: date) -> date:
            return payday.next_payday_after(day, rule, self._is_holiday)

        reached = savings.reached_on(
            now, data.savings["avg_per_payday"], data.period.next_payday, following
        )
        return {
            **savings.outlook(
                self._base(data, now),
                now,
                inputs.savings_needed,
                (now.goal.day - data.today).days,
                periods.pace(data.spent, data.bounds, self._reported(data.today), data.since),
                inputs.usual_per_day,
                data.day_budget["today"]["budget"],
            ),
            "six_months": {
                "per_payday": data.savings["avg_per_payday"],
                "projected": data.savings["projected_at_goal_date"],
                "reached_on": reached.isoformat() if reached else None,
            },
            "habits": savings.habits(
                now,
                data.savings["needed_per_payday"],
                data.flows,
                data.bounds,
                data.since,
                data.period.next_payday,
                following,
            ),
        }

    def _payday_rule(self, data: HouseholdData) -> payday.PaydayRule:
        return (
            data.main.payday
            if data.main
            else payday.PaydayRule(day=self._fallback_payday(self._members()))
        )

    def _base(self, data: HouseholdData, now: Standing) -> float:
        """The savings on the goal date of `now` when nothing more is spent."""
        inputs, rule = data.plan.inputs, self._payday_rule(data)
        paydays = self._paydays(data.period, now.goal, rule)
        this_period = now.still(data.choice)
        amounts = now.amounts(this_period)
        normal = inputs.next_period and replace(
            inputs.next_period, to_savings=next(iter(amounts), now.per_payday(this_period))
        )
        return day_budget.projection(
            replace(inputs, savings_needed=money(this_period), next_period=normal),
            now.balance,
            now.goal.day,
            paydays,
            payday.next_payday_after(
                paydays[-1] if paydays else data.period.next_payday, rule, self._is_holiday
            ),
            amounts,
        )

    def _paydays(
        self, period: Period, goal: savings.Goal | None, rule: payday.PaydayRule
    ) -> list[date]:
        """The household's paydays from the next one up to and including the goal date."""
        if goal is None:
            return []
        return payday.paydays_through(period.next_payday, goal.day, rule, self._is_holiday)

    def budget(
        self, goal_amount: float | None, goal_date: date | None, per_day: list[float]
    ) -> dict[str, Any]:
        """The period and the savings goal, also for another amount or date, with
        where spending `per_day` from today ends on the goal date."""
        data = self.data
        today, period = data.today, data.period
        goal = self.config.goal(today, goal_amount, goal_date)
        result: dict[str, Any] = {"period": period.view(today), "goal": None, "what_if": []}
        balance = data.savings["balance"]
        if goal is None or balance is None:
            return result
        paydays = self._paydays(period, goal, self._payday_rule(data))
        pace = savings.pace(goal, balance, data.flows, paydays, period.start, today, data.choice)
        own = self._own_amounts(data.placed)
        now = savings.standing(goal, balance, data.flows, paydays, period.start, today, own)
        assert now is not None  # there is a goal and a balance
        base = self._base(data, now)
        days_left = (goal.day - today).days
        result["goal"] = {
            "balance": balance,
            **pace,
            **savings.ahead(now, now.still(data.choice)),
            "days_left": days_left,
            "base_at_goal": base,
        }
        result["what_if"] = savings.what_if(base, goal.amount, days_left, per_day)
        return result

    def spending(self) -> list[tuple[date, float, str]]:
        """(day, amount, name) of every spending transaction, for `bank_savings`."""
        return [
            (made_day(item.tx), -item.tx["a"], merchants.clean_name(merchants.shop_name(item.tx)))
            for _, item in (self.data.pairs if self.data else [])
            if item.kind == "spend"
        ]

    def _unmatched_income(
        self, payments: Iterable[_Payment]
    ) -> list[tuple[date, str, str, dict[str, Any]]]:
        """(day, owner, key, transaction) of money into a current account that no income
        rule claims: where unconfigured allowances are found."""
        home = self._finance.home
        keywords = home.income_keywords
        out = []
        for payment in payments:
            item, known = payment.item, home.account(payment.account)
            if item.tx["a"] <= 0 or known is None or known.role not in ("person", "joint"):
                continue
            if keywords and matches_any(item.tx, keywords):
                continue
            out.append((payment.day, home.owner(known), item.key, item.tx))
        return out

    def _debits(self, payments: Iterable[_Payment]) -> list[tuple[date, fixed_costs.Debit]]:
        """(day it was made, debit) of the spending, as the fixed costs are found in it."""
        persons = {account.key: account.person for account in self._finance.home.accounts}
        out = []
        for payment in payments:
            item = payment.item
            if item.kind != "spend":
                continue
            name = merchants.clean_name(merchants.shop_name(item.tx))
            debit = fixed_costs.Debit(
                key=item.key,
                day=date.fromisoformat(item.tx["d"]),  # booked
                amount=-item.tx["a"],
                name=name,
                group=item.tx.get("iban") or name.lower(),
                owner=persons.get(payment.account),
                account=payment.account,
            )
            out.append((payment.day, debit))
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
    wanted = next(
        (s for s in calendar.supported_languages if s.split("_")[0].lower() == short), None
    )
    if wanted and wanted != calendar.default_language:
        calendar = holidays.country_holidays(country, years=years, expand=False, language=wanted)
    return calendar.get
