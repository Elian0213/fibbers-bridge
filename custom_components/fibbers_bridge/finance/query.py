"""Queries over the classified transactions, for cards and people alike.

`run(transactions, spec, periods, rules)` filters the transactions, groups them by
up to two dimensions and sums them:

    range:      {start, end} | {period: 0|-1|…} | {days: n} | {months: n}  (default period 0)
    kinds:      default ["spend", "refund"]
    categories / exclude_categories / accounts / search
    group_by:   0–2 of day|week|month|period|category|shop|store|account|kind
    order:      "total" (largest first, default) | "key";  limit

Spending counts positive and refunds negative; the other kinds keep their signed
amount (income positive). The result is
`{range: {start, end}, total, count, rows: [{key: {dim: value}, total, count}]}`.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any

from .classify import Classified, iban
from .dates import made_day, made_on
from .kinds import SPEND_KINDS, money
from .merchants import STORE_BRANDS, Brands, clean_name, shop_name, store_brand

DIMENSIONS = ("day", "week", "month", "period", "category", "shop", "store", "account", "kind")
ORDERS = ("total", "key")
MONTH_BASES = ("paid", "due")
SIGNS = ("flow", "saved")  # saved: transfers into savings positive
TIME_DIMENSIONS = ("day", "week", "month", "period")
MAX_GROUP_BY = 2

Bounds = list[tuple[date, date]]


class QueryError(ValueError):
    """A query that can't be answered (a period that isn't known, an empty range)."""


@dataclass(slots=True, frozen=True)
class Account:
    """An account as queries see it; `iban` is only matched against, never returned."""

    key: str
    label: str
    uid: str = ""
    iban: str = ""

    def matches(self, wanted: str) -> bool:
        """`wanted` is the account key, its session uid or the end of its IBAN (≥ 4)."""
        wanted = iban(wanted) or ""
        own = iban(self.iban) or ""
        return wanted in (self.key.upper(), self.uid.upper()) or (
            len(wanted) >= 4 and own.endswith(wanted)
        )


@dataclass(slots=True, frozen=True)
class QueryRules:
    """What a query needs besides the transactions."""

    today: date
    brands: Brands = STORE_BRANDS
    accounts: Mapping[str, Account] = field(default_factory=dict)
    due_months: Mapping[str, str] = field(
        default_factory=dict
    )  # fixed-cost payment key → month it was for
    month_basis: str = (
        "paid"  # month it was paid in, or `due`: a fixed cost's by the month it was for
    )


def resolve_range(
    spec: Mapping[str, Any] | None, periods: Bounds, today: date
) -> tuple[date, date]:
    """(first day, last day) of a range spec; `periods` oldest first."""
    spec = spec or {"period": 0}
    if "period" in spec:
        offset = int(spec["period"])
        index = len(periods) - 1 + offset
        if offset > 0 or index < 0:
            raise QueryError(f"period {offset}: {len(periods)} period(s) are known")
        return periods[index]
    if "days" in spec:
        return today - timedelta(days=int(spec["days"]) - 1), today
    if "months" in spec:
        back = int(spec["months"]) - 1
        year, month = divmod(today.year * 12 + today.month - 1 - back, 12)
        return date(year, month + 1, 1), today
    start = _as_date(spec["start"])
    end = _as_date(spec["end"]) if spec.get("end") is not None else today
    if end < start:
        raise QueryError("the range ends before it starts")
    return start, end


def _as_date(value: date | str) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def amount(item: Classified) -> float:
    """Spending positive, refunds negative; other kinds as booked."""
    return -item.tx["a"] if item.kind in SPEND_KINDS else item.tx["a"]


def _period_of(day: date, periods: Bounds, starts: list[date]) -> str | None:
    index = bisect_right(starts, day) - 1
    if index >= 0 and day <= periods[index][1]:
        return periods[index][0].isoformat()
    return None


def _dimension(
    name: str,
    account: str,
    item: Classified,
    periods: Bounds,
    starts: list[date],
    rules: QueryRules,
) -> Any:
    day = made_day(item.tx)
    if name == "day":
        return day.isoformat()
    if name == "week":
        return (day - timedelta(days=day.weekday())).isoformat()
    if name == "month":
        if rules.month_basis == "due" and item.key in rules.due_months:
            return rules.due_months[item.key]
        return day.isoformat()[:7]
    if name == "period":
        return _period_of(day, periods, starts)
    if name == "category":
        return item.category
    if name == "shop":
        return clean_name(shop_name(item.tx))
    if name == "store":
        return store_brand(shop_name(item.tx), rules.brands)
    if name == "account":
        known = rules.accounts.get(account)
        return known.label if known else account
    return item.kind


def _matcher(spec: Mapping[str, Any], rules: QueryRules, lo: str, hi: str):
    kinds = set(spec.get("kinds") or SPEND_KINDS)
    categories = set(spec.get("categories") or ())
    excluded = set(spec.get("exclude_categories") or ())
    wanted = list(spec.get("accounts") or ())
    search = (spec.get("search") or "").strip().lower()

    def account_ok(key: str) -> bool:
        account = rules.accounts.get(key) or Account(key, key)
        return any(account.matches(w) for w in wanted)

    def keep(account: str, item: Classified) -> bool:
        if item.kind not in kinds or not lo <= made_on(item.tx) <= hi:
            return False
        if categories and item.category not in categories:
            return False
        if item.category in excluded:
            return False
        if wanted and not account_ok(account):
            return False
        if search:
            text = f"{item.tx.get('shop') or ''} {item.tx.get('text') or ''}".lower()
            return search in text
        return True

    return keep


def _sort_key(row: tuple[tuple[Any, ...], list[float]]) -> tuple[str, ...]:
    return tuple("" if v is None else str(v) for v in row[0])


def _time_keys(dimension: str, start: date, end: date, periods: Bounds) -> list[str]:
    if dimension == "period":
        return [s.isoformat() for s, e in periods if s <= end and e >= start]
    keys: list[str] = []
    day = start
    while day <= end:
        if dimension == "day":
            key = day.isoformat()
        elif dimension == "week":
            key = (day - timedelta(days=day.weekday())).isoformat()
        else:
            key = day.isoformat()[:7]
        if not keys or keys[-1] != key:
            keys.append(key)
        day += timedelta(days=1)
    return keys


def _fill(
    groups: dict[tuple[Any, ...], list[float]],
    dims: list[str],
    start: date,
    end: date,
    periods: Bounds,
) -> None:
    """A zero row for every day, week, month or period in the range that had
    nothing, for each value of the other dimension seen."""
    times = [i for i, d in enumerate(dims) if d in TIME_DIMENSIONS]
    if not times:
        return
    at = times[0]
    others = {key[:at] + key[at + 1 :] for key in groups} or {tuple(None for _ in dims[1:])}
    for value in _time_keys(dims[at], start, end, periods):
        for rest in others:
            key = (*rest[:at], value, *rest[at:])
            if key not in groups:
                groups[key] = [0.0, 0]


def run(
    transactions: Iterable[tuple[str, Classified]],
    spec: Mapping[str, Any],
    periods: Bounds,
    rules: QueryRules,
) -> dict[str, Any]:
    """Answer one query. `transactions` are (account key, classified) pairs."""
    start, end = resolve_range(spec.get("range"), periods, rules.today)
    if basis := spec.get("month_basis"):
        rules = replace(rules, month_basis=basis)
    dims = list(spec.get("group_by") or ())
    if len(dims) > MAX_GROUP_BY or len(set(dims)) != len(dims):
        raise QueryError(f"group_by takes up to {MAX_GROUP_BY} different dimensions")
    keep = _matcher(spec, rules, start.isoformat(), end.isoformat())
    starts = [s for s, _ in periods]

    groups: dict[tuple[Any, ...], list[float]] = defaultdict(lambda: [0.0, 0])
    total, count = 0.0, 0
    saved = spec.get("sign") == "saved"
    for account, item in transactions:
        if not keep(account, item):
            continue
        value = -amount(item) if saved and item.kind == "savings" else amount(item)
        key = tuple(_dimension(d, account, item, periods, starts, rules) for d in dims)
        groups[key][0] += value
        groups[key][1] += 1
        total += value
        count += 1

    if spec.get("fill"):
        _fill(groups, dims, start, end, periods)
    ordered = sorted(groups.items(), key=_sort_key)
    if spec.get("order", "total") == "total":
        ordered.sort(key=lambda row: -row[1][0])  # stable: ties stay in key order
    if limit := spec.get("limit"):
        ordered = ordered[: int(limit)]
    return {
        "range": {"start": start.isoformat(), "end": end.isoformat()},
        "total": money(total),
        "count": count,
        "rows": [
            {"key": dict(zip(dims, key)), "total": money(value), "count": int(n)}
            for key, (value, n) in ordered
        ],
    }
