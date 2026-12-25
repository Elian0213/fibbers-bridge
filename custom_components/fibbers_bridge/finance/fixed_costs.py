"""Fixed costs: debits that come back every month for about the same amount.

Spending is grouped by counterparty (its IBAN, else its cleaned name) into a series
per account it takes money from; one that goes on from another account stays the
same series. A series is a fixed cost when its last three debits are 26–35 days apart, within 10 % (at
least 2) of their median, and the last is at most 45 days old. It falls due on
the day of the month it was last paid, for the median amount.

The household corrects what's found with `Edits`: leave one out, rename it, or add
one. `schedule` lists every payment expected in a pay period and how it stands.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from statistics import median
from typing import Any

from .kinds import money
from .payday import clamped
from .rules import BANK_FEES_CATEGORY, HOUSING_CATEGORY, matches_any

OCCURRENCES = 3  # debits it takes to call a counterparty a fixed cost
MIN_GAP_DAYS, MAX_GAP_DAYS = 26, 35
STALE_DAYS = 45  # no debit this long: it stopped
TOLERANCE = 0.10
MIN_TOLERANCE = 2.0
WINDOW_DAYS = 10  # a debit this close to the expected day pays it
# Before calling a payment late: a debit of the same counterparty this close, for
# an amount that changed by up to this share, pays it too.
WIDE_WINDOW_DAYS = 20
CHANGED_AMOUNT = 0.30
LATE_GRACE_DAYS = 3  # past the expected day before it's late
# Bills a person sees as one, by the category they are paid in.
GROUPS = {HOUSING_CATEGORY: "rent", BANK_FEES_CATEGORY: "bank_fees"}


@dataclass(slots=True, frozen=True)
class Debit:
    """One spending transaction, as fixed-cost detection sees it."""

    key: str  # the transaction's namespaced key
    day: date
    amount: float  # positive
    name: str  # the cleaned counterparty name
    group: str  # what ties a counterparty's debits together
    owner: str | None  # whose current account paid it; None for the joint account
    account: str = ""  # the account it was paid from


@dataclass(slots=True, frozen=True)
class FixedCost:
    name: str
    owner: str | None
    day: int  # of the month
    amount: float
    last_paid: date | None = None
    keys: frozenset[str] = field(default_factory=frozenset)  # the debits that paid it
    match: str = ""  # an added cost: the counterparty it's paid to, when that isn't its name
    # The account that paid it last. Not in the repr: the kept day budgets go by that of the added costs.
    account: str | None = field(default=None, repr=False)


def _close(amount: float, typical: float) -> bool:
    return abs(amount - typical) <= max(MIN_TOLERANCE, TOLERANCE * typical)


def _series(debits: list[Debit]) -> list[list[Debit]]:
    """One counterparty's debits, a series per account. An account's first debit
    continues the series of another when that one stopped a month before for about
    the same amount: the bill moved."""
    debits = sorted(debits, key=lambda d: d.day)
    series: list[list[Debit]] = []
    current: dict[str, list[Debit]] = {}  # per account, the series whose last debit it paid

    def stopped(last: Debit) -> bool:
        return not any(
            d.account == last.account and 0 < (d.day - last.day).days <= MAX_GAP_DAYS
            for d in debits
        )

    def off_day(last: Debit, day: date) -> int:
        return abs((clamped(last.day.year, last.day.month + 1, last.day.day) - day).days)

    for debit in debits:
        own = current.get(debit.account)
        if own is None:
            moved = [
                s
                for s in series
                if MIN_GAP_DAYS <= (debit.day - s[-1].day).days <= MAX_GAP_DAYS
                and _close(debit.amount, s[-1].amount)
                and stopped(s[-1])
            ]
            own = min(moved, key=lambda s: off_day(s[-1], debit.day), default=None)
        if own is None:
            own = []
            series.append(own)
        elif own[-1].account != debit.account:
            del current[own[-1].account]
        own.append(debit)
        current[debit.account] = own
    return series


def detect(debits: Iterable[Debit], today: date) -> list[FixedCost]:
    """The fixed costs in the history, by name."""
    groups: dict[str, list[Debit]] = defaultdict(list)
    for debit in debits:
        groups[debit.group].append(debit)
    found = []
    for items in (one for group in groups.values() for one in _series(group)):
        recent = items[-OCCURRENCES:]
        if len(recent) < OCCURRENCES or (today - recent[-1].day).days > STALE_DAYS:
            continue
        gaps = [(b.day - a.day).days for a, b in zip(recent, recent[1:])]
        typical = median(d.amount for d in recent)
        if not all(MIN_GAP_DAYS <= g <= MAX_GAP_DAYS for g in gaps):
            continue
        if not all(_close(d.amount, typical) for d in recent):
            continue
        last = recent[-1]
        found.append(
            FixedCost(
                name=last.name,
                owner=last.owner,
                day=last.day.day,
                amount=money(typical),
                last_paid=last.day,
                keys=frozenset(d.key for d in items if _close(d.amount, typical)),
                account=last.account or None,
            )
        )
    return sorted(found, key=lambda c: (c.name.lower(), c.day))


# --- the household's edits ----------------------------------------------------------


@dataclass(slots=True, frozen=True)
class Edits:
    ignore: frozenset[str] = frozenset()  # lower-case names
    rename: Mapping[str, str] = field(default_factory=dict)  # lower-case name → new name
    added: tuple[FixedCost, ...] = ()


Named = Mapping[str, frozenset[str]]


def named(edits: Edits, names: Iterable[str]) -> Named:
    """{what an added cost is found as: the counterparty names that carry it}. The same
    for every day that is worked out, so do it once."""
    texts = {text for cost in edits.added for text in (cost.match, cost.name) if text}
    names = set(names)
    return {
        text: frozenset(
            name for name in names if matches_any({"shop": name, "text": ""}, (text.lower(),))
        )
        for text in texts
    }


def _paid_by(cost: FixedCost, named: Named, by_name: Mapping[str, list[Debit]]) -> list[Debit]:
    """The debits an added cost is found as, else the ones that carry its name."""
    for text in (cost.match, cost.name):
        if found := [d for name in named.get(text, ()) for d in by_name.get(name, ())]:
            return found
    return []


def _last_payer(cost: FixedCost, paid: list[Debit], pays: Mapping[str, FixedCost]) -> str | None:
    """The account that paid an added cost last. With `pays`, {debit key: the cost it paid}, it's
    the last of the cost's own payments, when its owner paid it before: a payment of somebody
    else's cost at the same company says nothing about this one. Otherwise several costs can be
    found as the same debits (a bank's fee per account): of the last month's, the one that fits
    it best."""
    if not paid:
        return None
    own = [d for d in paid if cost.owner is not None and d.owner == cost.owner]
    if own:
        its = [d for d in paid if pays.get(d.key) is cost]
        return max(its or own, key=lambda d: (d.day, -abs(d.amount - cost.amount))).account or None
    newest = max(d.day for d in paid)
    last = min(
        (d for d in paid if (newest - d.day).days < MIN_GAP_DAYS),
        key=lambda d: (abs(d.amount - cost.amount), d.owner != cost.owner, newest - d.day),
    )
    return last.account or None


def apply(
    costs: Iterable[FixedCost],
    edits: Edits,
    debits: Iterable[Debit],
    found_as: Named | None = None,
    *,
    today: date,
) -> list[FixedCost]:
    """Found costs with the edits: left out, renamed, and the added ones, which
    are paid by the debits they're found as, from any account, and replace the costs
    those debits were found as. `found_as` is `named` when that is known already, `today` the
    day it's worked out for."""
    by_name: dict[str, list[Debit]] = defaultdict(list)
    for debit in debits:
        by_name[debit.name].append(debit)
    found_as = named(edits, by_name) if found_as is None else found_as
    paid_by = [_paid_by(cost, found_as, by_name) for cost in edits.added]
    added = [
        replace(
            cost,
            last_paid=max((d.day for d in paid), default=None),
            keys=frozenset(d.key for d in paid),
        )
        for cost, paid in zip(edits.added, paid_by)
    ]
    owned = {id(cost): paid for cost, paid in zip(added, paid_by) if paid}
    pays: dict[str, FixedCost] = {}
    if any(cost.owner is not None for cost in added):
        for group in _sharing([(cost, paid) for cost, paid in zip(added, paid_by) if paid]):
            days = [d.day for _, paid in group for d in paid]
            links = _link(group, min(days), today + timedelta(days=WIDE_WINDOW_DAYS))
            pays |= {debit.key: cost for (cost, _), debit in links}
    added = [
        replace(cost, account=_last_payer(cost, owned.get(id(cost), []), pays)) for cost in added
    ]
    claimed = {key for cost in added for key in cost.keys}
    found = [
        replace(c, name=edits.rename.get(c.name.lower(), c.name))
        for c in costs
        if c.name.lower() not in edits.ignore and not c.keys & claimed
    ]
    return sorted([*found, *added], key=lambda c: (c.name.lower(), c.day))


def groups(
    costs: Iterable[FixedCost], categories: Mapping[str, str | None]
) -> dict[FixedCost, str]:
    """The costs that belong together, with their group; `categories` is per payment key."""
    out = {}
    for cost in costs:
        paid_in = {categories.get(key) for key in cost.keys}
        if group := next(
            (group for category, group in GROUPS.items() if category in paid_in), None
        ):
            out[cost] = group
    return out


# --- one list for the period -------------------------------------------------------


@dataclass(slots=True, frozen=True)
class Due:
    """One expected payment of a fixed cost in the period, and how it stands."""

    cost: FixedCost
    day: date  # expected
    status: str  # paid | open | late
    paid_on: date | None = None
    paid_amount: float | None = None
    days_late: int = 0
    amount_changed: bool = False
    paid_key: str | None = None  # the payment that paid it
    covered: float = 0.0  # of the amount: ready in the account set aside for it

    @property
    def unpaid(self) -> bool:
        return self.status != "paid"

    @property
    def amount(self) -> float:
        return self.cost.amount if self.paid_amount is None else self.paid_amount

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.cost.name,
            "owner": self.cost.owner,
            "due_date": self.day.isoformat(),
            "amount": money(self.amount),
            "status": self.status,
            "paid_on": self.paid_on.isoformat() if self.paid_on else None,
            "days_late": self.days_late,
            "amount_changed": self.amount_changed,
            "due_month": self.day.isoformat()[:7],
        }


