"""Income per person: when it last came, and when and how much comes next.

An income rule matches incoming payments by keyword, against the counterparty
or the description like a category rule. Payments within `min_gap_days` of the
one before (holiday pay, a correction) belong to it. The next date follows the
rule's `PaydayRule` from the last payment; the amount is the last one, or the
median of the last six. An allowance is a rule of its own, by default on the
20th and not moved off weekends.

Allowances nobody configured are found by themselves: recurring monthly
payments from the Belastingdienst (zorgtoeslag, huurtoeslag, …), one per account
owner and kind, expected on the median day they came on. A back payment (by its
description) never sets the amount to expect of an allowance.

An income counts on the day it was booked: that starts a period, whatever date its
description has.

An account two banks link brings its payments to both: `assign` gives each payment
to one rule, so it's one income.

The household's pay period runs from the main earner's salary.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from statistics import median
from typing import Any

from .classify import Classified, counterparty, is_claim
from .dates import as_booked
from .kinds import money
from .payday import (
    DEFAULT_RULE,
    MIN_PERIOD_DAYS,
    HolidayCheck,
    PaydayRule,
    Period,
    day_number_bounds,
    is_working_day,
    next_payday_after,
    no_holidays,
    pay_period,
    period_bounds,
    predicted_payday,
    salary_starts,
)
from .rules import longest_match, matches_any

KINDS = ("salary", "allowance")
AMOUNTS = ("last", "median")
MEDIAN_OF = 6
LEARN_FROM = 6  # the last salaries of an employer
# A salary payment opens a household period only when it's at least this share of
# the typical salary and this many days after the last one: a bonus, holiday pay,
# an advance or an expense claim stays income inside the period.
REGULAR_SHARE = 0.6
SALARY_GAP_DAYS = 20
TYPICAL_OF = 12  # months
NEW_EMPLOYER_SHARE = 1 / 3  # of the salary before it, for a first payment to be one

ALLOWANCE_SOURCES = ("belastingdienst",)
ALLOWANCE_NAMES = (
    "zorgtoeslag",
    "huurtoeslag",
    "kinderopvangtoeslag",
    "kindgebonden budget",
    "voorlopige teruggaaf",
)
BACK_PAYMENT_WORDS = ("nabetaling*", "definitieve", "herberekening*", "correctie*")
MONTHLY_GAP = (20, 45)  # days between the last two payments
STOPPED_AFTER = 62  # days since the last payment


@dataclass(slots=True, frozen=True)
class IncomeRule:
    person: str
    keywords: tuple[str, ...]
    payday: PaydayRule = DEFAULT_RULE
    kind: str = "salary"
    min_gap_days: int = MIN_PERIOD_DAYS
    amount: str = "last"


@dataclass(slots=True, frozen=True)
class Income:
    """One person's income: what came last and what's expected next."""

    person: str
    kind: str
    payday: PaydayRule
    starts: tuple[date, ...]  # each payment day, later ones within the gap left out
    last_amount: float | None
    next_date: date
    amount: float | None  # expected
    late: bool  # the expected day has passed without it
    name: str | None = None  # a detected allowance: zorgtoeslag, huurtoeslag, …
    keys: frozenset[str] = frozenset()  # its payments

    @property
    def last_date(self) -> date | None:
        return self.starts[-1] if self.starts else None

    @property
    def expected(self) -> bool:
        """It still has to come in for `next_date`."""
        return self.last_date is None or self.last_date < self.next_date

    def as_dict(self) -> dict[str, Any]:
        last = self.last_date
        return {
            "person": self.person,
            "kind": self.kind,
            "last_date": last.isoformat() if last else None,
            "last_amount": self.last_amount,
            "next_date": self.next_date.isoformat(),
            "amount": self.amount,
            "expected": self.expected,
            "late": self.late,
            "name": self.name,
        }


def _per_day(transactions: Iterable[Mapping[str, Any]]) -> dict[date, float]:
    by_day: dict[date, float] = {}
    for tx in transactions:
        day = date.fromisoformat(tx["d"])
        by_day[day] = by_day.get(day, 0.0) + tx["a"]
    return by_day


def _allowance_payments(
    transactions: Iterable[Mapping[str, Any]], min_gap: int
) -> tuple[dict[date, float], set[date]]:
    """(amount per day, the days with a regular payment). A back payment within
    `min_gap` days of a regular one is left out; any other is that month's payment,
    for an amount that isn't the monthly one."""
    regular_txs: list[Mapping[str, Any]] = []
    back_txs: list[Mapping[str, Any]] = []
    for tx in transactions:
        (back_txs if matches_any(tx, BACK_PAYMENT_WORDS) else regular_txs).append(tx)
    regular = _per_day(regular_txs)
    alone = {
        day: amount
        for day, amount in _per_day(back_txs).items()
        if all(abs((day - other).days) >= min_gap for other in regular)
    }
    return {**regular, **alone}, set(regular)


