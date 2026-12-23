"""The household: every account of every bank entry, and whose it is.

Each bank entry is one partner's login (a `Member`). Together their linked
accounts, plus the extra IBANs each names, are the household's own accounts: a
transfer between two of them (partner to partner, to the joint account, to
savings) is internal, neither spending nor income.

Every account has a role:

* `person` — one partner's current account; `person` says whose.
* `joint` — the shared current account.
* `savings` — transfers to and from it are saving, unless it's set aside for fixed costs:
  then it's an own account like any other.

A joint account both partners link is one account, kept with the first entry.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
import hashlib
from typing import Any

from ..const import DEFAULT_JOINT_NAME, DEFAULT_SAVINGS_NAME, NO_SAVINGS_ACCOUNT
from .classify import iban
from .merchants import SAVINGS_PREFIX
from .rules import split

ROLES = ("person", "joint", "savings")


# --- accounts as the bank gives them -------------------------------------------------


def account_iban(account: Mapping[str, Any]) -> str | None:
    return iban((account.get("account_id") or {}).get("iban"))


def account_key(account: Mapping[str, Any]) -> str:
    """Stable account id: `uid` changes with every session, the identification hash
    doesn't, so entities survive a re-authorisation. Never a readable IBAN."""
    if hashed := account.get("identification_hash"):
        return str(hashed)
    if number := account_iban(account):
        return f"iban:{hashlib.sha256(number.encode()).hexdigest()[:16]}"
    return str(account.get("uid"))


def account_tail(account: Mapping[str, Any]) -> str:
    """`···1234`, or empty without an IBAN."""
    number = account_iban(account) or ""
    return f"···{number[-4:]}" if len(number) >= 4 else ""


def account_label(account: Mapping[str, Any]) -> str:
    """`Betaalrekening ···1234`: a name plus the last 4 of the IBAN, never the whole IBAN."""
    # Not `details` or `name`: some banks put the holder's name there.
    name = account.get("product") or "Account"
    return f"{name} {tail}" if (tail := account_tail(account)) else name


def default_savings_account(accounts: Iterable[Mapping[str, Any]]) -> str:
    for account in accounts:
        if account.get("cash_account_type") == "SVGS":
            return account_key(account)
    return NO_SAVINGS_ACCOUNT


# --- the household -------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class Member:
    """One bank entry: a partner's login, as its options describe it."""

    entry_id: str
    person: str
    accounts: tuple[Mapping[str, Any], ...]
    roles: Mapping[str, str] = field(default_factory=dict)  # {account key: role}
    income_keywords: tuple[str, ...] = ()  # salary and allowance

    def role(self, account: Mapping[str, Any], savings_account: str | None = None) -> str:
        """The chosen role; by default a savings account (SVGS, or the goal's) is
        `savings` and anything else `person`."""
        key = account_key(account)
        if (chosen := self.roles.get(key)) in ROLES:
            return chosen
        if account.get("cash_account_type") == "SVGS" or key == savings_account:
            return "savings"
        return "person"


@dataclass(slots=True, frozen=True)
class Account:
    key: str
    entry_id: str
    role: str
    person: str | None  # whose, for a `person` account
    label: str
    iban: str | None


@dataclass(slots=True, frozen=True)
class Household:
    accounts: tuple[Account, ...] = ()
    own_ibans: frozenset[str] = frozenset()
    savings_keys: frozenset[str] = frozenset()  # unlinked savings accounts, from transfers
    persons: tuple[str, ...] = ()
    income_keywords: tuple[str, ...] = ()  # anyone's salary or allowance: regular income
    joint_name: str = DEFAULT_JOINT_NAME  # what the cards call the joint account
    savings_name: str = DEFAULT_SAVINGS_NAME  # and a savings account, before its letter

    set_aside: str | None = None  # the savings account that is for fixed costs, linked or not

    def account(self, key: str) -> Account | None:
        return next((a for a in self.accounts if a.key == key), None)

    def owner(self, account: Account) -> str:
        """Whose it is, as shown: the person, or the joint account's name."""
        return self.joint_name if account.role == "joint" else account.person or account.label

    def keys(self, *roles: str) -> set[str]:
        return {a.key for a in self.accounts if a.role in roles}

    def saving_keys(self) -> set[str]:
        """The linked accounts the household saves on."""
        return self.keys("savings") - {self.set_aside}

    @property
    def savings_ibans(self) -> frozenset[str]:
        return frozenset(a.iban for a in self.accounts if a.key in self.saving_keys() and a.iban)


def build(
    members: Iterable[Member],
    joint_name: str = DEFAULT_JOINT_NAME,
    savings_name: str = DEFAULT_SAVINGS_NAME,
    extra_ibans: str = "",
    savings_account: str | None = None,
    set_aside: str | None = None,
) -> Household:
    """The household of these entries, oldest first; `extra_ibans` are own
    accounts at other banks, `savings_account` the goal's (linked or not) and
    `set_aside` the one that is for fixed costs."""
    accounts: dict[str, Account] = {}
    extra: set[str] = {n for text in split(extra_ibans) if (n := iban(text))}
    savings_keys: set[str] = set()
    persons: list[str] = []
    keywords: list[str] = []
    for member in members:
        if member.person not in persons:
            persons.append(member.person)
        keywords += [k for k in member.income_keywords if k not in keywords]
        for raw in member.accounts:
            role = member.role(raw, savings_account)
            accounts.setdefault(
                account_key(raw),
                Account(
                    key=account_key(raw),
                    entry_id=member.entry_id,
                    role=role,
                    person=member.person if role == "person" else None,
                    label=account_label(raw),
                    iban=account_iban(raw),
                ),
            )
    if savings_account and savings_account.startswith(SAVINGS_PREFIX):
        savings_keys.add(savings_account)
    linked = {a.iban for a in accounts.values() if a.iban}
    return Household(
        accounts=tuple(accounts.values()),
        own_ibans=frozenset(linked | extra),
        savings_keys=frozenset(savings_keys),
        persons=tuple(persons),
        income_keywords=tuple(keywords),
        joint_name=joint_name or DEFAULT_JOINT_NAME,
        savings_name=savings_name or DEFAULT_SAVINGS_NAME,
        set_aside=set_aside,
    )