def due_day(cost: FixedCost, paid: date) -> date:
    """The expected day a payment on `paid` was for: the nearest in its month or
    the months around it."""
    around = [clamped(paid.year, paid.month + offset, cost.day) for offset in (-1, 0, 1)]
    return min(around, key=lambda day: (abs((day - paid).days), day))


def due_months(costs: Iterable[FixedCost], debits: Iterable[Debit]) -> dict[str, str]:
    """{debit key: `YYYY-MM`}: the month each fixed-cost payment was for. A rent
    paid on the 30th for the 1st belongs to the next month."""
    by_key = {d.key: d for d in debits}
    return {
        key: due_day(cost, by_key[key].day).isoformat()[:7]
        for cost in costs
        for key in cost.keys
        if key in by_key
    }


def expected_days(cost: FixedCost, start: date, end: date) -> list[date]:
    out = []
    year, month = start.year, start.month
    while (day := clamped(year, month, cost.day)) <= end:
        if day >= start:
            out.append(day)
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


def _nearest(candidates: Iterable[Debit], day: date, window: int, used: set[str]) -> Debit | None:
    near = [d for d in candidates if d.key not in used and abs((d.day - day).days) <= window]
    return min(near, key=lambda d: (abs((d.day - day).days), d.day), default=None)


# A cost with the debits that can pay it.
Payable = tuple[FixedCost, list[Debit]]
# A cost, the debits that paid it, and others that look like it.
Candidates = tuple[FixedCost, list[Debit], list[Debit]]
Link = tuple[tuple[FixedCost, date], Debit]  # ((the cost, its expected day), what pays that)