def _next_amount(amounts: list[float], how: str) -> float | None:
    """The last amount, or the median of the last six."""
    if not amounts:
        return None
    return money(median(amounts[-MEDIAN_OF:]) if how == "median" else amounts[-1])


def assign(
    received: Sequence[tuple[IncomeRule, Mapping[str, Mapping[str, Any]]]],
) -> list[dict[str, Mapping[str, Any]]]:
    """The payments each rule gets, by transaction key, from what its bank received.

    One that several rules match goes to the longest keyword, then to a rule that
    has none to itself, then to the first. An expense claim is nobody's income."""
    matches: dict[str, dict[int, int]] = {}  # transaction key → {rule: match length}
    for index, (rule, payments) in enumerate(received):
        for key, tx in payments.items():
            if tx["a"] > 0 and not is_claim(tx) and (length := longest_match(tx, rule.keywords)):
                matches.setdefault(key, {})[index] = length
    has_own = {index for found in matches.values() if len(found) == 1 for index in found}
    out: list[dict[str, Mapping[str, Any]]] = [{} for _ in received]
    for key, found in matches.items():
        winner = min(found, key=lambda index: (-found[index], index in has_own, index))
        out[winner][key] = received[winner][1][key]
    return out


def learned(
    rule: PaydayRule, salaries: Iterable[Mapping[str, Any]], is_holiday: HolidayCheck
) -> PaydayRule:
    """What to do with a payday on a weekend day or holiday when nobody chose: leave it
    there once one of the employer's last six salaries came on such a day, else move it
    to the working day before."""
    paid = sorted(salaries, key=lambda tx: tx["d"])
    if rule.shift != "auto" or not paid:
        return rule
    employer = counterparty(paid[-1])
    days = [date.fromisoformat(tx["d"]) for tx in paid if counterparty(tx) == employer][
        -LEARN_FROM:
    ]
    moved = all(is_working_day(day, is_holiday) for day in days)
    return replace(rule, shift="previous" if moved else "none")


def expected(
    rule: IncomeRule,
    transactions: Iterable[Mapping[str, Any]],
    today: date,
    is_holiday: HolidayCheck = no_holidays,
) -> Income | None:
    """The income a rule finds; None for a rule without keywords."""
    if not rule.keywords:
        return None
    matching = [
        tx
        for tx in transactions
        if tx["a"] > 0 and matches_any(tx, rule.keywords) and not is_claim(tx)
    ]
    if rule.kind == "salary":
        paid = _salaries(matching, max(rule.min_gap_days, SALARY_GAP_DAYS))
        regular = set(paid)
        starts = sorted(paid)
        opening = {day.isoformat() for day in starts}
        rule = replace(
            rule,
            payday=learned(rule.payday, (tx for tx in matching if tx["d"] in opening), is_holiday),
        )
    else:
        paid, regular = _allowance_payments(matching, rule.min_gap_days)
        starts = salary_starts(paid, rule.min_gap_days)
    if starts:
        next_date = next_payday_after(starts[-1], rule.payday, is_holiday, rule.min_gap_days)
    else:
        next_date = next(
            day
            for offset in range(3)
            if (day := predicted_payday(today.year, today.month + offset, rule.payday, is_holiday))
            >= today
        )
    return Income(
        person=rule.person,
        kind=rule.kind,
        payday=rule.payday,
        starts=tuple(starts),
        last_amount=money(paid[starts[-1]]) if starts else None,
        next_date=next_date,
        amount=_next_amount([paid[d] for d in starts if d in regular], rule.amount),
        late=next_date < today,
    )


def _month(day: date) -> tuple[int, int]:
    return day.year, day.month


