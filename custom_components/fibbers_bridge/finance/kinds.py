"""What a classified transaction is, and the amounts the views share."""

from __future__ import annotations

from math import floor

KINDS = ("spend", "refund", "reimbursement", "own", "savings", "salary", "extra_income")
SPEND_KINDS = ("spend", "refund")  # spending: money out positive, refunds negative
INCOME_KINDS = ("salary", "extra_income")
# A rule category people used to keep savings transfers out of spending; never spending.
SAVINGS_CATEGORY = "sparen"
DEFAULT_CURRENCY = "EUR"


def money(amount: float) -> float:
    """In cents. Also before a sum is divided: added up in another order it can be a hair off, and
    half a cent then rounds the other way."""
    return round(amount, 2) + 0.0  # never -0.0


def euros(amount: float) -> int:
    """Whole euros as the cards round them: a half goes up."""
    return floor(money(amount) + 0.5)
