"""What is paid but not booked yet, from the balance.

The bank takes a card payment off the balance at once and lists it a day later. The balance
minus every listed payment is a fixed number, only lower by what isn't listed yet. That
number is found in hindsight: a payment that comes in corrects the reads after it was made,
and once everything is in they agree. In doubt there is no amount, and nothing changes.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from .kinds import money

KEEP_DAYS = 14  # how long a read counts for the fixed number
SEEN_DAYS = 3  # on how many days that are over it has to come out the same
KNOWN_DAYS = (
    21  # the payments remembered to see what a read brought: more than KEEP_DAYS and a late booking
)
STUCK_DAYS = 7  # a payment that isn't booked by then is something else
FIRST_READ_BY = time(
    12
)  # what a first read before this finds gone was mostly spent the evening before
MIRROR_DAYS = 3  # both sides of a transfer are in within these

State = dict[str, Any]  # one account's, as stored
Listed = tuple[Mapping[str, Any], float]  # (a payment, its amount or what that changed by)


@dataclass(slots=True, frozen=True)
class Lot:
    """Money that left the balance between two reads."""

    amount: float
    day: date | None  # it counts on; None when the reads can't say


@dataclass(slots=True, frozen=True)
class Open:
    """One account: what isn't booked yet."""

    lots: tuple[Lot, ...] = ()
    pending: tuple[float, ...] = ()  # the payments the bank does list as pending
    above: float = 0.0  # or money that is in the balance and not listed yet

    @property
    def total(self) -> float:
        return money(sum(lot.amount for lot in self.lots))


@dataclass(slots=True, frozen=True)
class Spending:
    """The household's: what counts as spent, per account."""

    lots: Mapping[str, tuple[Lot, ...]] = field(default_factory=dict)
    held: float = 0.0  # off the balance for a bill or savings the plan still counts as to come
    known: bool = False  # whether any account's is
    taken: tuple[tuple[str, float], ...] = ()  # what `held` adds up: (account, amount)
    arrived: tuple[
        tuple[str, float], ...
    ] = ()  # left one own account and is in the balance of this one
    aside: float = 0.0  # left for the account set aside for fixed costs

    def on(self, day: date | None) -> float:
        return money(
            sum(lot.amount for lots in self.lots.values() for lot in lots if lot.day == day)
        )

    def days(self) -> dict[date, float]:
        return {lot.day: self.on(lot.day) for lots in self.lots.values() for lot in lots if lot.day}

    @property
    def total(self) -> float:
        return money(sum(lot.amount for lots in self.lots.values() for lot in lots))


def _made_by(tx: Mapping[str, Any], moment: datetime) -> bool | None:
    """Whether it was made before `moment` (local time); None: that day, no time known."""
    day = tx.get("made") or tx["d"]
    if day != (today := moment.date().isoformat()):
        return day < today
    at = tx.get("t")
    return None if at is None else time.fromisoformat(at) <= moment.time()


def _take(lots: list[dict[str, Any]], amount: float, made: Mapping[str, Any] | None = None) -> None:
    """Take `amount` out of the lots: the one of that amount, else from the read that first
    could see it on."""

    def rank(lot: dict[str, Any]) -> tuple[bool, bool, str]:
        seen = made is None or _made_by(made, datetime.fromisoformat(lot["seen"])) is not False
        return not (seen and lot["amount"] == amount), not seen, lot["seen"]

    for lot in sorted(lots, key=rank):
        part = min(lot["amount"], amount)
        lot["amount"], amount = money(lot["amount"] - part), money(amount - part)
    lots[:] = [lot for lot in lots if lot["amount"] > 0]


def _fixed(reads: Iterable[Mapping[str, Any]], today: str) -> float | None:
    """The number most reads agree on, on enough days."""
    found = [(read["gap"], read["at"][:10]) for read in reads]
    if not found:
        return None
    ((gap, count),) = Counter(gap for gap, _ in found).most_common(1)
    days = {day for other, day in found if other == gap and day < today}
    return gap if len(days) >= SEEN_DAYS and 2 * count > len(found) else None


def _day(last: datetime, now: datetime) -> date | None:
    """The day of what left the balance between two reads."""
    if last.date() == now.date():
        return now.date()
    yesterday = now.date() - timedelta(days=1)
    return yesterday if last.date() == yesterday and now.time() < FIRST_READ_BY else None


