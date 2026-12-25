"""The household entry's options and subentries, read once per change into plain values.

Subentries are the lists a person edits: categories (with their keywords), amount
rules, store brands, own accounts elsewhere, savings accounts (their name and what one
is set aside for) and fixed-cost corrections.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
import logging
import re
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.util import dt as dt_util

from ..const import (
    DEFAULT_HOLIDAY_COUNTRY,
    DEFAULT_JOINT_NAME,
    DEFAULT_SAVINGS_NAME,
    DEFAULT_TIGHT_THRESHOLD,
    NO_SAVINGS_ACCOUNT,
    OPT_GOAL_AMOUNT,
    OPT_GOAL_DATE,
    OPT_HOLIDAY_COUNTRY,
    OPT_JOINT_NAME,
    OPT_MAIN_EARNER,
    OPT_SAVINGS_ACCOUNT,
    OPT_SAVINGS_ANCHOR_AMOUNT,
    OPT_SAVINGS_ANCHOR_DATE,
    OPT_SAVINGS_NAME,
    OPT_SAVINGS_PATTERN,
    OPT_TABLE_MIN,
    OPT_TABLE_PCT,
    OPT_TABLE_TOTAL_PCT,
    OPT_TIGHT_THRESHOLD,
    SUB_AMOUNT_RULE,
    SUB_CATEGORY,
    SUB_FIXED_COST,
    SUB_OWN_ACCOUNT,
    SUB_SAVINGS_ACCOUNT,
    SUB_STORE,
)
from ..finance import fixed_costs, merchants, savings, set_aside, table
from ..finance.rules import DEFAULT_ICON, AmountRule, Category, Rules, default_rules

_LOGGER = logging.getLogger(__name__)

# In the subentry of a savings account: what it's set aside for, and that its title isn't a chosen name.
PURPOSE = "for"
UNNAMED = "unnamed"

_IBAN_RE = re.compile(r"^[A-Z]{2}\d{2}[A-Z0-9]{8,30}$")


def is_iban(text: str) -> bool:
    return bool(_IBAN_RE.match(text.replace(" ", "").upper()))


@dataclass(slots=True, frozen=True)
class HouseholdConfig:
    goal_amount: float = 0.0
    goal_date: date | None = None
    main_earner: str | None = None
    savings_account: str | None = None  # the goal's account: a linked key or an unlinked id
    holiday_country: str = DEFAULT_HOLIDAY_COUNTRY
    tight_threshold: float = DEFAULT_TIGHT_THRESHOLD
    joint_name: str = DEFAULT_JOINT_NAME
    savings_prefix: str = DEFAULT_SAVINGS_NAME
    anchor: savings.Anchor | None = None
    savings_pattern: re.Pattern[str] = merchants.SAVINGS_RE
    table_pct: float = table.DEFAULT_PCT
    table_min: float = table.DEFAULT_MIN
    table_total_pct: float = table.DEFAULT_TOTAL_PCT
    rules: Rules = field(default_factory=default_rules)
    brands: merchants.Brands = merchants.STORE_BRANDS
    own_ibans: str = ""  # newline separated
    own_names: tuple[str, ...] = ()
    own_people: frozenset[str] = frozenset()  # members' full names elsewhere, as `person_key`
    savings_names: dict[str, str] = field(default_factory=dict)  # savings account id → name
    set_aside: set_aside.SetAside | None = None
    fixed_edits: fixed_costs.Edits = field(default_factory=fixed_costs.Edits)

    def goal(
        self, today: date, amount: float | None = None, when: date | None = None
    ) -> savings.Goal | None:
        amount = self.goal_amount if amount is None else amount
        when = when or self.goal_date
        return (
            savings.Goal(amount, when) if amount > 0 and when is not None and when > today else None
        )

    def labels(self) -> dict[str, str]:
        return {c.key: c.label for c in self.rules.categories}


def _date(value: Any) -> date | None:
    return dt_util.parse_date(str(value or ""))


def _of(entry: ConfigEntry, kind: str) -> list[ConfigSubentry]:
    return [s for s in entry.subentries.values() if s.subentry_type == kind]


def _rules(categories: list[ConfigSubentry], amount_rules: list[ConfigSubentry]) -> Rules:
    if not categories:
        return default_rules()
    return Rules.build(
        (
            Category(
                key=s.data["key"],
                label=s.title,
                icon=s.data.get("icon") or DEFAULT_ICON,
                keywords=tuple(s.data.get("keywords") or ()),
                order=int(s.data.get("order") or 0),
            )
            for s in categories
        ),
        (
            AmountRule(
                category=s.data["category"],
                keywords=tuple(s.data.get("keywords") or ()),
                amounts=tuple(float(a) for a in s.data.get("amounts") or ()),
                low=s.data.get("min"),
                high=s.data.get("max"),
            )
            for s in amount_rules
        ),
    )


def _edits(corrections: Iterable[ConfigSubentry]) -> fixed_costs.Edits:
    ignore: set[str] = set()
    rename: dict[str, str] = {}
    added: list[fixed_costs.FixedCost] = []
    for s in corrections:
        match = str(s.data.get("match") or s.title).strip()
        if s.data.get("ignore"):
            ignore.add(match.lower())
        elif s.data.get("day") and s.data.get("amount"):
            added.append(
                fixed_costs.FixedCost(
                    name=s.title,
                    owner=s.data.get("owner") or None,
                    day=int(s.data["day"]),
                    amount=float(s.data["amount"]),
                    match=match,
                )
            )
        elif s.title.strip().lower() != match.lower():
            rename[match.lower()] = s.title
    return fixed_costs.Edits(frozenset(ignore), rename, tuple(added))


def _pattern(text: str | None) -> re.Pattern[str]:
    try:
        return merchants.compile_savings_pattern(text or merchants.DEFAULT_SAVINGS_PATTERN)
    except (re.error, ValueError) as err:
        _LOGGER.warning("Savings account pattern ignored: %s", err)
        return merchants.SAVINGS_RE


def goal_account(entry: ConfigEntry) -> str | None:
    account = entry.options.get(OPT_SAVINGS_ACCOUNT)
    return None if account in (None, "", NO_SAVINGS_ACCOUNT) else str(account)


def _set_aside(entry: ConfigEntry) -> set_aside.SetAside | None:
    """The one account set aside; the forms and the action refuse a second one and the goal's."""
    for s in _of(entry, SUB_SAVINGS_ACCOUNT):
        purpose, day = s.data.get(PURPOSE), _date(s.data.get("date"))
        if purpose in set_aside.PURPOSES and s.data["account"] != goal_account(entry):
            anchor = None if day is None else savings.Anchor(float(s.data.get("balance") or 0), day)
            return set_aside.SetAside(s.data["account"], purpose, anchor)
    return None


