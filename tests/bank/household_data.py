"""A made-up household for the bank tests: two partners at two banks.

Person A banks at Bank A with a current account, the joint account and a savings
account; Person B at Bank B with a current account. Employer A pays Person A on
the 25th (the working day before a weekend or holiday, in December the Friday on
or before the 19th), Employer B pays Person B on the 1st (the working day
before), and an allowance arrives on the 15th. Three months up to Sunday 20
December 2026, with transfers between the partners, to the joint account and to
and from savings. Every name, IBAN and amount is invented.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from custom_components.fibbers_bridge.finance import classify

TODAY = date(2026, 12, 20)

IBAN_A = "NL00TEST0000000001"
IBAN_B = "NL00TEST0000000002"
IBAN_JOINT = "NL00TEST0000000003"
IBAN_SAVINGS = "NL00TEST0000000004"
IBAN_ELSEWHERE = "NL00TEST0000000005"  # Person B's account at a bank that isn't linked
IBAN_LANDLORD = "NL00TEST0000000090"


def _account(name: str, iban: str, kind: str, product: str) -> dict[str, Any]:
    return {
        "uid": f"uid-{name}",
        "identification_hash": f"hash-{name}",
        "account_id": {"iban": iban},
        "cash_account_type": kind,
        "currency": "EUR",
        "product": product,
    }


ACCOUNT_A = _account("a", IBAN_A, "CACC", "Current account")
ACCOUNT_JOINT = _account("joint", IBAN_JOINT, "CACC", "Joint account")
ACCOUNT_SAVINGS = _account("savings", IBAN_SAVINGS, "SVGS", "Savings account")
ACCOUNT_B = _account("b", IBAN_B, "CACC", "Current account")

BALANCES = {"uid-a": 1000.0, "uid-joint": 2500.0, "uid-savings": 5000.0, "uid-b": 800.0}

SALARY_A = ("2026-09-25", "2026-10-23", "2026-11-25", "2026-12-18")
SALARY_B = ("2026-10-01", "2026-10-30", "2026-12-01")
ALLOWANCE = ("2026-10-15", "2026-11-16", "2026-12-15")


def raw(
    amount: float,
    day: str,
    name: str,
    *,
    text: str = "",
    iban: str | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    """An Enable Banking transaction: negative `amount` is money out."""
    out = amount < 0
    side = "creditor" if out else "debtor"
    tx: dict[str, Any] = {
        "entry_reference": ref or f"{name}-{day}-{amount}",
        "transaction_amount": {"currency": "EUR", "amount": f"{abs(amount):.2f}"},
        "credit_debit_indicator": "DBIT" if out else "CRDT",
        "status": "BOOK",
        "booking_date": day,
        side: {"name": name},
        "remittance_information": [text] if text else [],
    }
    if iban:
        tx[f"{side}_account"] = {"iban": iban}
    return tx


def _days(first: str, last: str, step: int) -> list[str]:
    day, end = date.fromisoformat(first), date.fromisoformat(last)
    out = []
    while day <= end:
        out.append(day.isoformat())
        day += timedelta(days=step)
    return out


def transactions() -> dict[str, list[dict[str, Any]]]:
    """Per account uid, as the bank returns them."""
    a = [
        *(raw(3000, d, "Employer A", text="Salary") for d in SALARY_A),
        *(raw(-1500, d, "Person A", iban=IBAN_JOINT, text="To joint") for d in SALARY_A),
        *(raw(-300, d, "Person A", iban=IBAN_SAVINGS, text="To savings") for d in SALARY_A),
        *(
            raw(-130, d, "Insurer", text="Health insurance")
            for d in ("2026-09-28", "2026-10-26", "2026-11-26")
        ),
        *(raw(-25, d, "Phone company") for d in ("2026-10-19", "2026-11-19", "2026-12-19")),
        raw(50, "2026-12-05", "Person B", iban=IBAN_B, text="Concert tickets"),
        raw(-12.5, "2026-12-12", "Cafe"),
        raw(200, "2026-12-19", "Person A", iban=IBAN_SAVINGS, text="From savings"),
        raw(-180, "2026-12-20", "Electronics shop"),
    ]
    savings = [
        *(raw(300, d, "Person A", iban=IBAN_A, text="To savings") for d in SALARY_A),
        raw(-200, "2026-12-19", "Person A", iban=IBAN_A, text="From savings"),
    ]
    b = [
        *(raw(2000, d, "Employer B", text="Salary") for d in SALARY_B),
        *(raw(-1000, d, "Person B", iban=IBAN_JOINT, text="To joint") for d in SALARY_B),
        *(raw(-15, d, "Streaming service") for d in ("2026-10-10", "2026-11-10", "2026-12-10")),
        raw(-50, "2026-12-05", "Person A", iban=IBAN_A, text="Concert tickets"),
        raw(-60, "2026-11-14", "Clothing shop"),
        raw(-100, "2026-12-07", "Person B", iban=IBAN_ELSEWHERE, text="To my other bank"),
    ]
    joint = [
        *(raw(1500, d, "Person A", iban=IBAN_A, text="To joint") for d in SALARY_A),
        *(raw(1000, d, "Person B", iban=IBAN_B, text="To joint") for d in SALARY_B),
        *(raw(300, d, "Allowance office", text="Allowance") for d in ALLOWANCE),
        *(
            raw(-1200, d, "Landlord", iban=IBAN_LANDLORD, text="Rent")
            for d in ("2026-10-02", "2026-11-02", "2026-12-02")
        ),
        *(raw(-110, d, "Energy company") for d in ("2026-10-15", "2026-11-16", "2026-12-15")),
        *(raw(-95, d, "Supermarket") for d in _days("2026-09-26", "2026-12-19", 7)),
        *(raw(-40, d, "Supermarket") for d in _days("2026-09-23", "2026-12-16", 7)),
        raw(-25.4, "2026-12-17", "Pharmacy"),
    ]
    return {"uid-a": a, "uid-savings": savings, "uid-b": b, "uid-joint": joint}


def rows(uid: str) -> dict[str, dict[str, Any]]:
    """One account's transactions as stored: {key: compact transaction}."""
    return classify.read_batch(transactions()[uid])[0]


def balances(uid: str) -> list[dict[str, Any]]:
    """The bank's balances endpoint for one account."""
    amount = f"{BALANCES[uid]:.2f}"
    return [{"balance_type": "CLBD", "balance_amount": {"amount": amount, "currency": "EUR"}}]