def _listed(
    state: Mapping[str, Any],
    rows: Mapping[str, Mapping[str, Any]],
    known: Mapping[str, float],
    total: float,
) -> tuple[list[Listed], float]:
    """What the bank listed since the last read, and what older history added to the total: that
    was there at every read."""
    if (before := state["rows"]) is None:
        return [], 0.0
    came = [
        (rows[key], money(a - before.get(key, 0)))
        for key, a in known.items()
        if a != before.get(key)
    ]
    gone = sum(a for key, a in before.items() if key not in rows)
    return came, money(total - state["total"] - sum(a for _, a in came) + gone)


def _corrected(
    reads: Iterable[Mapping[str, Any]], came: Iterable[Listed], shift: float
) -> list[dict[str, Any]]:
    """The reads as they'd be with what came in since. One goes when it isn't known whether a
    payment was made before it."""
    out = []
    for read in reads:
        made = [(_made_by(tx, datetime.fromisoformat(read["at"])), a) for tx, a in came]
        if all(earlier is not None for earlier, _ in made):
            gap = money(read["gap"] - shift - sum(a for earlier, a in made if earlier))
            out.append({**read, "gap": gap})
    return out


def _take_booked(lots: list[dict[str, Any]], came: Iterable[Listed], last: datetime | None) -> None:
    """Take what is listed now out of the lots, when it was gone at the last read already."""
    for tx, amount in came:
        by_then = last is not None and _made_by(tx, last)
        if amount < 0 and (
            by_then or (by_then is None and any(lot["amount"] == -amount for lot in lots))
        ):
            _take(lots, -amount, tx)


def _compare(
    reads: list[dict[str, Any]], gap: float | None, now: datetime, income: bool
) -> tuple[list[dict[str, Any]], float | None, float | None]:
    """The reads with this one, the fixed number, and how far the balance is under it: None when
    that isn't known. `income`: money came in today."""
    today = now.date().isoformat()
    fixed = _fixed(reads, today)
    left = None if gap is None or fixed is None else money(fixed - gap)
    if gap is None or (left and left > 0 and income):
        return reads, fixed, None  # the balance can be from just before that money came in
    reads = [*reads, {"at": now.isoformat(), "gap": gap}]
    if (again := _fixed(reads, today)) != fixed:
        fixed, left = again, None if again is None else money(again - gap)
    return reads, fixed, left


def _bring_to(
    lots: list[dict[str, Any]], left: float, last: datetime | None, now: datetime
) -> None:
    """Make the lots add up to `left`: a new one for what is gone since the last read."""
    new = money(left - sum(lot["amount"] for lot in lots))
    if new > 0:
        day = _day(last, now) if last else None
        lots.append({"amount": new, "day": day and day.isoformat(), "seen": now.isoformat()})
    elif new < 0:
        _take(lots, -new)


def after_read(
    state: Mapping[str, Any] | None,
    rows: Mapping[str, Mapping[str, Any]],
    balance: float | None,
    kind: str | None,
    now: datetime,
    *,
    whole: bool = True,
) -> State:
    """An account's state after a read at `now` (local time): `rows` every payment stored,
    `balance` with its type, `whole` whether the bank gave the whole list."""
    if not state or state["kind"] != kind:
        state = {"kind": kind, "reads": [], "lots": [], "fixed": None, "last": None, "rows": None}
    today, total = now.date().isoformat(), money(sum(tx["a"] for tx in rows.values()))
    recent = (now.date() - timedelta(days=KNOWN_DAYS)).isoformat()
    known = {key: tx["a"] for key, tx in rows.items() if tx["d"] >= recent}
    came, shift = _listed(state, rows, known, total)
    last = datetime.fromisoformat(state["last"]) if state["last"] else None
    lots = [dict(lot) for lot in state["lots"]]
    _take_booked(lots, came, last)

    oldest = (now - timedelta(days=KEEP_DAYS)).date().isoformat()
    reads = [r for r in _corrected(state["reads"], came, shift) if r["at"][:10] >= oldest]
    # A balance of 0 for a few minutes was seen when the bank was in trouble.
    gap = money(balance - total) if whole and balance else None
    income = any(amount > 0 and tx["d"] == today for tx, amount in came)
    reads, fixed, left = _compare(reads, gap, now, income)
    if fixed is None or state["fixed"] is None or fixed != money(state["fixed"] - shift):
        lots, last = [], None
    out: State = {"kind": kind, "rows": known, "total": total, "above": 0.0, "last": None}
    if left is not None and left < 0:
        out["above"] = -left
    elif left is not None:
        out["last"] = now.isoformat()
        _bring_to(lots, left, last, now)
    return {**out, "reads": reads, "fixed": fixed, "lots": lots}


