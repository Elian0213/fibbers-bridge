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
from datetime import date
from statistics import median
from typing import Any

from .banklogic import matches_any
from .payday import clamped

OCCURRENCES = 3  # debits it takes to call a counterparty a fixed cost
MIN_GAP_DAYS, MAX_GAP_DAYS = 26, 35
STALE_DAYS = 45  # no debit this long: it stopped
TOLERANCE = 0.10
MIN_TOLERANCE = 2.0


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


def open_total(costs: Iterable[FixedCost], start: date, end: date, today: date) -> float:
    """What the costs still ask in [start, end]."""
    return round(sum(c.amount * len(c.due(start, end, today)) for c in costs), 2)


def per_month(costs: Iterable[FixedCost]) -> float:
    return round(sum(c.amount for c in costs), 2)
