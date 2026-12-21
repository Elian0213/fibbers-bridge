"""Fixed costs: debits that come back every month for about the same amount.

Spending is grouped by counterparty (its IBAN, else its cleaned name). A group is
a fixed cost when its last three debits are 26–35 days apart, within 10 % (at
least 2) of their median, and the last is at most 45 days old. It falls due on
the day of the month it was last paid, for the median amount, and is `paid`
when that happened this period, else `open`.

The household corrects what's found with a text option, one edit per line:

    - Streaming service        leave it out
    Landlord = Rent            show it under another name
    + Gym, 5, 30, Person A     add one: name, day, amount and optionally whose

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from statistics import median
from typing import Any

from .classify import matches_any
from .payday import clamped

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


@dataclass(slots=True, frozen=True)
class Debit:
    """One spending transaction, as fixed-cost detection sees it."""

    key: str  # the transaction's namespaced key
    day: date
    amount: float  # positive
    name: str  # the cleaned counterparty name
    group: str  # what ties a counterparty's debits together
    owner: str | None  # whose current account paid it; None for the joint account


@dataclass(slots=True, frozen=True)
class FixedCost:
    name: str
    owner: str | None
    day: int  # of the month
    amount: float
    last_paid: date | None = None
    keys: frozenset[str] = field(default_factory=frozenset)  # the debits that paid it

    def status(self, period_start: date) -> str:
        return "paid" if self.last_paid and self.last_paid >= period_start else "open"

    def due(self, start: date, end: date, today: date) -> list[date]:
        """When it falls due in [start, end], from the first time after it was last
        paid. One that's overdue counts today."""
        if self.last_paid is None:
            day = clamped(today.year, today.month, self.day)
            if day < today:
                day = clamped(today.year, today.month + 1, self.day)
        else:
            day = clamped(self.last_paid.year, self.last_paid.month + 1, self.day)
        out = []
        while day <= end:
            if (when := max(day, today)) >= start:
                out.append(when)
            day = clamped(day.year, day.month + 1, self.day)
        return out

    def as_dict(self, period_start: date) -> dict[str, Any]:
        return {
            "name": self.name,
            "owner": self.owner,
            "day": self.day,
            "amount": round(self.amount, 2),
            "status": self.status(period_start),
        }


def _close(amount: float, typical: float) -> bool:
    return abs(amount - typical) <= max(MIN_TOLERANCE, TOLERANCE * typical)


def detect(debits: Iterable[Debit], today: date) -> list[FixedCost]:
    """The fixed costs in the history, by name."""
    groups: dict[str, list[Debit]] = defaultdict(list)
    for debit in debits:
        groups[debit.group].append(debit)
    found = []
    for items in groups.values():
        items.sort(key=lambda d: d.day)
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
                amount=round(typical, 2),
                last_paid=last.day,
                keys=frozenset(d.key for d in items if _close(d.amount, typical)),
            )
        )
    return sorted(found, key=lambda c: c.name.lower())


# --- the household's edits ----------------------------------------------------------


class EditsError(ValueError):
    """A fixed-cost line that can't be read; the message names the line."""


@dataclass(slots=True, frozen=True)
class Edits:
    ignore: frozenset[str] = frozenset()  # lower-case names
    rename: Mapping[str, str] = field(default_factory=dict)  # lower-case name → new name
    added: tuple[FixedCost, ...] = ()


