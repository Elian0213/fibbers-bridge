"""What only the household knows: is this account one of yours?

Money that goes to the same account month after month under a name like *savings*
looks like the household's own saving, but counts as spending until someone says so.
A payment with a category of its own is no question.

An account's number never leaves this module but in `Question.iban`, for the list of
own accounts; its id is a hash. No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Set
from dataclasses import dataclass
import hashlib
from typing import Any

from .classify import Classified
from .kinds import SAVINGS_CATEGORY, money
from .merchants import merchant
from .redact import without_numbers
from .rules import FALLBACK_CATEGORY, matches_any

MONTHS = 3  # with money to it before it's asked
SAVINGS_WORDS = ("spaar*", "sparen", "saving", "savings", "pot", "potje")


@dataclass(slots=True, frozen=True)
class Question:
    id: str
    name: str
    iban: str
    total: float  # net to the account
    keys: frozenset[str]  # its payments

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "total": self.total, "count": len(self.keys)}


def _id(iban: str) -> str:
    return hashlib.sha256(f"own:{iban}".encode()).hexdigest()[:16]


def _looks_like_savings(items: list[Classified]) -> bool:
    paid = [item for item in items if item.kind == "spend"]
    if len({item.tx["d"][:7] for item in paid}) < MONTHS or any(item.kind == "salary" for item in items):
        return False
    if any(item.source == "override" or item.category not in (FALLBACK_CATEGORY, SAVINGS_CATEGORY) for item in paid):
        return False
    return all(item.category == SAVINGS_CATEGORY for item in paid) or any(
        matches_any(item.tx, SAVINGS_WORDS) for item in paid
    )


def own_accounts(items: Iterable[Classified], declined: Set[str]) -> list[Question]:
    """The accounts to ask about, most money first; `declined` are the ids that
    aren't the household's."""
    by_iban: dict[str, list[Classified]] = defaultdict(list)
    for item in items:
        if (iban := item.tx.get("iban")) and item.kind not in ("own", "savings"):
            by_iban[iban].append(item)
    found = [
        Question(
            id=_id(iban),
            name=merchant(without_numbers(max(paid, key=lambda i: i.tx["d"]).tx["shop"])) or "?",
            iban=iban,
            total=money(-sum(item.tx["a"] for item in paid)),
            keys=frozenset(item.key for item in paid),
        )
        for iban, paid in by_iban.items()
        if _id(iban) not in declined and _looks_like_savings(paid)
    ]
    return sorted(found, key=lambda question: (-question.total, question.id))