def _sharing(costs: Iterable[Payable]) -> list[list[Payable]]:
    """The costs in groups that have debits in common, one on its own as a group of one."""
    groups: list[tuple[set[str], list[Payable]]] = []
    for cost, debits in costs:
        keys, group = {d.key for d in debits}, [(cost, debits)]
        for other in [one for one in groups if one[0] & keys]:
            groups.remove(other)
            keys |= other[0]
            group = [*other[1], *group]
        groups.append((keys, group))
    return [group for _, group in groups]


def _people(group: list[Payable]) -> bool:
    """Whether the owners matter: more than one cost or person, at least one cost with an owner."""
    owners = {cost.owner for cost, _ in group}
    return owners != {None} and (
        len(group) > 1 or any(d.owner not in owners for _, debits in group for d in debits)
    )


def _link(
    group: list[Payable], start: date, end: date, belongs: Mapping[str, FixedCost] | None = None
) -> list[Link]:
    """Which debit pays which expected payment in [start, end] when people pay the same company.

    First every cost takes its owner's own, one without an owner the joint account's. What is
    left can pay one that is still open, from any account; not when it `belongs` to another cost,
    and from somebody with a cost there only for about its amount. Of those for the same month
    the closest amount goes first, then the closest day. A debit pays once."""
    owners = {cost.owner for cost, _ in group if cost.owner is not None}
    slots = [
        (cost, day, debits) for cost, debits in group for day in expected_days(cost, start, end)
    ]
    links: list[Link] = []
    used: set[str] = set()
    done: set[tuple[int, date]] = set()

    def can(cost: FixedCost, debit: Debit) -> bool:
        if debit.owner == cost.owner:
            return True
        if belongs is not None and belongs.get(debit.key, cost) is not cost:
            return False
        return (
            cost.owner is None
            or debit.owner not in owners
            or abs(debit.amount - cost.amount) <= CHANGED_AMOUNT * cost.amount
        )

    def take(own: bool) -> None:
        pairs = [
            (
                due_day(cost, debit.day) != day,
                money(abs(debit.amount - cost.amount)),
                abs((debit.day - day).days),
                day,
                debit.day,
                debit.key,
                n,
            )
            for n, (cost, day, debits) in enumerate(slots)
            for debit in debits
            if abs((debit.day - day).days) <= WIDE_WINDOW_DAYS
            and (debit.owner == cost.owner if own else can(cost, debit))
        ]
        by_key = {debit.key: debit for _, _, debits in slots for debit in debits}
        for *_, key, n in sorted(pairs):
            cost, day, _ = slots[n]
            if key not in used and (id(cost), day) not in done:
                used.add(key)
                done.add((id(cost), day))
                links.append(((cost, day), by_key[key]))

    take(own=True)
    take(own=False)
    return links


