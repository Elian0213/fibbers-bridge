"""Two people with a fixed cost at the same company: whose payment pays which cost, and which
account a cost that is still open comes from."""

from __future__ import annotations

from datetime import date
from types import MappingProxyType
from typing import Any

import pytest

from custom_components.fibbers_bridge.finance import fixed_costs as fc
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant

from . import sample_household as sample
from .conftest import household, setup
from .household_data import raw

INSURER = "Harbour Health"
NAMES = {
    "Sam first": ("A Sam", "B Robin"),
    "Robin first": ("B Sam", "A Robin"),
    "the same": ("Health", "Health"),
}
Payment = tuple[str, str, float]  # (who, day, amount)
LAST_MONTH: list[Payment] = [("Sam", "2031-01-24", 150), ("Robin", "2031-01-27", 140)]


def debits(paid: list[Payment], today: str) -> list[fc.Debit]:
    return [
        fc.Debit(
            f"{n}",
            date.fromisoformat(day),
            amount,
            INSURER,
            "harbour health",
            who if who != "Joint" else None,
            who,
        )
        for n, (who, day, amount) in enumerate(paid)
        if day <= today
    ]


def found(
    paid: list[Payment],
    today: str,
    costs: tuple[tuple[str | None, int, float], ...] = (("Sam", 24, 150), ("Robin", 27, 140)),
    names: tuple[str, ...] = NAMES["the same"],
) -> dict[str | None, tuple[str, str | None]]:
    """{owner: (status, the account it comes from, or that paid it)} of the period from 21 February."""
    now, rows = date.fromisoformat(today), debits(paid, today)
    added = tuple(fc.FixedCost(name, *cost, match=INSURER) for name, cost in zip(names, costs))
    dues = fc.schedule(
        fc.apply([], fc.Edits(added=added), rows, today=now),
        rows,
        date(2031, 2, 21),
        date(2031, 3, 20),
        now,
    )
    by_key = {row.key: row for row in rows}
    paying = [due.paid_key for due in dues if due.paid_key]
    assert len(paying) == len(set(paying))  # one payment never pays two costs
    return {
        due.cost.owner: (
            due.status,
            by_key[due.paid_key].account if due.paid_key else due.cost.account,
        )
        for due in dues
    }


each_name = pytest.mark.parametrize("names", NAMES.values(), ids=NAMES)


@each_name
@pytest.mark.parametrize("robins", [140, 150], ids=["another amount", "the same amount"])
def test_somebody_elses_payment_leaves_a_cost_open(names: tuple[str, str], robins: float) -> None:
    before = [("Sam", "2031-01-24", 150), ("Robin", "2031-01-27", robins)]
    costs = (("Sam", 24, 150), ("Robin", 27, robins))
    paid = [*before, ("Sam", "2031-02-24", 150), ("Robin", "2031-02-27", robins)]
    assert found(paid, "2031-02-23", costs, names) == {
        "Sam": ("open", "Sam"),
        "Robin": ("open", "Robin"),
    }
    assert found(paid, "2031-02-25", costs, names) == {
        "Sam": ("paid", "Sam"),
        "Robin": ("open", "Robin"),
    }
    assert found(paid, "2031-02-28", costs, names) == {
        "Sam": ("paid", "Sam"),
        "Robin": ("paid", "Robin"),
    }


@each_name
def test_the_later_one_pays_first(names: tuple[str, str]) -> None:
    paid = [*LAST_MONTH, ("Robin", "2031-02-23", 140)]
    assert found(paid, "2031-02-25", names=names) == {
        "Sam": ("open", "Sam"),
        "Robin": ("paid", "Robin"),
    }


@each_name
@pytest.mark.parametrize("robins", [140, 150], ids=["another amount", "the same amount"])
def test_one_person_pays_both_once(names: tuple[str, str], robins: float) -> None:
    paid = [*LAST_MONTH, ("Sam", "2031-02-24", robins), ("Sam", "2031-02-25", 150)]
    costs = (("Sam", 24, 150), ("Robin", 27, robins))
    assert found(paid, "2031-02-25", costs, names) == {
        "Sam": ("paid", "Sam"),
        "Robin": ("paid", "Sam"),
    }


def test_the_closest_amount_goes_before_the_closest_day() -> None:
    paid = [*LAST_MONTH, ("Sam", "2031-02-24", 140), ("Sam", "2031-02-26", 150)]
    rows = debits(paid, "2031-02-28")
    added = tuple(
        fc.FixedCost("Health", *cost, match=INSURER)
        for cost in (("Sam", 24, 150), ("Robin", 27, 140))
    )
    now = date(2031, 2, 28)
    dues = fc.schedule(
        fc.apply([], fc.Edits(added=added), rows, today=now),
        rows,
        date(2031, 2, 21),
        date(2031, 3, 20),
        now,
    )
    assert {due.cost.owner: due.paid_amount for due in dues} == {"Sam": 150, "Robin": 140}


