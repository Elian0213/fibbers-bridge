"""Transactions as the cards show them: one shape for the balance sensors and
`fibbers_bridge/transactions`, with own transfers named and account numbers masked.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field
import hashlib
import re
from typing import Any

from ..const import DEFAULT_SAVINGS_NAME
from .classify import Classified
from .dates import made_on
from .detail import detail, method, own_note
from .household import Household
from .income import allowance_name
from .merchants import (
    SAVINGS_RE,
    merchant,
    payment_request,
    savings_key,
    savings_number,
    shop_name,
    title,
)
from .redact import mask as mask, mask_iban as mask_iban, redact
from .rules import matches_any

RECENT = 25
DESCRIPTION_CAP = 100
KINDS = {
    "spend": "expense",
    "refund": "expense",
    "reimbursement": "reimbursement",
    "own": "transfer",
    "savings": "transfer",
    "salary": "income",
    "extra_income": "income",
}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def savings_name(number: str, prefix: str = DEFAULT_SAVINGS_NAME) -> str:
    """`X11112222` → `Savings X`."""
    return f"{prefix} {number[0]}" if number[:1].isalpha() else f"{prefix} {number[-4:]}"


@dataclass(slots=True, frozen=True)
class Names:
    """Display names of the household's accounts: the person, the joint account,
    a savings account by its letter."""

    by_key: Mapping[str, str] = field(default_factory=dict)
    by_iban: Mapping[str, str] = field(default_factory=dict)
    pattern: re.Pattern[str] = SAVINGS_RE
    savings_prefix: str = DEFAULT_SAVINGS_NAME
    labels: Mapping[str, str] = field(default_factory=dict)  # category key → label
    savings_names: Mapping[str, str] = field(default_factory=dict)  # savings account id → name
    banks: tuple[str, ...] = ()  # what the household's banks are called
    allowances: tuple[str, ...] = ()  # the keywords of the allowances set up by hand

    def account(self, key: str) -> str | None:
        return self.by_key.get(key)

    def counterparty(self, tx: Mapping[str, Any]) -> str | None:
        """The own account on the other side of a transfer, if it's known."""
        if number := savings_number(dict(tx), self.pattern):
            return self.savings_names.get(savings_key(number)) or savings_name(
                number, self.savings_prefix
            )
        return self.by_iban.get(tx.get("iban") or "")


def names(
    home: Household,
    pattern: re.Pattern[str] = SAVINGS_RE,
    labels: Mapping[str, str] | None = None,
    savings_names: Mapping[str, str] | None = None,
    banks: Iterable[str] = (),
    allowances: Iterable[str] = (),
) -> Names:
    by_key: dict[str, str] = {}
    by_iban: dict[str, str] = {}
    for account in home.accounts:
        if account.role == "person":
            name = account.person or account.label
        elif account.role == "joint":
            name = home.joint_name
        else:
            name = (savings_names or {}).get(account.key) or account.label
        by_key[account.key] = name
        if account.iban:
            by_iban[account.iban] = name
    return Names(
        by_key,
        by_iban,
        pattern,
        home.savings_name,
        dict(labels or {}),
        dict(savings_names or {}),
        tuple(sorted(set(banks))),
        tuple(allowances),
    )


def item_id(key: str) -> str:
    """Stable per transaction, without the bank's own reference."""
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def category_label(category: str) -> str:
    return category.replace("_", " ").capitalize()


def parties(tx: Mapping[str, Any], names: Names) -> tuple[str, str | None]:
    """(counterparty, note): an own account by its name, a payment request by the
    person who sent it with the request text, else the shop without the noise."""
    if own := names.counterparty(tx):
        return own, None
    if request := payment_request(tx.get("shop"), tx.get("text")):
        person, note = request
        return redact(person, names.pattern), own_note(note or "", names.pattern)
    for raw in (shop_name(tx), tx.get("text")):
        if name := merchant(mask(raw or "", names.pattern)):
            return name, None
    return "?", None


def income_of(item: Classified, names: Names) -> str | None:
    """`salary`, `allowance` or `extra` for income. An allowance has a keyword like a salary."""
    if KINDS[item.kind] != "income":
        return None
    if allowance_name(item.tx) or matches_any(item.tx, names.allowances):
        return "allowance"
    return "salary" if item.kind == "salary" else "extra"


