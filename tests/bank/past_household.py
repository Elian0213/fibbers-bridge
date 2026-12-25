"""The household of `data/past_accounts.json` as its banks give it: thirteen pay periods up
to Monday 3 March 2031. Sam is paid on the 21st, Robin on the 28th, and both get 87 from the
Tax Office. They save on Trip pot. Every name, number and amount is invented.
"""

from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
from typing import Any

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant

from .conftest import bank_entry, household_mock, sub
from .household_data import raw

EXAMPLES = json.loads(
    (Path(__file__).parent / "data" / "past_accounts.json").read_text(encoding="utf-8")
)
NOW = "2031-03-03T12:00:00-08:00"  # noon in the time zone of the tests
IBANS = {
    name: f"NL00TEST00000002{n:02d}"
    for n, name in enumerate(("sam", "robin", "joint", "savings"), 1)
}
BALANCES = {"uid-sam": 236.0, "uid-robin": 470.0, "uid-joint": 1412.0, "uid-savings": 7450.0}
# {category: (its key, the shop of the finished periods, the shops it's known by)}
CATEGORIES = {
    "Rent": ("wonen", "Landlord Co", ("landlord co",)),
    "Groceries": ("boodschappen", "Fresh Corner", ("fresh corner", "daily basket")),
    "Utilities": ("energie_water", "Gridline Energy", ("gridline energy", "polder water")),
    "Shopping": ("winkelen", "Gadget Hub", ("gadget hub", "bookworm")),
    "Transport": ("vervoer", "Metro Card", ("metro card", "fuel stop")),
    "Eating out": ("eten_buiten", "Noodle Bar", ("noodle bar", "pizza planet", "taco stand")),
    "Hobbies": ("hobby", "Climb Hall", ("climb hall",)),
    "Other": ("overig", "Corner Kiosk", ()),
}
REGULAR = 1710 + 1960 + 87 + 87  # what comes in every period
UID = {"Sam": "uid-sam", "Robin": "uid-robin", "Joint": "uid-joint", "Trip pot": "uid-savings"}


def account(name: str, kind: str = "CACC") -> dict[str, Any]:
    return {
        "uid": f"uid-{name}",
        "identification_hash": f"hash-{name}",
        "account_id": {"iban": IBANS[name]},
        "cash_account_type": kind,
        "currency": "EUR",
        "product": name.capitalize(),
    }


def at(tx: dict[str, Any], day: str, time: str | None) -> dict[str, Any]:
    """With the moment it was made, as some banks give it."""
    return {**tx, "transaction_datetime": f"{day}T{time}:00"} if time else tx


def transfer(
    source: str,
    to: str,
    amount: float,
    day: str,
    *,
    text: str = "",
    time: str | None = None,
    booked: str | None = None,
    ref: str = "",
) -> dict[str, dict[str, Any]]:
    """Both sides of a move, per account; `booked` is the day it arrives when that is a later one."""
    ref = ref or f"{source}-{to}-{day}-{amount}"
    left = raw(-amount, day, to, text=text, iban=IBANS[UID[to][4:]], ref=f"{ref}-left")
    arrived = raw(
        amount, booked or day, source, text=text, iban=IBANS[UID[source][4:]], ref=f"{ref}-arrived"
    )
    return {UID[source]: at(left, day, time), UID[to]: at(arrived, booked or day, time)}


def _add(found: dict[str, list[dict[str, Any]]], sides: dict[str, dict[str, Any]]) -> None:
    for uid, tx in sides.items():
        found[uid].append(tx)


def _finished(found: dict[str, list[dict[str, Any]]], period: dict[str, Any]) -> None:
    start = date.fromisoformat(period["start"])
    day = [(start + timedelta(days=n)).isoformat() for n in range(28)]
    found["uid-sam"] += [
        raw(1710, day[0], "Harbor Café", text="Salary"),
        raw(87, day[0], "Tax Office"),
    ]
    found["uid-robin"] += [
        raw(1960, day[7], "Northwind Ltd", text="Salary"),
        raw(87, day[14], "Tax Office"),
    ]
    if more := period["came_in"] - REGULAR:
        # Alex pays a share of the climbing back: no income and no refund.
        name, text = (
            ("Alex", "Climb Hall, my share")
            if period["start"] == "2030-03-21"
            else ("Riverside Thrift", "")
        )
        found["uid-joint"].append(raw(more, day[9], name, text=text))
    for row in period["categories"]:
        _, shop, _ = CATEGORIES[row["category"]]
        found["uid-joint"].append(
            raw(-row["amount"], day[14 if row["category"] == "Rent" else 10], shop)
        )
    if saved := period["saved"]:
        way = ("Joint", "Trip pot") if saved > 0 else ("Trip pot", "Joint")
        _add(found, transfer(*way, abs(saved), day[5]))
    _add(found, transfer("Robin", "Joint", 200, day[6]))


def payments() -> dict[str, list[dict[str, Any]]]:
    """Per account, as the bank returns them."""
    found: dict[str, list[dict[str, Any]]] = {uid: [] for uid in BALANCES}
    for period in EXAMPLES["pay_periods"][:-1]:
        _finished(found, period)
    rows = EXAMPLES["money_flow"]["rows"]
    for n, row in enumerate((*rows["in"], *rows["out"])):
        tx = raw(row["amount"], row["date"], row["shop"], text=row["text"], ref=f"row-{n}")
        found[UID[row["account"]]].append(at(tx, row["date"], row["time"]))
    for row in rows["moved"]:
        _add(
            found,
            transfer(
                row["from"],
                row["to"],
                row["amount"],
                row["date"],
                text=row["text"],
                time=row["time"],
            ),
        )
    return found


def balances() -> dict[str, list[dict[str, Any]]]:
    return {
        uid: [{"balance_type": "CLBD", "balance_amount": {"amount": f"{amount:.2f}"}}]
        for uid, amount in BALANCES.items()
    }


def add_entries(hass: HomeAssistant, pem: str, *, joint_twice: bool = False) -> MockConfigEntry:
    """The household and its two banks, set up by setting up the one returned; with
    `joint_twice` both banks link the joint account."""
    household_mock(
        hass,
        {"savings_account": "hash-savings", "main_earner": "Sam"},
        [
            *(
                sub("category", label, key=key, keywords=list(shops), order=n)
                for n, (label, (key, _, shops)) in enumerate(CATEGORIES.items())
            ),
            sub("savings_account", "Trip pot", account="hash-savings"),
            sub("fixed_cost", "Landlord Co", match="Landlord Co", day=7, amount=845),
        ],
    )
    first = bank_entry(
        "sam", "Example Bank, Sam", [account("sam"), account("joint"), account("savings", "SVGS")], pem,
        person_name="Sam", account_roles={"hash-joint": "joint"}, income_match="harbor café", payday_day=21,
        allowance_match="tax office", allowance_day=21,
    )  # fmt: skip
    second = bank_entry(
        "robin", "Sample Bank, Robin", [account("robin"), *([account("joint")] if joint_twice else [])], pem,
        person_name="Robin", account_roles={"hash-joint": "joint"} if joint_twice else {}, income_match="northwind",
        payday_day=28, allowance_match="tax office", allowance_day=7,
    )  # fmt: skip
    for entry in (first, second):
        entry.add_to_hass(hass)
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "valid_until": "2031-08-01T00:00:00+00:00"}
        )
    return first