def _can_pay(
    costs: Iterable[FixedCost], debits: Iterable[Debit], first: date, last: date
) -> list[Candidates]:
    """Per cost the debits that paid it, and the ones in [first, last] of no cost that look like
    it: the same counterparty, for an amount up to `CHANGED_AMOUNT` off."""
    costs, by_key = list(costs), {d.key: d for d in debits}
    claimed = {k for cost in costs for k in cost.keys}
    unclaimed = [d for d in by_key.values() if first <= d.day <= last and d.key not in claimed]
    out = []
    for cost in costs:
        # Of two on one day the closest amount goes first, not whichever the set has first.
        paid = sorted(
            (by_key[k] for k in cost.keys if k in by_key),
            key=lambda d: (d.day, money(abs(d.amount - cost.amount)), d.key),
        )
        groups = {d.group for d in paid}
        name = (cost.match or cost.name).lower()
        alike = [
            d
            for d in unclaimed
            if (d.group in groups or name in d.name.lower())
            and abs(d.amount - cost.amount) <= CHANGED_AMOUNT * cost.amount
        ]
        out.append((cost, paid, alike))
    return out


def _link_people(
    can_pay: Iterable[Candidates], first: date, last: date, begin: date, end: date
) -> tuple[dict[tuple[int, date], Debit], set[int]]:
    """Where people have a cost at the same company: {(the cost's id, its expected day): what
    pays that}, and the ids of those costs."""
    linked: dict[tuple[int, date], Debit] = {}
    together: set[int] = set()
    payable = [
        (cost, [d for d in (*paid, *alike) if first <= d.day <= last])
        for cost, paid, alike in can_pay
    ]
    for group in filter(_people, _sharing(payable)):
        # A payment near the period can be for a day just outside it.
        wider = _link(
            group, begin - timedelta(days=MAX_GAP_DAYS), end + timedelta(days=WIDE_WINDOW_DAYS)
        )
        belongs = {debit.key: cost for (cost, _), debit in wider}
        links = _link(group, begin, end, belongs)
        linked |= {(id(cost), day): debit for (cost, day), debit in links}
        together |= {id(cost) for cost, _ in group}
    return linked, together


def _paid(cost: FixedCost, day: date, debit: Debit, paid: list[Debit]) -> Due:
    """`debit` pays it. One that paid it before, close to the day, is never a changed amount."""
    near = debit in paid and abs((debit.day - day).days) <= WINDOW_DAYS
    return Due(
        cost,
        day,
        "paid",
        debit.day,
        debit.amount,
        amount_changed=not near and not _close(debit.amount, cost.amount),
        paid_key=debit.key,
    )


