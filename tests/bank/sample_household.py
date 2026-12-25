"""Another made-up household, with round figures to check the savings, the previews
and the insights against: Sam and Robin at Example Bank on Monday 3 March 2031.

Sam is paid on the 21st and is the main earner, Robin on the 28th. Both get 87 from
the Tax Office, Robin's again on 7 March. They saved 750 on 3 February and 250 in
this period, towards 12,000 on 30 September. Their bills are added by hand; the rent
is paid in two halves. Every name, number and amount is invented.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant

from .conftest import bank_entry, household_mock, sub
from .household_data import raw

NOW = "2031-03-03T12:00:00-08:00"  # noon in the time zone of the tests
IBANS = {
    name: f"NL00TEST00000001{n:02d}"
    for n, name in enumerate(("sam", "robin", "joint", "savings"), 1)
}
BALANCES = {"uid-sam": 236.15, "uid-robin": 470.44, "uid-joint": 1412.30, "uid-savings": 7450.0}
GOAL = {
    "savings_account": "hash-savings",
    "goal_amount": 12_000,
    "goal_date": "2031-09-30",
    "main_earner": "Sam",
}

# (name, whose, day of the month, amount, what the payment says)
BILLS = (
    ("Polder Water", "Sam", 28, 31.0, "Water"),
    ("Blinkfone", "Robin", 1, 24.0, "Phone"),
    ("Haven Insurance", None, 5, 118.4, "Insurance"),
    ("Landlord Co", None, 7, 422.5, "Huur"),
    ("Landlord Co", None, 7, 422.5, "Huur"),
    ("Gridline Energy", None, 12, 96.2, "Energy"),
    ("Streamly", "Sam", 16, 8.99, "Films"),
    ("Example Bank", None, 17, 3.45, "Account fee"),
    ("Example Bank", "Sam", 18, 2.95, "Account fee"),
)
WEEK = (
    91.45,
    139.55,
    28.75,
    38.40,
    46.18,
    50.90,
    83.30,
)  # the last seven days, 24 February to 2 March
# Before that: two full pay periods of 90 a day, and the first days of this one.
SPENT = {
    **{date(2030, 12, 20) + timedelta(days=n): 126.5 for n in range(42)},
    date(2031, 1, 31): 128.58,
    date(2031, 2, 5): 108.42,
    date(2031, 2, 14): 120.0,
    date(2031, 2, 21): 150.0,
    date(2031, 2, 22): 150.0,
    date(2031, 2, 23): 149.43,
    **{date(2031, 2, 24) + timedelta(days=n): amount for n, amount in enumerate(WEEK)},
}


def account(name: str, kind: str = "CACC") -> dict[str, Any]:
    return {
        "uid": f"uid-{name}",
        "identification_hash": f"hash-{name}",
        "account_id": {"iban": IBANS[name]},
        "cash_account_type": kind,
        "currency": "EUR",
        "product": name.capitalize(),
    }


def payments() -> dict[str, list[dict[str, Any]]]:
    sam = [
        raw(1710, day, "Harbor Cafe", text="Wages")
        for day in ("2030-12-20", "2031-01-21", "2031-02-21")
    ]
    sam += [raw(87, day, "Tax Office") for day in ("2031-01-21", "2031-02-21")]
    robin = [
        raw(1960, day, "Northwind Ltd", text="Wages")
        for day in ("2030-12-27", "2031-01-28", "2031-02-28")
    ]
    robin += [raw(87, day, "Tax Office") for day in ("2031-01-07", "2031-02-07")]
    joint = [raw(36.5, "2031-02-26", "Riverside Thrift")]
    joint += [raw(-amount, day.isoformat(), "Daily Basket") for day, amount in SPENT.items()]
    savings = []
    for day, amount in (("2031-02-03", 750), ("2031-02-26", 250)):
        joint.append(raw(-amount, day, "To savings", iban=IBANS["savings"]))
        savings.append(raw(amount, day, "From joint", iban=IBANS["joint"]))
    found = {"uid-sam": sam, "uid-robin": robin, "uid-joint": joint, "uid-savings": savings}
    for n, (name, owner, day, amount, text) in enumerate(BILLS):
        paid = raw(-amount, f"2031-02-{day:02d}", name, text=text, ref=f"bill-{n}")
        found[f"uid-{(owner or 'joint').lower()}"].append(paid)
    return found


def balances(change: dict[str, float] | None = None) -> dict[str, list[dict[str, Any]]]:
    """The bank's answer per account, with `change` on top."""
    return {
        uid: [
            {
                "balance_type": "CLBD",
                "balance_amount": {"amount": f"{amount + (change or {}).get(uid, 0):.2f}"},
            }
        ]
        for uid, amount in BALANCES.items()
    }


def add_entries(hass: HomeAssistant, pem: str) -> MockConfigEntry:
    """The household and its two banks, set up by setting up the one returned."""
    bills = [
        sub("fixed_cost", name, match=name, day=day, amount=amount, owner=owner)
        for name, owner, day, amount, _ in BILLS
    ]
    household_mock(hass, GOAL, bills)
    first = bank_entry(
        "sam", "Example Bank, Sam", [account("sam"), account("joint"), account("savings", "SVGS")], pem,
        person_name="Sam", account_roles={"hash-joint": "joint"}, income_match="harbor cafe", payday_day=21,
        allowance_match="tax office", allowance_day=21,
    )  # fmt: skip
    second = bank_entry(
        "robin", "Example Bank, Robin", [account("robin")], pem,
        person_name="Robin", income_match="northwind", payday_day=28, allowance_match="tax office", allowance_day=7,
    )  # fmt: skip
    for entry in (first, second):
        entry.add_to_hass(hass)
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "valid_until": "2031-08-01T00:00:00+00:00"}
        )
    return first
