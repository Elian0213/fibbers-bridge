"""Transactions as the cards show them: one shape for the balance sensors and
`fibbers_bridge/transactions`, with own transfers named and account numbers masked.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import re
from typing import Any

from .classify import Classified
from ...const import DEFAULT_SAVINGS_NAME
from .household import Household
from .merchants import SAVINGS_RE, clean_name, masked_number, savings_number

RECENT = 25
DESCRIPTION_CAP = 100
KINDS = {
    "spend": "expense",
    "refund": "expense",
    "own": "transfer",
    "savings": "transfer",
    "salary": "income",
    "extra_income": "income",
}

_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b", re.IGNORECASE)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def mask_iban(number: str) -> str:
    compact = number.replace(" ", "").upper()
    return f"{compact[:2]}..{compact[-4:]}"


def mask(text: str, pattern: re.Pattern[str] = SAVINGS_RE) -> str:
    """Every IBAN as `NL..1234`, every savings number as `S ···· 5678`."""

    def savings(match: re.Match[str]) -> str:
        spans = [match.span(i) for i in range(1, pattern.groups + 1) if match.start(i) >= 0]
        if not spans:
            return match.group(0)
        number = "".join(g for g in match.groups() if g).upper()
        start, end = spans[0][0] - match.start(), spans[-1][1] - match.start()
        whole = match.group(0)
        return whole[:start] + masked_number(number) + whole[end:]

    text = pattern.sub(savings, text or "")
    return _IBAN_RE.sub(lambda m: mask_iban(m.group(0)), text)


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

    def account(self, key: str) -> str | None:
        return self.by_key.get(key)

    def counterparty(self, tx: Mapping[str, Any]) -> str | None:
        """The own account on the other side of a transfer, if it's known."""
        if number := savings_number(dict(tx), self.pattern):
            return savings_name(number, self.savings_prefix)
        return self.by_iban.get(tx.get("iban") or "")


def names(home: Household, pattern: re.Pattern[str] = SAVINGS_RE) -> Names:
    by_key: dict[str, str] = {}
    by_iban: dict[str, str] = {}
    for account in home.accounts:
        if account.role == "person":
            name = account.person or account.label
        elif account.role == "joint":
            name = home.joint_name
        else:
            name = account.label
        by_key[account.key] = name
        if account.iban:
            by_iban[account.iban] = name
    return Names(by_key, by_iban, pattern, home.savings_name)


def item_id(key: str) -> str:
    """Stable per transaction, without the bank's own reference."""
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def category_label(category: str) -> str:
    return category.replace("_", " ").capitalize()


def to_item(account: str, item: Classified, names: Names, currency: str) -> dict[str, Any]:
    tx = item.tx
    kind = KINDS[item.kind]
    category = item.category if kind == "expense" else None
    return {
        "id": item_id(item.key),
        "date": tx["d"],
        "time": tx.get("t"),
        "amount": tx["a"],
        "currency": currency,
        "description": mask(tx.get("text") or "", names.pattern),
        "counterparty": mask(clean_name(tx.get("shop")), names.pattern),
        "category": category,
        "category_label": category_label(category) if category else None,
        "kind": kind,
        "transfer_account": names.counterparty(tx) if kind == "transfer" else None,
        "pending": False,
        "account": names.account(account),
    }


def items(
    pairs: Iterable[tuple[str, Classified]], names: Names, currency: str
) -> list[dict[str, Any]]:
    """Newest first."""
    out = [to_item(account, item, names, currency) for account, item in pairs]
    out.sort(key=lambda t: (t["date"], t["time"] or "", t["id"]), reverse=True)
    return out


def page(
    rows: Sequence[dict[str, Any]],
    limit: int,
    before: str | None = None,
    kind: str | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """`limit` of `rows` (newest first) older than `before`, a date or an id.

    Raises KeyError for an id that isn't there.
    """
    selected = [r for r in rows if kind is None or r["kind"] == kind]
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
    """The attribute: the newest 25, descriptions capped."""
    return [{**r, "description": r["description"][:DESCRIPTION_CAP]} for r in rows[:RECENT]]