@each_name
@pytest.mark.parametrize(
    ("extra", "status"),
    [(20, "open"), (97.99, "open"), (98.01, "paid"), (181.99, "paid"), (182.01, "open")],
    ids=[
        "an extra 20",
        "just under 30% less",
        "just within 30% less",
        "just within 30% more",
        "just over 30% more",
    ],
)
def test_what_is_left_of_somebody_with_a_cost_there_pays_about_your_amount(
    names: tuple[str, str], extra: float, status: str
) -> None:
    paid = [*LAST_MONTH, ("Sam", "2031-02-24", 150), ("Sam", "2031-02-25", extra)]
    assert found(paid, "2031-02-25", names=names)["Robin"][0] == status


@each_name
def test_the_month_goes_before_the_amount(names: tuple[str, str]) -> None:
    """Robin's 140 is due on the 1st: 140 on 14 October was for October, 150 on 3 November for November."""
    paid = [("Robin", "2030-10-14", 140), ("Sam", "2030-10-24", 150), ("Robin", "2030-11-03", 150)]
    rows, now = debits(paid, "2030-11-05"), date(2030, 11, 5)
    costs = [
        fc.FixedCost(name, *cost, match=INSURER)
        for name, cost in zip(names, (("Sam", 24, 150), ("Robin", 1, 140)))
    ]
    added = fc.apply([], fc.Edits(added=tuple(costs)), rows, today=now)
    dues = fc.schedule(added, rows, date(2030, 10, 21), date(2030, 11, 20), now)
    robins = [
        (due.day.isoformat(), due.paid_on and due.paid_on.isoformat(), due.amount)
        for due in dues
        if due.cost.owner == "Robin"
    ]
    assert robins == [("2030-11-01", "2030-11-03", 150)]


@each_name
def test_a_payment_for_another_month_does_not_pay_yours(names: tuple[str, str]) -> None:
    """Sam's of 5 February is within three weeks of Robin's 20th, and belongs to Sam's 5th."""
    paid = [("Robin", "2031-01-20", 140), ("Sam", "2031-02-05", 150)]
    rows, now = debits(paid, "2031-02-25"), date(2031, 2, 25)
    costs = [
        fc.FixedCost(name, *cost, match=INSURER)
        for name, cost in zip(names, (("Sam", 5, 150), ("Robin", 20, 140)))
    ]
    added = fc.apply([], fc.Edits(added=tuple(costs)), rows, today=now)
    dues = fc.schedule(added, rows, date(2031, 2, 21), date(2031, 3, 20), now)
    robins = [
        (due.day.isoformat(), due.status, due.cost.account)
        for due in dues
        if due.cost.owner == "Robin"
    ]
    assert robins == [("2031-02-20", "late", "Robin"), ("2031-03-20", "open", "Robin")]


@each_name
@pytest.mark.parametrize("today", ["2031-03-03", "2031-03-04", "2031-03-11"])
def test_a_late_cost_stays_on_its_owners_account(names: tuple[str, str], today: str) -> None:
    paid = [*LAST_MONTH, ("Sam", "2031-02-24", 150), ("Robin", "2031-03-12", 140)]
    assert found(paid, today, names=names) == {"Sam": ("paid", "Sam"), "Robin": ("late", "Robin")}
    assert found(paid, "2031-03-12", names=names) == {
        "Sam": ("paid", "Sam"),
        "Robin": ("paid", "Robin"),
    }


@each_name
def test_a_cost_that_moved_comes_from_where_it_was_paid_last(names: tuple[str, str]) -> None:
    paid = [
        ("Sam", "2030-12-24", 150), ("Robin", "2030-12-27", 140),
        ("Sam", "2031-01-24", 150), ("Sam", "2031-01-27", 140),
        ("Sam", "2031-02-24", 150), ("Robin", "2031-02-27", 140),
    ]  # fmt: skip
    assert found(paid, "2031-02-25", names=names)["Robin"] == ("open", "Sam")
    # Paid by its owner again: back to that account.
    assert found(paid, "2031-02-28", names=names)["Robin"] == ("paid", "Robin")


def test_costs_without_an_owner_stay_as_they_are() -> None:
    """The nearest payment, the first name first."""
    paid = [("Joint", "2031-02-24", 150), ("Joint", "2031-02-25", 140)]
    rows, now = debits(paid, "2031-02-25"), date(2031, 2, 25)
    added = (
        fc.FixedCost("A", None, 27, 150, match=INSURER),
        fc.FixedCost("B", None, 24, 140, match=INSURER),
    )
    dues = fc.schedule(
        fc.apply([], fc.Edits(added=added), rows, today=now),
        rows,
        date(2031, 2, 21),
        date(2031, 3, 20),
        now,
    )
    assert {due.cost.name: due.paid_amount for due in dues} == {"A": 140, "B": 150}


