"""What only the household knows, as questions someone can answer.

* `salary`: is this someone's salary? About its size, around the day it's expected, and
  no keyword finds it. Never money back, an own transfer or an allowance.
* `own_account`: is this account one of yours? Money that goes to the same account month
  after month under a name like *savings* looks like the household's own saving, but
  counts as spending until someone says so; so does topping up a wallet. Money from
  someone with a member's full name counts as income. A payment with a category of its
  own is no question.
* `one_off`: is this payment a one-off? Far more than the shop normally gets.
* `category`: which category does this shop belong to?

An account's number never leaves this module but in `Question.iban`, for the list of
own accounts; an id is a hash. The members' full names come from the transfers between
their linked accounts, each time again, and are kept nowhere. No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Container, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
import hashlib
import re
from statistics import median
from typing import Any

from .classify import Classified, counterparty, is_claim
from .dates import made_day, made_on
from .income import REGULAR_SHARE, Income, allowance_name
from .kinds import SAVINGS_CATEGORY, SPEND_KINDS, money
from .merchants import clean_name, merchant, person_key, shop_name
from .redact import without_numbers
from .rules import FALLBACK_CATEGORY, ONE_OFF_CATEGORY, matches_any, split

MAX_QUESTIONS = 10
SALARY_DAYS = 7  # from the expected payday, either way
MONTHS = 3  # with money to it before it's asked
SAVINGS_WORDS = ("spaar*", "sparen", "saving", "savings", "pot", "potje")
# Accounts people top up to pay from; what they pay with it isn't seen here.
WALLETS = (
    "revolut*",
    "wise payments*",
    "wise europe*",
    "transferwise*",
    "n26*",
    "skrill*",
    "neteller*",
    "vivid money*",
)
WALLET_PAYMENTS = 5  # more than this before it's asked
_JOINT_RE = re.compile(r"\s+(?:en/of|e/o|and/or)\s+", re.IGNORECASE)
ONE_OFF_FROM = 200.0  # a payment this large, and this many times what the shop normally gets
ONE_OFF_TIMES = 5
EARLIER_PAYMENTS = 3  # it takes to know what is normal
CATEGORY_FROM = 25.0  # spent at a shop before it's worth a question


@dataclass(slots=True, frozen=True)
class Question:
    id: str
    kind: str
    name: str
    total: float
    keys: frozenset[str]  # the payments it is about
    day: date | None = None  # of the one payment
    person: str | None = None  # salary: whose
    entry_id: str = ""  # salary: that person's bank
    keyword: str = (
        ""  # salary: what finds the next one; own_account: the name when it has no number
    )
    usual: float | None = None  # one_off: what the shop normally gets
    iban: str = ""  # own_account
    title: str = ""  # own_account: what to call it, when that isn't `name`
    whole_name: bool = (
        False  # own_account: `keyword` is a person, so only the whole sender's name counts
    )

    def as_dict(self) -> dict[str, Any]:
        more = {
            "person": self.person,
            "date": self.day and self.day.isoformat(),
            "usual": self.usual,
        }
        return {
            "id": self.id,
            "kind": self.kind,
            "name": self.name,
            "total": self.total,
            "count": len(self.keys),
            **{key: value for key, value in more.items() if value is not None},
        }


def _id(kind: str, about: str) -> str:
    return hashlib.sha256(f"{kind}:{about}".encode()).hexdigest()[:16]


def _name(item: Classified) -> str:
    return merchant(without_numbers(shop_name(item.tx))) or "?"


# --- salary --------------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class Awaited:
    """A salary to come, and what the bank it comes in at received without a keyword for it."""

    entry_id: str
    income: Income
    received: tuple[Classified, ...]


def _keyword(item: Classified) -> str | None:
    """The payer's name as a keyword that finds this payment: cleaned, else its longest
    part as the bank wrote it."""
    shop = shop_name(item.tx)
    parts = sorted(re.split(r"[,\n*]|\s{2,}", shop), key=len, reverse=True)
    for text in (clean_name(without_numbers(shop)), *map(without_numbers, parts)):
        words = split(text)
        if len(words) == 1 and len(words[0]) > 1 and matches_any(item.tx, words):
            return words[0]
    return None


def salaries(awaited: Iterable[Awaited], declined: Container[str]) -> list[Question]:
    """One payment at most per salary to come, the nearest to its day and amount; a
    payment two banks know is asked about once."""
    found = []
    for one in awaited:
        income, amount = one.income, one.income.amount
        if not amount:
            continue
        for item in one.received:
            if (
                item.kind != "extra_income"
                or allowance_name(item.tx) is not None
                or is_claim(item.tx)
            ):
                continue
            day, received = date.fromisoformat(item.tx["d"]), item.tx["a"]
            off = abs((day - income.next_date).days)
            if off > SALARY_DAYS or (income.last_date and day <= income.last_date):
                continue
            if not REGULAR_SHARE * amount <= received <= amount / REGULAR_SHARE:
                continue
            asked = _id("salary", f"{income.person}:{item.key}")
            if asked not in declined:
                found.append((off, abs(received - amount), asked, one, item))
    out: list[Question] = []
    for *_, asked, one, item in sorted(found, key=lambda match: match[:3]):
        person, keyword = one.income.person, _keyword(item)
        if keyword is None or any(
            question.person == person or item.key in question.keys for question in out
        ):
            continue
        out.append(
            Question(
                id=asked,
                kind="salary",
                name=_name(item),
                total=item.tx["a"],
                keys=frozenset((item.key,)),
                day=date.fromisoformat(item.tx["d"]),
                person=person,
                entry_id=one.entry_id,
                keyword=keyword,
            )
        )
    return out


# --- own accounts --------------------------------------------------------------------


def holders(
    items: Iterable[Classified], owners: Mapping[str, str], persons: Iterable[str]
) -> dict[str, str]:
    """{full name, as `person_key`: whose it is}. The bank puts the holder's name on money
    that comes in from a linked account; `owners` is per account number who that is."""
    found: dict[str, str] = {}
    for item in items:
        if (
            item.kind == "own"
            and item.tx["a"] > 0
            and (owner := owners.get(item.tx.get("iban") or ""))
        ):
            for name in _JOINT_RE.split(item.tx["shop"]):
                found.setdefault(person_key(name), owner)
    for person in persons:
        found.setdefault(person_key(person), person)
    return {name: owner for name, owner in found.items() if " " in name}


def _uncategorised(paid: list[Classified]) -> bool:
    return all(
        item.source != "override" and item.category in (FALLBACK_CATEGORY, SAVINGS_CATEGORY)
        for item in paid
    )


def _looks_like_savings(paid: list[Classified]) -> bool:
    if len({made_on(item.tx)[:7] for item in paid}) < MONTHS or not _uncategorised(paid):
        return False
    return all(item.category == SAVINGS_CATEGORY for item in paid) or any(
        matches_any(item.tx, SAVINGS_WORDS) for item in paid
    )


def _is_wallet(paid: list[Classified], wallets: tuple[str, ...]) -> bool:
    return (
        len(paid) > WALLET_PAYMENTS
        and _uncategorised(paid)
        and all(matches_any({"shop": item.tx["shop"]}, wallets) for item in paid)
    )


def _member(items: list[Classified], names: Mapping[str, str]) -> str | None:
    """Whose name the money came in under, if it's a member's."""
    senders = (
        person_key(item.tx["shop"])
        for item in items
        if item.tx["a"] > 0 and item.source != "override"
    )
    return next((names[sender] for sender in senders if sender in names), None)


def own_accounts(
    items: Iterable[Classified],
    declined: Container[str],
    names: Mapping[str, str] | None = None,
    wallets: tuple[str, ...] | None = None,
) -> list[Question]:
    """The accounts to ask about, most money first; `total` is what moved, net. `names`
    are the members' (`holders`). Without an account number the name says which it is."""
    wallets = WALLETS if wallets is None else wallets
    by_account: dict[str, list[Classified]] = defaultdict(list)
    for item in items:
        if item.kind not in ("own", "savings"):
            iban = item.tx.get("iban")
            by_account[
                iban or f"name:{clean_name(without_numbers(shop_name(item.tx))).lower()}"
            ].append(item)
    found = []
    for account, group in by_account.items():
        asked = _id("own", account)
        if asked in declined or any(item.kind == "salary" for item in group):
            continue
        iban = group[0].tx.get("iban") or ""
        paid = [item for item in group if item.kind == "spend"]
        member = _member(group, names or {})
        if (
            member is None
            and not _is_wallet(paid, wallets)
            and not (iban and _looks_like_savings(paid))
        ):
            continue
        last = max(group, key=lambda i: made_on(i.tx))
        keyword = "" if iban else without_numbers(last.tx["shop"]) if member else _keyword(last)
        if keyword is None:
            continue
        found.append(
            Question(
                id=asked,
                kind="own_account",
                name=_name(last),
                iban=iban,
                keyword=keyword,
                title=member or "",
                whole_name=bool(member and not iban),
                total=money(abs(sum(item.tx["a"] for item in group))),
                keys=frozenset(item.key for item in group),
            )
        )
    return _largest_first(found)