def _typical(paid: Iterable[tuple[date, float]]) -> dict[tuple[int, int], float]:
    """{month: the typical salary then}: the median of the largest payment of twelve months,
    up to that one, or the first twelve. What else comes in a month doesn't count, however
    often, and a raise later on changes nothing before it."""
    largest: dict[tuple[int, int], float] = {}
    for day, amount in paid:
        largest[_month(day)] = max(amount, largest.get(_month(day), 0.0))
    months = sorted(largest)
    return {
        month: median(largest[m] for m in months[max(0, i + 1 - TYPICAL_OF) :][:TYPICAL_OF])
        for i, month in enumerate(months)
    }


@dataclass(slots=True, frozen=True)
class _Paid:
    day: date
    amount: float
    typical: float

    @property
    def off(self) -> float:
        return abs(self.amount - self.typical)


def _apart(paid: Iterable[_Paid], min_gap: int) -> list[_Paid]:
    """Those at least `min_gap` days apart; of two within the gap the one nearer the
    typical amount counts (the later on a tie)."""
    starts: list[_Paid] = []
    for one in sorted(paid, key=lambda p: p.day):
        if starts and (one.day - starts[-1].day).days < min_gap:
            if one.off <= starts[-1].off and (
                len(starts) < 2 or (one.day - starts[-2].day).days >= min_gap
            ):
                starts[-1] = one
            continue
        starts.append(one)
    return starts


def _regular(paid: Iterable[tuple[date, float]]) -> list[_Paid]:
    """The payments of at least `REGULAR_SHARE` of the typical amount."""
    paid = list(paid)
    typical = _typical(paid)
    found = (_Paid(day, amount, typical[_month(day)]) for day, amount in paid)
    return [one for one in found if one.amount >= REGULAR_SHARE * one.typical]


def regular_starts(paid: list[tuple[date, float]], min_gap: int = SALARY_GAP_DAYS) -> list[date]:
    """The days the regular salary of one employer came."""
    return [one.day for one in _apart(_regular(paid), min_gap)]


def _of_employer(transactions: list[Mapping[str, Any]]) -> list[_Paid]:
    """An employer's regular payments, an amount per day. What comes with the salary on one
    day is part of it when that is nearer the typical amount: a second part, not a claim."""
    total = _per_day(transactions)
    largest: dict[date, float] = {}
    for tx in transactions:
        day = date.fromisoformat(tx["d"])
        largest[day] = max(tx["a"], largest.get(day, 0.0))
    typical = _typical(total.items())
    return _regular(
        (day, min(total[day], largest[day], key=lambda amount: abs(amount - typical[_month(day)])))
        for day in total
    )


def _is_side_job(own: list[_Paid], others: Iterable[list[_Paid]]) -> bool:
    """Whether another employer pays more in most of the same months. With one month to go
    by, a first payment far below the salary before it is none either."""
    months = {_month(one.day) for one in own}
    usual = median(one.amount for one in own)
    for other in others:
        same = months & {_month(one.day) for one in other}
        if len(same) > len(months) / 2 and median(one.amount for one in other) > usual:
            return True
        before = [one.amount for one in other if one.day < own[0].day]
        if len(months) == 1 and before and usual < before[-1] * NEW_EMPLOYER_SHARE:
            return True
    return False


def _salaries(transactions: Iterable[Mapping[str, Any]], min_gap: int) -> dict[date, float]:
    """{day: amount} of the regular salaries, `min_gap` days apart. The typical amount is each
    employer's own, so a new one that pays less counts from the first month."""
    by_employer: dict[str, list[Mapping[str, Any]]] = {}
    for tx in transactions:
        by_employer.setdefault(counterparty(tx), []).append(tx)
    regular = [_of_employer(paid) for paid in by_employer.values()]
    found = [
        one
        for i, own in enumerate(regular)
        if not _is_side_job(own, (other for n, other in enumerate(regular) if n != i))
        for one in own
    ]
    return {one.day: one.amount for one in _apart(found, min_gap)}


def main_earner(incomes: Iterable[Income], chosen: str | None = None) -> Income | None:
    """The salary that starts the household's period: the chosen person's, else
    the largest expected one."""
    salaries = [i for i in incomes if i.kind == "salary"]
    if chosen and (picked := next((i for i in salaries if i.person == chosen), None)):
        return picked
    return max(salaries, key=lambda i: i.amount or 0.0, default=None)


def household_period(
    today: date, main: Income | None, fallback_day: int = DEFAULT_RULE.day
) -> Period:
    """From the main earner's last salary to their next one; the day-number period
    (on `fallback_day`) while no salary is known."""
    if main is None or not main.starts:
        start, end = pay_period(today, fallback_day)
        return Period(start, end, from_salary=False)
    return Period(main.starts[-1], main.next_date, late=main.late)