def set_aside_problem(
    entry: ConfigEntry, account: str, balance: float | None, day: Any, *, linked: bool
) -> str | None:
    """Why this account can't be set aside, as an error key; None when it can."""
    if account == goal_account(entry):
        return "set_aside_goal"
    if any(
        s.data.get(PURPOSE) and s.data["account"] != account
        for s in _of(entry, SUB_SAVINGS_ACCOUNT)
    ):
        return "set_aside_taken"
    if not linked and (balance is None or _date(day) is None):
        return "set_aside_balance"
    return None


def set_aside_data(
    purpose: str | None, balance: float | None, day: Any, *, linked: bool
) -> dict[str, Any]:
    """What the subentry keeps of it. The bank knows the balance of a linked account."""
    if not purpose:
        return {}
    if linked:
        return {PURPOSE: purpose}
    return {PURPOSE: purpose, "balance": float(balance or 0), "date": str(day)}


def _anchor(options: Mapping[str, Any]) -> savings.Anchor | None:
    if (day := _date(options.get(OPT_SAVINGS_ANCHOR_DATE))) is None:
        return None
    return savings.Anchor(float(options.get(OPT_SAVINGS_ANCHOR_AMOUNT) or 0), day)


def _brands(stores: list[ConfigSubentry]) -> merchants.Brands:
    if not stores:
        return merchants.STORE_BRANDS
    return merchants.brands(
        (needle, s.title) for s in stores for needle in s.data.get("needles") or ()
    )


def _own(accounts: list[ConfigSubentry]) -> dict[str, Any]:
    """What says a payment goes to an own account: its number, a part of its name, or a
    member's whole name."""
    texts = [m for s in accounts for m in s.data.get("match") or ()]
    names = [m for m in texts if not is_iban(m)]
    whole = [s for s in accounts if s.data.get("whole_name")]
    people = {m for s in whole for m in s.data.get("match") or ()}
    return {
        "own_ibans": "\n".join(m.replace(" ", "").upper() for m in texts if is_iban(m)),
        "own_names": tuple(m.lower() for m in names if m not in people),
        "own_people": frozenset(merchants.person_key(m) for m in names if m in people),
    }


def _savings_names(accounts: list[ConfigSubentry]) -> dict[str, str]:
    return {s.data["account"]: s.title for s in accounts if not s.data.get(UNNAMED)}


def from_entry(entry: ConfigEntry, country: str | None = None) -> HouseholdConfig:
    options = entry.options
    return HouseholdConfig(
        goal_amount=float(options.get(OPT_GOAL_AMOUNT) or 0),
        goal_date=_date(options.get(OPT_GOAL_DATE)),
        main_earner=options.get(OPT_MAIN_EARNER) or None,
        savings_account=goal_account(entry),
        holiday_country=str(options.get(OPT_HOLIDAY_COUNTRY) or country or DEFAULT_HOLIDAY_COUNTRY),
        tight_threshold=float(options.get(OPT_TIGHT_THRESHOLD, DEFAULT_TIGHT_THRESHOLD)),
        joint_name=str(options.get(OPT_JOINT_NAME) or DEFAULT_JOINT_NAME),
        savings_prefix=str(options.get(OPT_SAVINGS_NAME) or DEFAULT_SAVINGS_NAME),
        anchor=_anchor(options),
        savings_pattern=_pattern(options.get(OPT_SAVINGS_PATTERN)),
        table_pct=float(options.get(OPT_TABLE_PCT, table.DEFAULT_PCT)),
        table_min=float(options.get(OPT_TABLE_MIN, table.DEFAULT_MIN)),
        table_total_pct=float(options.get(OPT_TABLE_TOTAL_PCT, table.DEFAULT_TOTAL_PCT)),
        rules=_rules(_of(entry, SUB_CATEGORY), _of(entry, SUB_AMOUNT_RULE)),
        brands=_brands(_of(entry, SUB_STORE)),
        savings_names=_savings_names(_of(entry, SUB_SAVINGS_ACCOUNT)),
        set_aside=_set_aside(entry),
        fixed_edits=_edits(_of(entry, SUB_FIXED_COST)),
        **_own(_of(entry, SUB_OWN_ACCOUNT)),
    )