def to_item(account: str, item: Classified, names: Names, currency: str) -> dict[str, Any]:
    tx = item.tx
    kind = KINDS[item.kind]
    category = item.category if kind in ("expense", "reimbursement") else None
    counterparty, note = parties(tx, names)
    how = method(tx)
    return {
        "id": item_id(item.key),
        "date": made_on(tx),
        "time": tx.get("t"),
        "booked": tx["d"],
        "amount": tx["a"],
        "currency": currency,
        "description": redact(tx.get("text"), names.pattern),
        "counterparty": counterparty,
        "title": title(counterparty),
        "note": note,
        "detail": detail(tx, how, counterparty, names.banks, names.pattern),
        "method": how,
        "category": category,
        "category_label": (names.labels.get(category) or category_label(category))
        if category
        else None,
        "category_source": item.source if category else None,
        "kind": kind,
        "income": income_of(item, names),
        "transfer_account": names.counterparty(tx) if kind == "transfer" else None,
        "pending": False,
        "account": names.account(account),
    }


def sort_key(row: Mapping[str, Any]) -> tuple[str, str, str]:
    return (row["date"], row["time"] or "", row["id"])


class Shown:
    """The rows as they were made, so only a new or changed payment gets a new one.
    Other names or another currency start over."""

    def __init__(self) -> None:
        self._by: tuple[Names, str] | None = None
        self._known: dict[str, tuple[Classified, dict[str, Any]]] = {}

    def rows(
        self, pairs: Iterable[tuple[str, Classified]], names: Names, currency: str
    ) -> list[dict[str, Any]]:
        if (names, currency) != self._by:
            self._by, self._known = (names, currency), {}
        out = []
        for account, item in pairs:
            known = self._known.get(item.key)
            if known is None or (known[0] is not item and known[0] != item):
                known = self._known[item.key] = (item, to_item(account, item, names, currency))
            out.append(known[1])
        return out


def newest_first(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=sort_key, reverse=True)


def items(
    pairs: Iterable[tuple[str, Classified]], names: Names, currency: str
) -> list[dict[str, Any]]:
    return newest_first(Shown().rows(pairs, names, currency))


_AMOUNT_RE = re.compile(r"^[-−+€\s]*(\d{1,3}(?:[.,]\d{3})+|\d+)(?:[.,](\d{0,2}))?$")


def _is_amount(text: str, amount: float) -> bool:
    """`12` is any amount of 12 and some cents, `12.34` and `12,34` that amount."""
    if (match := _AMOUNT_RE.match(text)) is None:
        return False
    whole, cents = f"{abs(amount):.2f}".split(".")
    return re.sub(r"[.,]", "", match[1]) == whole and cents.startswith(match[2] or "")


def _found(row: Mapping[str, Any], search: str) -> bool:
    """In the shop or the category's name, an account a move is between, or as the amount."""
    named = "\n".join(
        row.get(field) or "" for field in ("counterparty", "category_label", "from", "to")
    ).lower()
    return search in named or _is_amount(search, row["amount"])


def select(
    rows: Iterable[dict[str, Any]],
    *,
    kind: str | None = None,
    category: str | None = None,
    search: str | None = None,
    ids: Set[str] | None = None,
) -> list[dict[str, Any]]:
    """The rows that pass every filter given; `ids` are the only ones that may."""
    search = (search or "").strip().lower()
    return [
        row
        for row in rows
        if (kind is None or row["kind"] == kind)
        and (category is None or row["category"] == category)
        and (ids is None or row["id"] in ids)
        and (not search or _found(row, search))
    ]


def page(
    rows: Sequence[dict[str, Any]],
    limit: int,
    before: str | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """`limit` of `rows` (newest first) older than `before`, a date or an id.

    Raises KeyError for an id that isn't there.
    """
    selected = rows
    if before:
        if _DATE_RE.match(before):
            selected = [r for r in selected if r["date"] < before]
        else:
            index = next((i for i, r in enumerate(selected) if r["id"] == before), None)
            if index is None:
                raise KeyError(before)
            selected = selected[index + 1 :]
    return list(selected[:limit]), len(selected) > limit


def recent(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The attribute: the newest 25, descriptions and notes capped."""
    return [
        {
            **r,
            "description": r["description"][:DESCRIPTION_CAP],
            "note": r["note"] and r["note"][:DESCRIPTION_CAP],
        }
        for r in rows[:RECENT]
    ]