def still_open(
    state: Mapping[str, Any] | None, pending: Iterable[float], today: date
) -> Open | None:
    """What the last read left unbooked; None when that isn't known."""
    if not state or state["fixed"] is None:
        return None
    if state["above"]:
        return Open(above=state["above"])
    stuck = (today - timedelta(days=STUCK_DAYS)).isoformat()
    if state["last"] is None or any(lot["seen"][:10] < stuck for lot in state["lots"]):
        return None
    lots = tuple(
        Lot(lot["amount"], date.fromisoformat(lot["day"]) if lot["day"] else None)
        for lot in state["lots"]
    )
    return Open(lots, tuple(pending))


def _without(lots: tuple[Lot, ...], amount: float) -> tuple[Lot, ...]:
    """The lots without `amount`: the one of that amount, else from the newest on."""
    exact = next((lot for lot in lots if lot.amount == amount), None)
    if exact is not None:
        at = lots.index(exact)
        return lots[:at] + lots[at + 1 :]
    left = []
    for lot in reversed(lots):
        part = min(lot.amount, amount)
        amount = money(amount - part)
        if lot.amount > part:
            left.append(Lot(money(lot.amount - part), lot.day))
    return tuple(reversed(left))


Expected = tuple[
    str | None, float
]  # (the account it leaves, None when that isn't known; the amount)


def _held(
    open_: Mapping[str, Open],
    lots: Mapping[str, tuple[Lot, ...]],
    expected: Iterable[Expected],
    own_first: bool,
) -> tuple[dict[str, tuple[Lot, ...]], tuple[tuple[str, float], ...]]:
    """The lots without what was taken for `expected`, and what that was, as (account, amount)."""
    left, taken = dict(lots), []
    for account, amount in expected:
        for key in sorted(left, key=lambda key: own_first and key != account):
            found = left[key]
            listed = amount in open_[key].pending and sum(lot.amount for lot in found) >= amount
            if listed or any(lot.amount == amount for lot in found):
                left[key] = _without(found, amount)
                taken.append((key, amount))
                break
    return left, tuple(taken)


def spending(
    accounts: Mapping[str, Open | None],
    transfers: Iterable[tuple[str, float]],
    expected: Iterable[Expected],
    aside: tuple[float, Sequence[float]] = (0.0, ()),
) -> Spending:
    """What the household spent of it. `transfers`: (account, amount) that came in at another
    own account and isn't listed on this one yet. `expected`: the bills and savings due about
    now; the plan still has those as to come, so what was taken for them is held. When more
    accounts have the amount it's from its own, as long as that doesn't change what is held.
    `aside`: how much the account set aside for fixed costs still misses, and the amounts that can
    be going there; exactly one of those isn't spent."""
    open_ = {key: one for key, one in accounts.items() if one is not None and not one.above}
    lots = {key: one.lots for key, one in open_.items()}
    for key, amount in transfers:
        if key in lots and sum(lot.amount for lot in lots[key]) >= amount:
            lots[key] = _without(lots[key], amount)
    arrived = []
    for to, one in accounts.items():
        if one is not None and one.above:
            for key, found in lots.items():
                if any(lot.amount == one.above for lot in found):
                    lots[key] = _without(found, one.above)
                    arrived.append((to, one.above))
                    break
    expected = list(expected)
    in_order, own = _held(open_, lots, expected, False), _held(open_, lots, expected, True)

    def total(taken: tuple[tuple[str, float], ...]) -> float:
        return money(sum(amount for _, amount in taken))

    lots, taken = own if total(own[1]) == total(in_order[1]) else in_order
    room, amounts = aside
    gone = 0.0
    for amount in amounts:
        at = next(
            (key for key, found in lots.items() if any(lot.amount == amount for lot in found)), None
        )
        if at is not None and money(gone + amount) <= room:
            lots[at], gone = _without(lots[at], amount), money(gone + amount)
    return Spending(
        {key: found for key, found in lots.items() if found},
        total(taken),
        bool(open_),
        taken,
        tuple(arrived),
        gone,
    )