# --- payments and shops --------------------------------------------------------------


def one_offs(
    items: Iterable[Classified], fixed: Container[str], since: date, declined: Container[str]
) -> list[Question]:
    """The payments from `since` on that are far above the shop's earlier ones. A `fixed`
    cost is none, nor is one with a category set by hand."""
    by_shop: dict[str, list[Classified]] = defaultdict(list)
    for item in sorted(items, key=lambda i: made_on(i.tx)):
        if item.kind == "spend" and item.category not in (ONE_OFF_CATEGORY, SAVINGS_CATEGORY):
            by_shop[counterparty(item.tx)].append(item)
    found = []
    for paid in by_shop.values():
        for item in paid:
            amount, asked = -item.tx["a"], _id("one_off", item.key)
            if (
                amount < ONE_OFF_FROM
                or made_day(item.tx) < since
                or item.key in fixed
                or item.source == "override"
            ):
                continue
            earlier = [-other.tx["a"] for other in paid if made_on(other.tx) < made_on(item.tx)]
            if len(earlier) < EARLIER_PAYMENTS or asked in declined:
                continue
            usual = money(median(earlier))
            if amount >= ONE_OFF_TIMES * usual:
                found.append(
                    Question(
                        asked,
                        "one_off",
                        _name(item),
                        amount,
                        frozenset((item.key,)),
                        day=made_day(item.tx),
                        usual=usual,
                    )
                )
    return _largest_first(found)


def shops(items: Iterable[Classified], since: date) -> list[Question]:
    """The shops without a category that got enough since `since` to matter."""
    by_shop: dict[str, list[Classified]] = defaultdict(list)
    for item in items:
        if (
            item.kind in SPEND_KINDS
            and item.category == FALLBACK_CATEGORY
            and made_day(item.tx) >= since
        ):
            by_shop[clean_name(without_numbers(shop_name(item.tx)))].append(item)
    found = [
        Question(
            _id("category", name), "category", name, total, frozenset(item.key for item in paid)
        )
        for name, paid in by_shop.items()
        if (total := money(-sum(item.tx["a"] for item in paid))) >= CATEGORY_FROM
    ]
    return _largest_first(found)


def _largest_first(questions: list[Question]) -> list[Question]:
    return sorted(questions, key=lambda question: (-question.total, question.id))
