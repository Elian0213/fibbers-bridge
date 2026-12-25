"""Everything on the current accounts in three flows: in, out and moved between accounts.

Each payment is in one of them, by the same rules and on the same day as the spending table:
`out` is its total and `in` its income plus what was paid back. The rest is `moved`.

A move between two of the accounts is listed on both. It's one entry, on the day the money
left, so its two sides are looked for before a period is picked. A bank can book them
`MIRROR_DAYS` apart. No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
import re
from typing import Any

from .classify import Classified
from .dates import made_day, made_on
from .kinds import INCOME_KINDS, SAVINGS_CATEGORY, SPEND_KINDS, money
from .merchants import SAVINGS_RE, savings_key, savings_number
from .questions import Question
from .transactions import Names
from .unbooked import MIRROR_DAYS

FLOWS = ("in", "out", "moved")
SMALL = 5.0  # moves below this on one day, between the same accounts, are one entry

Listed = tuple[str, Classified]  # (the account it's on, the payment)


@dataclass(slots=True, frozen=True)
class Entry:
    flow: str
    day: str  # ISO
    amount: float  # signed as on the account; of a move what was moved
    listed: tuple[Listed, ...]  # of a move the side the money left first
    more: tuple[Entry, ...] = ()  # the other small moves of that day


def flow_of(item: Classified) -> str:
    if item.category == SAVINGS_CATEGORY:
        return "moved"
    if item.kind in SPEND_KINDS:
        return "out"
    return "in" if item.kind in INCOME_KINDS or item.kind == "reimbursement" else "moved"


def _other(item: Classified, accounts: Mapping[str, str], pattern: re.Pattern[str]) -> str | None:
    """The account on the other side, when the payment says which."""
    if number := savings_number(item.tx, pattern):
        return savings_key(number)
    iban = item.tx.get("iban")
    return accounts.get(iban, iban) if iban else None


def _pairs(
    left: list[Listed], arrived: list[Listed], other: Callable[[Classified], str | None]
) -> dict[str, Listed]:
    """{key of what left an account: the same money arriving on another}, the oldest first.
    Two that name each other go before one where only one side does."""
    waiting: dict[float, list[Listed]] = defaultdict(list)
    for one in sorted(arrived, key=_when):
        waiting[one[1].tx["a"]].append(one)
    found: dict[str, Listed] = {}
    for both in (True, False):
        for account, item in sorted(left, key=_when):
            if item.key in found:
                continue
            for candidate in waiting[-item.tx["a"]]:
                to, back = other(item), other(candidate[1])
                named = (to == candidate[0]) + (back == account)
                if (
                    candidate[0] == account
                    or abs((made_day(candidate[1].tx) - made_day(item.tx)).days) > MIRROR_DAYS
                ):
                    continue
                if named == 2 or (not both and named == 1 and None in (to, back)):
                    found[item.key] = candidate
                    waiting[-item.tx["a"]].remove(candidate)
                    break
    return found


def _when(listed: Listed) -> tuple[str, str, str]:
    tx = listed[1].tx
    return made_on(tx), tx.get("t") or "", listed[1].key


def entries(
    payments: Iterable[Listed], accounts: Mapping[str, str], pattern: re.Pattern[str] = SAVINGS_RE
) -> list[Entry]:
    """Every payment once; `accounts` are the household's by IBAN."""
    out: list[Entry] = []
    moved: list[Listed] = []
    for one in payments:
        if (flow := flow_of(one[1])) == "moved":
            moved.append(one)
        else:
            out.append(Entry(flow, made_on(one[1].tx), one[1].tx["a"], (one,)))

    def other(item: Classified) -> str | None:
        return _other(item, accounts, pattern)

    left = [one for one in moved if one[1].tx["a"] < 0]
    arrived = [one for one in moved if one[1].tx["a"] >= 0]
    pairs = _pairs(left, arrived, other)
    matched = {item.key for _, item in pairs.values()}
    moves = [(one, pairs[one[1].key]) if one[1].key in pairs else (one,) for one in left]
    moves += [(one,) for one in arrived if one[1].key not in matched]

    small: dict[tuple[Any, ...], list[Entry]] = defaultdict(list)
    for sides in moves:
        account, item = sides[0]
        entry = Entry("moved", made_on(item.tx), abs(item.tx["a"]), sides)
        if entry.amount >= SMALL:
            out.append(entry)
            continue
        there = sides[1][0] if len(sides) == 2 else other(item) or item.tx.get("shop")
        way = (account, there) if item.tx["a"] < 0 else (there, account)
        small[(entry.day, *way, item.kind)].append(entry)
    for same in small.values():
        first, *rest = sorted(same, key=lambda entry: _when(entry.listed[0]))
        out.append(
            Entry("moved", first.day, money(sum(e.amount for e in same)), first.listed, tuple(rest))
        )
    return out


def between(found: Iterable[Entry], start: date, end: date) -> list[Entry]:
    lo, hi = start.isoformat(), end.isoformat()
    return [entry for entry in found if lo <= entry.day <= hi]


def totals(found: Iterable[Entry]) -> dict[str, float]:
    sums = dict.fromkeys(FLOWS, 0.0)
    for entry in found:
        sums[entry.flow] += entry.amount
    return {flow: money(amount) for flow, amount in sums.items()}


def _same(values: Iterable[Any]) -> Any:
    """What they all say; None when they differ."""
    found = set(values)
    return found.pop() if len(found) == 1 else None


def row(
    entry: Entry,
    items: Mapping[str, dict[str, Any]],
    names: Names,
    asked: Mapping[str, Question] | None = None,
) -> dict[str, Any]:
    """The transaction item it shows as, with its flow; `items` are per payment key and
    `asked` the questions about a shop's category."""
    account, item = entry.listed[0]
    about = (asked or {}).get(item.key)
    shown = {
        **items[item.key],
        "flow": entry.flow,
        "question": {"id": about.id, "name": about.name} if about else None,
    }
    if entry.flow != "moved":
        return shown
    here = names.account(account)
    if len(entry.listed) == 2:
        there = names.account(entry.listed[1][0])
    else:
        there = shown["transfer_account"] or (
            None if shown["counterparty"] == "?" else shown["counterparty"]
        )
    out = item.tx["a"] < 0
    sides = [[items[one.key] for _, one in part.listed] for part in (entry, *entry.more)]
    details = [next((side["detail"] for side in part if side["detail"]), None) for part in sides]
    return {
        **shown,
        "date": entry.day,
        "time": max(
            (side["time"] or "" for part in sides for side in part if side["date"] == entry.day),
            default="",
        )
        or None,
        "amount": money(entry.amount),
        "detail": _same(details),
        "from": here if out else there,
        "to": there if out else here,
        "savings": ("in" if out else "out") if item.kind == "savings" else None,
        "count": 1 + len(entry.more),
    }
