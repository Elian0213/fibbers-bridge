"""Normalise the bank's transactions and tell what each one is: spending, a
refund, a reimbursement, an own or savings transfer, salary or extra income.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Set
from dataclasses import dataclass
from datetime import date, timedelta
import hashlib
import re
from typing import Any

from .dates import as_booked, find_made, made_day, made_on
from .kinds import DEFAULT_CURRENCY, SPEND_KINDS, money
from .labels import CLAIM_WORDS, SALARY_WORDS
from .merchants import SAVINGS_RE, clean_name, person_key, savings_key, savings_number, shop_name
from .redact import redact
from .rules import FALLBACK_CATEGORY, Rules, matches_any

# Words in an incoming payment's description that mark it as salary.
DEFAULT_SALARY_KEYWORDS = "salaris, loon, salary, wage, payroll"


# --- transactions ------------------------------------------------------------------


def _signed_amount(raw: dict[str, Any]) -> float | None:
    """Negative for money out. The indicator decides; without one, the bank's own sign."""
    try:
        value = float((raw.get("transaction_amount") or {})["amount"])
    except KeyError, TypeError, ValueError:
        return None
    indicator = raw.get("credit_debit_indicator")
    if indicator == "DBIT":
        return -abs(value)
    if indicator == "CRDT":
        return abs(value)
    return value


def iban(value: Any) -> str | None:
    """`nl00 test 0000 0000 01` → `NL00TEST0000000001`; None for anything else."""
    if isinstance(value, str) and (compact := value.replace(" ", "").upper()):
        return compact
    return None


def _iban(identification: Any) -> str | None:
    return iban(identification.get("iban")) if isinstance(identification, dict) else None


def _party(raw: dict[str, Any], key: str) -> str:
    party = raw.get(key)
    if isinstance(party, dict) and isinstance(party.get("name"), str):
        return party["name"].strip()
    return ""