def _overdue(cost: FixedCost, day: date, today: date) -> Due:
    late = (today - day).days
    if late > LATE_GRACE_DAYS:
        return Due(cost, day, "late", days_late=late)
    return Due(cost, day, "open")


def schedule(
    costs: Iterable[FixedCost],
    debits: Iterable[Debit],
    start: date,
    end: date,
    today: date | None = None,
) -> list[Due]:
    """Every expected payment in the period [start, end], paid by the nearest of
    the cost's debits within `WINDOW_DAYS`. One expected just before the period
    belongs to it while it isn't paid, or when it was paid inside the period.

    Unpaid, it may still be paid by the same counterparty within
    `WIDE_WINDOW_DAYS` for an amount up to `CHANGED_AMOUNT` off; else, more than
    `LATE_GRACE_DAYS` past `today`, it's late. A cost is overdue once, however many
    months it wasn't paid.

    When people have a cost at the same company, `_link` says whose payment pays which."""
    begin = start - timedelta(days=WINDOW_DAYS)
    first, last = (
        begin - timedelta(days=WIDE_WINDOW_DAYS),
        end + timedelta(days=WIDE_WINDOW_DAYS),
    )
    can_pay = _can_pay(costs, debits, first, last)
    linked, together = _link_people(can_pay, first, last, begin, end)
    used: set[str] = set()
    out = []
    for cost, paid, alike in can_pay:
        overdue: Due | None = None
        for day in expected_days(cost, begin, end):
            if id(cost) in together:
                match = linked.get((id(cost), day))
            else:
                match = (
                    _nearest(paid, day, WINDOW_DAYS, used)
                    or _nearest(paid, day, WIDE_WINDOW_DAYS, used)
                    or _nearest(alike, day, WIDE_WINDOW_DAYS, used)
                )
            if match is not None:
                used.add(match.key)
                if day >= start or match.day >= start:
                    out.append(_paid(cost, day, match, paid))
            elif today is not None and day < today:
                overdue = _overdue(cost, day, today)
            else:
                out.append(Due(cost, day, "open"))
        if overdue is not None:
            out.append(overdue)
    return sorted(out, key=lambda d: (d.day, d.cost.name.lower()))


def unpaid_total(dues: Iterable[Due], start: date, end: date, today: date) -> float:
    """What's still to pay with its day (an overdue one today) in [start, end]."""
    return money(sum(d.amount for d in dues if d.unpaid and start <= max(d.day, today) <= end))


def covered_total(dues: Iterable[Due], start: date, end: date, today: date) -> float:
    """What of `unpaid_total` is ready in the account set aside for it."""
    return money(sum(d.covered for d in dues if d.unpaid and start <= max(d.day, today) <= end))


def summary(dues: Iterable[Due]) -> dict[str, Any]:
    """Counts and totals per status, and `to_keep`: everything not paid yet."""
    out: dict[str, Any] = {s: {"count": 0, "total": 0.0} for s in ("paid", "open", "late")}
    for due in dues:
        out[due.status]["count"] += 1
        out[due.status]["total"] += due.amount
    for bucket in out.values():
        bucket["total"] = money(bucket["total"])
    out["to_keep"] = money(out["open"]["total"] + out["late"]["total"])
    return out


def rows(costs: Iterable[FixedCost], dues: Iterable[Due]) -> list[dict[str, Any]]:
    """The attribute: one row per cost. Its status is its first unpaid payment's,
    else its last paid one's; costs with nothing due this period are paid."""
    by_cost: dict[int, list[Due]] = {}
    for due in dues:
        by_cost.setdefault(id(due.cost), []).append(due)
    out = []
    for cost in costs:
        found = by_cost.get(id(cost), [])
        pick = next((d for d in found if d.unpaid), found[-1] if found else None)
        out.append(
            {
                "name": cost.name,
                "owner": cost.owner,
                "day": cost.day,
                "amount": money(cost.amount),
                "status": pick.status if pick else "paid",
                "due_date": pick.day.isoformat() if pick else None,
                "paid_on": pick.paid_on.isoformat() if pick and pick.paid_on else None,
                "days_late": pick.days_late if pick else 0,
                "last_paid": cost.last_paid.isoformat() if cost.last_paid else None,
                "due_month": due_day(cost, cost.last_paid).isoformat()[:7]
                if cost.last_paid
                else None,
            }
        )
    return out


def per_month(costs: Iterable[FixedCost]) -> float:
    return money(sum(c.amount for c in costs))