# --- the household ------------------------------------------------------------------------


async def start(
    hass,
    pem,
    client,
    freezer,
    monkeypatch,
    today: str,
    paid: list[Payment],
    names,
    robins: float = 140,
) -> None:
    """Sam and Robin each have 100, and nothing else that is still to come from their account."""
    freezer.move_to(f"{today}T12:00:00-08:00")
    monkeypatch.setattr(sample, "BILLS", [bill for bill in sample.BILLS if bill[1] is None])
    rows = {
        uid: [tx for tx in txs if tx["booking_date"] <= today]
        for uid, txs in sample.payments().items()
    }
    for who, day, amount in paid:
        if day <= today:
            rows[f"uid-{who.lower()}"].append(
                raw(-amount, day, INSURER, ref=f"{who}-{day}-{amount}")
            )
    client.transactions = rows
    client.balances = sample.balances({"uid-sam": 100 - 236.15, "uid-robin": 100 - 470.44})
    first = sample.add_entries(hass, pem)
    for name, (who, day, amount) in zip(names, (("Sam", 24, 150), ("Robin", 27, robins))):
        data: dict[str, Any] = {
            "match": INSURER,
            "day": day,
            "amount": amount,
            "owner": who,
            "ignore": False,
        }
        hass.config_entries.async_add_subentry(
            household(hass),
            ConfigSubentry(
                data=MappingProxyType(data), subentry_type="fixed_cost", title=name, unique_id=None
            ),
        )
    await setup(hass, first)


def asked(hass: HomeAssistant) -> dict[str, tuple[str, float]]:
    rows = hass.states.get("sensor.household_savings").attributes["moves"]
    return {
        one["account"]: (one["date"], one["amount"])
        for one in rows
        if one["account"] in ("Sam", "Robin")
    }


def per_day(hass: HomeAssistant) -> float:
    return hass.states.get("sensor.household_day_budget").attributes["today"]["budget"]


@each_name
@pytest.mark.parametrize(("robins", "short", "budget"), [(140, 40, 84.46), (150, 50, 84.04)])
async def test_the_name_never_decides(
    hass: HomeAssistant,
    pem: str,
    fake_client,
    freezer,
    monkeypatch,
    names,
    robins: float,
    short: float,
    budget: float,
) -> None:
    paid = [("Sam", "2031-01-24", 150), ("Robin", "2031-01-27", robins), ("Sam", "2031-02-24", 150)]
    await start(hass, pem, fake_client, freezer, monkeypatch, "2031-02-25", paid, names, robins)
    assert (asked(hass), per_day(hass)) == ({"Robin": ("2031-02-26", short)}, budget)


@each_name
async def test_the_moves_when_the_later_one_paid_first(
    hass, pem: str, fake_client, freezer, monkeypatch, names
) -> None:
    paid = [*LAST_MONTH, ("Robin", "2031-02-23", 140)]
    await start(hass, pem, fake_client, freezer, monkeypatch, "2031-02-23", paid, names)
    assert asked(hass) == {"Sam": ("2031-02-23", 50)}


@each_name
async def test_the_moves_when_one_person_paid_both(
    hass, pem: str, fake_client, freezer, monkeypatch, names
) -> None:
    paid = [*LAST_MONTH, ("Sam", "2031-02-24", 150), ("Sam", "2031-02-24", 140)]
    await start(hass, pem, fake_client, freezer, monkeypatch, "2031-02-25", paid, names)
    assert asked(hass) == {}


@each_name
@pytest.mark.parametrize(
    ("today", "short"),
    [
        ("2031-03-04", {"Robin": ("2031-03-04", 40)}),
        ("2031-03-11", {"Robin": ("2031-03-11", 40)}),
        ("2031-03-12", {}),
    ],
)
async def test_the_moves_of_a_late_cost(
    hass, pem: str, fake_client, freezer, monkeypatch, names, today: str, short
) -> None:
    paid = [*LAST_MONTH, ("Sam", "2031-02-24", 150), ("Robin", "2031-03-12", 140)]
    await start(hass, pem, fake_client, freezer, monkeypatch, today, paid, names)
    assert asked(hass) == short


@each_name
async def test_the_moves_of_a_cost_that_moved(
    hass, pem: str, fake_client, freezer, monkeypatch, names
) -> None:
    paid = [
        ("Robin", "2030-12-27", 140),
        ("Sam", "2031-01-24", 150),
        ("Sam", "2031-01-27", 140),
        ("Sam", "2031-02-24", 150),
    ]
    await start(hass, pem, fake_client, freezer, monkeypatch, "2031-02-25", paid, names)
    assert asked(hass) == {"Sam": ("2031-02-26", 40)}