def arrives(income: Income, today: date) -> date:
    """When to count on it: its expected day, or tomorrow when it's late."""
    return max(income.next_date, today + timedelta(days=1))


def upcoming(incomes: Iterable[Income], today: date, until: date) -> list[Income]:
    """Incomes with a known amount expected after today up to `until`, soonest first."""
    found = [i for i in incomes if i.amount and arrives(i, today) <= until]
    return sorted(found, key=lambda i: arrives(i, today))


def allowance_name(tx: Mapping[str, Any]) -> str | None:
    """`zorgtoeslag`, `toeslag` for another Belastingdienst payment, None otherwise."""
    if tx["a"] <= 0 or not matches_any(tx, list(ALLOWANCE_SOURCES)):
        return None
    return next((n.replace(" ", "_") for n in ALLOWANCE_NAMES if matches_any(tx, [n])), "toeslag")


def when_booked(item: Classified) -> Classified:
    """A salary or an allowance without the day it was made, so everything goes by its
    booking date; one made that same day keeps its time. Any other payment as it is."""
    if item.tx.get("made") in (None, item.tx["d"]) or not (
        item.kind == "salary" or allowance_name(item.tx)
    ):
        return item
    return replace(item, tx=as_booked(item.tx))


def detect_allowances(
    received: Iterable[tuple[str, Mapping[str, Any]]],
    today: date,
    is_holiday: HolidayCheck = no_holidays,
    amounts: Mapping[str, str] | None = None,
) -> list[Income]:
    """Recurring Belastingdienst payments in `(owner, transaction)`: at least two,
    about a month apart, the last within two months. `amounts` is per owner which
    amount to expect, `last` (the default) or `median`."""
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for owner, tx in received:
        if (name := allowance_name(tx)) is not None:
            groups.setdefault((owner, name), []).append(tx)
    out = []
    for (owner, name), transactions in sorted(groups.items(), key=lambda group: group[0]):
        paid, regular = _allowance_payments(transactions, MONTHLY_GAP[0])
        days = sorted(paid)
        if not regular or len(days) < 2 or (today - days[-1]).days > STOPPED_AFTER:
            continue
        if not MONTHLY_GAP[0] <= (days[-1] - days[-2]).days <= MONTHLY_GAP[1]:
            continue
        rule = PaydayRule(day=int(median(d.day for d in days[-MEDIAN_OF:])))
        next_date = next_payday_after(days[-1], rule, is_holiday, MONTHLY_GAP[0])
        out.append(
            Income(
                person=owner,
                kind="allowance",
                payday=rule,
                starts=tuple(days),
                last_amount=money(paid[days[-1]]),
                next_date=next_date,
                amount=_next_amount(
                    [paid[d] for d in days if d in regular], (amounts or {}).get(owner, "last")
                ),
                late=next_date < today,
                name=name,
            )
        )
    return out


def find(
    received: Sequence[tuple[IncomeRule, Mapping[str, Mapping[str, Any]]]],
    unmatched: Collection[tuple[str, str, Mapping[str, Any]]],
    today: date,
    is_holiday: HolidayCheck = no_holidays,
    amounts: Mapping[str, str] | None = None,
) -> list[Income]:
    """Every income of the household with the keys of its payments: what the rules find in what
    their bank `received`, and the allowances in what no rule claims: (owner, key, transaction)."""
    out = [
        replace(found, keys=frozenset(payments))
        for (rule, _), payments in zip(received, assign(received))
        if (found := expected(rule, payments.values(), today, is_holiday)) is not None
    ]
    keys: dict[tuple[str, str | None], set[str]] = {}
    for owner, key, tx in unmatched:
        keys.setdefault((owner, allowance_name(tx)), set()).add(key)
    allowances = detect_allowances(
        ((owner, tx) for owner, _, tx in unmatched), today, is_holiday, amounts
    )
    out += [replace(one, keys=frozenset(keys[one.person, one.name])) for one in allowances]
    return out


def household_bounds(
    period: Period, main: Income | None, today: date, fallback_day: int, count: int
) -> list[tuple[date, date]]:
    """The last `count` periods up to `period`, oldest first; the running one ends today."""
    if period.from_salary and main is not None:
        return period_bounds(list(main.starts), today, count)
    return day_number_bounds(today, fallback_day, count)