def parse_edits(text: str) -> Edits:
    ignore: set[str] = set()
    rename: dict[str, str] = {}
    added: list[FixedCost] = []
    for number, raw in enumerate((text or "").splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("-"):
            if not (name := line[1:].strip()):
                raise EditsError(f"line {number}: a name after -")
            ignore.add(name.lower())
        elif line.startswith("+"):
            added.append(_added(line[1:], number))
        elif "=" in line:
            old, _, new = (part.strip() for part in line.partition("="))
            if not old or not new:
                raise EditsError(f"line {number}: expected `name = new name`")
            rename[old.lower()] = new
        else:
            raise EditsError(f"line {number}: start with - or +, or use `name = new name`")
    return Edits(frozenset(ignore), rename, tuple(added))


def _added(text: str, number: int) -> FixedCost:
    parts = [p.strip() for p in text.split(",")]
    try:
        name, day, amount = parts[0], int(parts[1]), float(parts[2])
    except (IndexError, ValueError):
        raise EditsError(f"line {number}: expected `+ name, day, amount, owner`") from None
    if not name or not 1 <= day <= 31 or amount <= 0:
        raise EditsError(f"line {number}: a name, a day from 1 to 31 and an amount above 0")
    return FixedCost(name=name, owner=(parts[3] if len(parts) > 3 else "") or None, day=day, amount=amount)


def apply(costs: Iterable[FixedCost], edits: Edits, debits: Iterable[Debit]) -> list[FixedCost]:
    """Found costs with the edits: left out, renamed, and the added ones, which
    are paid by debits that name them."""
    out = [
        replace(c, name=edits.rename.get(c.name.lower(), c.name))
        for c in costs
        if c.name.lower() not in edits.ignore
    ]
    debits = list(debits)
    for cost in edits.added:
        paid = [
            d for d in debits if matches_any({"shop": d.name, "text": ""}, [cost.name.lower()])
        ]
        out.append(
            replace(
                cost,
                last_paid=max((d.day for d in paid), default=None),
                keys=frozenset(d.key for d in paid),
            )
        )
    return sorted(out, key=lambda c: c.name.lower())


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
            "amount": round(self.amount, 2),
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
    `LATE_GRACE_DAYS` past `today`, it's late."""
    debits = list(debits)
    by_key = {d.key: d for d in debits}
    costs = list(costs)
    claimed = {k for cost in costs for k in cost.keys}
    used: set[str] = set()
    out = []
    for cost in costs:
        paid = sorted((by_key[k] for k in cost.keys if k in by_key), key=lambda d: d.day)
        groups = {d.group for d in paid}
        name = cost.name.lower()
        alike = [
            d
            for d in debits
            if d.key not in claimed
            and (d.group in groups or name in d.name.lower())
            and abs(d.amount - cost.amount) <= CHANGED_AMOUNT * cost.amount
        ]
        for day in expected_days(cost, start - timedelta(days=WINDOW_DAYS), end):
            changed = False
            match = _nearest(paid, day, WINDOW_DAYS, used)
            if match is None:
                match = _nearest(paid, day, WIDE_WINDOW_DAYS, used) or _nearest(
                    alike, day, WIDE_WINDOW_DAYS, used
                )
                changed = match is not None and not _close(match.amount, cost.amount)
            if match is not None:
                used.add(match.key)
                if day < start and match.day < start:
                    continue
                out.append(Due(cost, day, "paid", match.day, match.amount, amount_changed=changed))
            elif today is not None and (late := (today - day).days) > LATE_GRACE_DAYS:
                out.append(Due(cost, day, "late", days_late=late))
            else:
                out.append(Due(cost, day, "open"))
    return sorted(out, key=lambda d: (d.day, d.cost.name.lower()))


def unpaid_total(dues: Iterable[Due], start: date, end: date, today: date) -> float:
    """What's still to pay with its day (an overdue one today) in [start, end]."""
    return round(sum(d.amount for d in dues if d.unpaid and start <= max(d.day, today) <= end), 2)


def summary(dues: Iterable[Due]) -> dict[str, Any]:
    """Counts and totals per status, and `to_keep`: everything not paid yet."""
    out: dict[str, Any] = {s: {"count": 0, "total": 0.0} for s in ("paid", "open", "late")}
    for due in dues:
        out[due.status]["count"] += 1
        out[due.status]["total"] += due.amount
    for bucket in out.values():
        bucket["total"] = round(bucket["total"], 2)
    out["to_keep"] = round(out["open"]["total"] + out["late"]["total"], 2)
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
                "amount": round(cost.amount, 2),
                "status": pick.status if pick else "paid",
                "due_date": pick.day.isoformat() if pick else None,
                "paid_on": pick.paid_on.isoformat() if pick and pick.paid_on else None,
                "days_late": pick.days_late if pick else 0,
                "last_paid": cost.last_paid.isoformat() if cost.last_paid else None,
                "due_month": due_day(cost, cost.last_paid).isoformat()[:7] if cost.last_paid else None,
            }
        )
    return out


def open_total(costs: Iterable[FixedCost], start: date, end: date, today: date) -> float:
    """What the costs still ask in [start, end], stepping on from the last payment."""
    return round(sum(c.amount * len(c.due(start, end, today)) for c in costs), 2)


def per_month(costs: Iterable[FixedCost]) -> float:
    return round(sum(c.amount for c in costs), 2)