def normalize(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Enable Banking transaction → the compact form we store.

    Keys: `d` booking date (ISO), `a` signed amount (negative = money out),
    `shop` counterparty name, `text` description, `iban` counterparty IBAN,
    `mcc` merchant category code, and when it is known `made`, the day it was made,
    with `t`, the time (`HH:MM`) on that day. Only booked transactions are kept:
    pending ones reappear later as booked with another id and would be counted twice.
    """
    status = raw.get("status")
    if status not in (None, "BOOK"):
        return None
    amount = _signed_amount(raw)
    day = raw.get("booking_date") or raw.get("value_date") or raw.get("transaction_date")
    if amount is None or not isinstance(day, str) or len(day) < 10:
        return None
    if amount < 0:
        shop, counter_iban = _party(raw, "creditor"), _iban(raw.get("creditor_account"))
    else:
        shop, counter_iban = _party(raw, "debtor"), _iban(raw.get("debtor_account"))
    info = raw.get("remittance_information") or []
    if isinstance(info, str):
        info = [info]
    text = " ".join(str(i) for i in info if i).strip()
    if not shop:
        # Card payments at some banks only carry the merchant in the description.
        shop = text[:60]
    tx = {
        "d": day[:10],
        "a": money(amount),
        "shop": shop[:80],
        "text": text[:200],
        "iban": counter_iban,
        "mcc": raw.get("merchant_category_code"),
    }
    if (made := find_made(text, day[:10], raw)) is not None:
        tx["made"] = made[0].isoformat()
        if made[1]:
            tx["t"] = made[1]
    return tx


def _entry_reference(raw: dict[str, Any]) -> str | None:
    value = raw.get("entry_reference")
    return value if isinstance(value, str) and value else None


def transaction_key(raw: dict[str, Any], tx: dict[str, Any]) -> str:
    """`entry_reference` (stable per account), else a content hash.

    Not `transaction_id`: Enable Banking says it may change between reads. The hash has
    the booking date and not `made`, or a payment that gets one later would be a new one.
    """
    if ref := _entry_reference(raw):
        return f"id:{ref}"
    digest = hashlib.sha256(
        "|".join(str(tx.get(k)) for k in ("d", "a", "shop", "text", "iban")).encode()
    ).hexdigest()[:24]
    return f"h:{digest}"


def read_batch(raws: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], set[str]]:
    """One read of an account → (transactions by key, keys it reports as cancelled).

    The keys are stable across reads, so storing a batch over what's stored adds
    nothing twice. Two genuinely identical transactions without bank ids in one
    read (two coffees, same price, same day) keep both: the second gets `#2`.
    """
    rows: dict[str, dict[str, Any]] = {}
    cancelled: set[str] = set()
    seen_in_batch: dict[str, int] = {}
    for raw in raws:
        if raw.get("status") == "CNCL" and (ref := _entry_reference(raw)):
            cancelled.add(f"id:{ref}")
            continue
        tx = normalize(raw)
        if tx is None:
            continue
        key = transaction_key(raw, tx)
        if key.startswith("h:"):
            n = seen_in_batch.get(key, 0) + 1
            seen_in_batch[key] = n
            if n > 1:
                key = f"{key}#{n}"
        rows[key] = tx
    for key in cancelled:
        rows.pop(key, None)
    return rows, cancelled


def pending(raws: list[dict[str, Any]]) -> dict[str, Any]:
    """How many payments the bank hasn't booked yet, and which fields they have: names
    only, to see what banks send."""
    found = [raw for raw in raws if raw.get("status") == "PDNG"]
    fields: set[str] = set()
    for raw in found:
        for name, value in raw.items():
            if value is not None:
                fields.add(name)
            if isinstance(value, dict):
                fields.update(f"{name}.{part}" for part in value if value[part] is not None)
    return {"count": len(found), "fields": sorted(fields)}


def pending_out(raws: list[dict[str, Any]]) -> list[float]:
    """The amounts of the payments out it hasn't booked yet, as positive numbers."""
    amounts = [_signed_amount(raw) for raw in raws if raw.get("status") == "PDNG"]
    return [money(-amount) for amount in amounts if amount is not None and amount < 0]


# --- views for the sensors -----------------------------------------------------------


@dataclass(slots=True)
class Classified:
    """Every transaction of the current accounts, with what it means."""

    key: str
    tx: dict[str, Any]
    kind: (
        str  # "spend" | "refund" | "reimbursement" | "own" | "savings" | "salary" | "extra_income"
    )
    category: str | None
    source: str = "rule"  # or "override": the category was set by hand


REFUND_DAYS = 120  # a refund comes from a counterparty paid within this many days
REVERSAL_DAYS = 7  # or reverses a payment of the same amount this recently


def is_claim(tx: Mapping[str, Any]) -> bool:
    """Whether the text says an expense claim is paid back, and not that it's the salary."""
    text = {"text": tx.get("text")}
    return matches_any(text, CLAIM_WORDS) and not matches_any(text, SALARY_WORDS)


def counterparty(tx: Mapping[str, Any]) -> str:
    return tx.get("iban") or clean_name(shop_name(tx)).lower()


def _refunds_or_reimbursements(items: list[Classified]) -> list[Classified]:
    paid: dict[str, list[date]] = {}
    amounts: dict[float, list[date]] = {}
    for item in items:
        if item.kind == "spend":
            day = made_day(item.tx)
            paid.setdefault(counterparty(item.tx), []).append(day)
            amounts.setdefault(money(-item.tx["a"]), []).append(day)
    out = []
    for item in items:
        if item.kind != "refund":
            out.append(item)
            continue
        day, booked = made_day(item.tx), date.fromisoformat(item.tx["d"])
        # Up to its booking: a payment only known by its booking can be from before it.
        same_party = any(
            d <= booked and (day - d).days <= REFUND_DAYS
            for d in paid.get(counterparty(item.tx), ())
        )
        reversal = any(
            d <= booked and (day - d).days <= REVERSAL_DAYS
            for d in amounts.get(money(item.tx["a"]), ())
        )
        out.append(
            item
            if same_party or reversal
            else Classified(item.key, item.tx, "reimbursement", item.category)
        )
    return out


def override(item: Classified, category: str) -> Classified:
    """A category set by hand wins over the rules: money out is spending in it,
    money in a refund to it."""
    return Classified(
        item.key, item.tx, "spend" if item.tx["a"] < 0 else "refund", category, "override"
    )


@dataclass(slots=True, frozen=True)
class Sorting:
    """What the kind and category of a payment depend on, besides the payment."""

    rules: Rules
    own_ibans: Set[str]
    salary_keywords: tuple[str, ...]
    savings_ibans: frozenset[str] = frozenset()
    savings_keys: frozenset[str] = frozenset()
    savings_pattern: re.Pattern[str] = SAVINGS_RE
    own_names: tuple[str, ...] = ()
    own_people: frozenset[str] = frozenset()

    def sort(self, key: str, tx: dict[str, Any]) -> Classified:
        """On its own: whether money back is a refund depends on the other payments."""
        counter = tx.get("iban")
        number = savings_number(tx, self.savings_pattern)
        if (counter and counter in self.savings_ibans) or (
            number and savings_key(number) in self.savings_keys
        ):
            return Classified(key, tx, "savings", None)
        if (counter and counter in self.own_ibans) or number or matches_any(tx, self.own_names):
            return Classified(key, tx, "own", None)
        if self.own_people and person_key(tx.get("shop")) in self.own_people:
            return Classified(key, tx, "own", None)
        if tx["a"] < 0:
            return Classified(key, tx, "spend", self.rules.categorize(tx))
        if matches_any(tx, self.salary_keywords):
            if is_claim(tx):
                # On its booking date like a salary, so no period gets another total.
                late = tx.get("made") not in (None, tx["d"])
                return Classified(key, as_booked(tx) if late else tx, "extra_income", None)
            return Classified(key, tx, "salary", None)
        category = self.rules.categorize(tx)
        if category != FALLBACK_CATEGORY:
            # Money back from a shop we'd count as spending: a refund.
            return Classified(key, tx, "refund", category)
        return Classified(key, tx, "extra_income", None)


class Sorted:
    """The payments as they were sorted, so only new and changed ones are sorted again.
    Another `Sorting` starts over."""

    def __init__(self) -> None:
        self._by: Sorting | None = None
        self._known: dict[str, Classified] = {}

    def items(self, transactions: Mapping[str, dict[str, Any]], by: Sorting) -> list[Classified]:
        if by != self._by:
            self._by, self._known = by, {}
        out = []
        for key, tx in transactions.items():
            item = self._known.get(key)
            if item is None or (item.tx is not tx and item.tx != tx):
                item = self._known[key] = by.sort(key, tx)
            out.append(item)
        return out


def classify(
    transactions: Mapping[str, dict[str, Any]],
    *,
    rules: Rules,
    own_ibans: Set[str],
    salary_keywords: Iterable[str],
    savings_ibans: frozenset[str] = frozenset(),
    savings_keys: frozenset[str] = frozenset(),
    savings_pattern: re.Pattern[str] = SAVINGS_RE,
    own_names: Iterable[str] = (),
    own_people: Iterable[str] = (),
    known: Sorted | None = None,
) -> list[Classified]:
    """Tell spending, refunds, own transfers, salary and extra income apart.
    `own_names` are counterparties that are the household's own (a wallet,
    another bank) by name: money to and from them is `own`, never spending.
    `own_people` are members' full names (`person_key`), compared with the
    counterparty only: others put them in their descriptions too.

    Money in that matches a category is a `refund` only when it comes from a
    counterparty that was paid before (within `REFUND_DAYS`) or reverses a
    payment of the same amount (within `REVERSAL_DAYS`); otherwise it's a
    `reimbursement`: a friend paying their share keeps the category for reporting
    but isn't taken off the spending.

    Transfers to or from the savings account of the goal (`savings_ibans` for a
    linked one, `savings_keys` for one only known from transfers) are `savings`;
    other own accounts, including any savings account a transfer names (found
    with `savings_pattern`), are `own`. Neither is spending or income.

    `known` keeps what was sorted for the next time.
    """
    by = Sorting(
        rules,
        frozenset(own_ibans),
        tuple(salary_keywords),
        savings_ibans,
        savings_keys,
        savings_pattern,
        tuple(own_names),
        frozenset(own_people),
    )
    return _refunds_or_reimbursements((known or Sorted()).items(transactions, by))


def category_totals(
    classified: list[Classified],
    categories: list[str],
    start: date,
    end: date,
    accounts: Mapping[str, str | None] | None = None,
) -> dict[str, dict[str, Any]]:
    """Per category: spent in [start, end) and the transactions behind it;
    `accounts` names the account of each transaction key."""
    lo, hi = start.isoformat(), end.isoformat()
    result: dict[str, dict[str, Any]] = {c: {"total": 0.0, "transactions": []} for c in categories}
    for item in sorted(classified, key=lambda c: (made_on(c.tx), c.key)):
        if item.kind not in SPEND_KINDS or not lo <= made_on(item.tx) < hi:
            continue
        bucket = result.setdefault(
            item.category or FALLBACK_CATEGORY, {"total": 0.0, "transactions": []}
        )
        amount = -item.tx["a"]  # spending positive, refunds negative
        bucket["total"] += amount
        bucket["transactions"].append(
            {
                "date": made_on(item.tx),
                "amount": money(amount),
                "shop": redact(shop_name(item.tx)),
                "kind": "expense",
                "account": (accounts or {}).get(item.key),
            }
        )
    for bucket in result.values():
        bucket["total"] = money(bucket["total"])
    return result


def pick_balance(balances: list[dict[str, Any]]) -> tuple[float, str, str | None] | None:
    """(amount, currency, type). Booked before available (available can include the overdraft), current first."""
    order = ("ITBD", "CLBD", "XPCD", "ITAV", "CLAV", "OPBD", "OPAV", "INFO", "OTHR")
    ranked = sorted(
        balances,
        key=lambda b: order.index(b.get("balance_type")) if b.get("balance_type") in order else 99,
    )
    for balance in ranked:
        amount = balance.get("balance_amount") or {}
        try:
            return (
                float(amount["amount"]),
                str(amount.get("currency") or DEFAULT_CURRENCY),
                balance.get("balance_type"),
            )
        except KeyError, TypeError, ValueError:
            continue
    return None


def fetch_window(today: date, last_sync: date | None, history_days: int) -> tuple[date, bool]:
    """(date_from, longest) for the next transactions fetch.

    The first fetch asks for as much history as the bank gives (up to
    `history_days`); later ones only re-read the last week, which also catches
    transactions a bank books a few days late.
    """
    if last_sync is None:
        return today - timedelta(days=history_days), True
    return min(last_sync, today) - timedelta(days=7), False
