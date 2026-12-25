"""The household's numbers, worked out again from the raw payments.

Everything here is added up from what the bank sends, not with the bridge's own
finance code, and compared with what its sensors and actions say. When two numbers
of the bridge contradict each other, one of them fails here.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.const import DOMAIN
from homeassistant.core import HomeAssistant

from . import household_data as data
from .conftest import NOW, admin_client, bank_entry, household_mock, later, sub, ws_call

TODAY = data.TODAY
PERIOD_START, PERIOD_END = date(2026, 12, 18), date(2027, 1, 24)
GOAL, GOAL_DAY, SAVED = 8000, date(2027, 6, 25), 5000
# Person A's paydays through the goal date, itself a payday.
PAYDAYS = [date(2027, m, d) for m, d in ((1, 25), (2, 25), (3, 25), (4, 23), (5, 25), (6, 25))]
STILL_COMING = 2000 + 300  # Person B on 31 December, the allowance on 15 January
PER_PERIOD = 3000 + 2000 + 300
ON_ACCOUNTS = 1000 + 2500 + 800

INCOME = ("Employer A", "Employer B", "Allowance office")
BILLS = ("Insurer", "Phone company", "Streaming service", "Landlord", "Energy company", "Bank fee")


def payments() -> dict[str, list[dict[str, Any]]]:
    """The made-up household, plus a bank fee taken from every account, interest on the
    savings, a purchase paid from them and a friend paying a share back."""
    found = data.transactions()
    for uid, day in (("uid-a", 11), ("uid-joint", 12), ("uid-b", 14)):
        found[uid] += [data.raw(-4, f"2026-{month}-{day}", "Bank fee") for month in (10, 11, 12)]
    found["uid-savings"] += [
        data.raw(12.5, "2026-11-30", "Example Bank"),
        data.raw(-60, "2026-10-12", "Example Shop"),
    ]
    found["uid-joint"].append(data.raw(15, "2026-10-20", "Friend via Tikkie", text="Dinner"))
    return found


def booked(raw: dict[str, Any]) -> tuple[date, float, str]:
    """(day, signed amount, who)."""
    out = raw["credit_debit_indicator"] == "DBIT"
    amount = float(raw["transaction_amount"]["amount"])
    who = raw["creditor" if out else "debtor"]["name"]
    return date.fromisoformat(raw["booking_date"]), -amount if out else amount, who


def outside(raw: dict[str, Any]) -> bool:
    """With someone else than the household itself."""
    return not booked(raw)[2].startswith("Person ")


CURRENT = [
    booked(raw)
    for uid, rows in payments().items()
    if uid != "uid-savings"
    for raw in rows
    if outside(raw)
]
SAVINGS = [booked(raw)[:2] for raw in payments()["uid-savings"]]
PAID_BACK = "Friend via Tikkie"
SPENDING = [(day, -amount, who) for day, amount, who in CURRENT if who not in (*INCOME, PAID_BACK)]


def bills_due() -> float:
    """Every bill once more after its last payment, a fee per account."""
    last = {who: amount for day, amount, who in sorted(SPENDING) if who in BILLS}
    return sum(last.values()) + 2 * last["Bank fee"]


def spent_today() -> float:
    return sum(amount for day, amount, who in SPENDING if day == TODAY and who not in BILLS)


@pytest.fixture
async def household(
    hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    """Both banks, with the joint account linked through each."""
    freezer.move_to(NOW)
    fake_client.transactions = payments()
    fake_client.balances = {uid: data.balances(uid) for uid in data.BALANCES}
    household_mock(
        hass,
        {"savings_account": "hash-savings", "goal_amount": GOAL, "goal_date": GOAL_DAY.isoformat()},
        [sub("own_account", "Person B elsewhere", match=[data.IBAN_ELSEWHERE])],
    )
    joint = {"account_roles": {"hash-joint": "joint"}}
    first = bank_entry(
        "a", "Bank A", [data.ACCOUNT_A, data.ACCOUNT_JOINT, data.ACCOUNT_SAVINGS], pem,
        person_name="Person A", income_match="employer a", december_day=19, december_weekday="friday",
        allowance_match="allowance", allowance_day=15, **joint,
    )  # fmt: skip
    second = bank_entry(
        "b", "Bank B", [data.ACCOUNT_B, data.ACCOUNT_JOINT], pem,
        person_name="Person B", income_match="employer b", payday_day=1, **joint,
    )  # fmt: skip
    first.add_to_hass(hass)
    second.add_to_hass(hass)
    await hass.config_entries.async_setup(first.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def ask(hass: HomeAssistant, action: str, **fields: Any) -> dict[str, Any]:
    return await hass.services.async_call(
        DOMAIN, action, fields, blocking=True, return_response=True
    )


def day_budget(hass: HomeAssistant) -> dict[str, Any]:
    return hass.states.get("sensor.household_day_budget").attributes


async def test_the_savings_plan(hass: HomeAssistant, household) -> None:
    saved = sum(amount for day, amount in SAVINGS if day >= PERIOD_START)
    plan = hass.states.get("sensor.household_savings").attributes
    # What was missing when the period began, evenly over it and the paydays after it.
    share = (GOAL - (SAVED - saved)) / (len(PAYDAYS) + 1)
    assert plan["paydays_left"] == len(PAYDAYS)
    assert plan["needed_this_period"] == pytest.approx(share - saved, abs=0.01)
    assert plan["needed_per_payday"] == pytest.approx(share, abs=0.01)
    planned = plan["needed_this_period"] + len(PAYDAYS) * plan["needed_per_payday"]
    assert SAVED + planned == pytest.approx(GOAL, abs=0.05)
    assert day_budget(hass)["period_flow"]["to_savings"] == plan["needed_this_period"]
    assert day_budget(hass)["next_period"]["to_savings"] == plan["needed_per_payday"]


async def test_the_day_budget_spends_what_is_there(hass: HomeAssistant, household) -> None:
    budget = day_budget(hass)
    flow, normal = budget["period_flow"], budget["next_period"]
    assert flow["bills"] == budget["fixed_costs_summary"]["to_keep"] == bills_due() == 1492
    # The balances have today's spending off already.
    free = ON_ACCOUNTS + spent_today() + STILL_COMING - bills_due() - flow["to_savings"]
    assert flow["free"] == pytest.approx(free - spent_today(), abs=0.01)
    assert normal["free"] == pytest.approx(
        PER_PERIOD - bills_due() - normal["to_savings"], abs=0.01
    )

    days = (PERIOD_END - TODAY).days
    ahead = [
        (await ask(hass, "bank_day_budget", date=(TODAY + timedelta(days=n)).isoformat()))["today"][
            "budget"
        ]
        for n in range(1, days + 1)
    ]
    # Today went over its budget, so nothing is left of it.
    assert max(0, budget["today"]["left"]) + sum(ahead) == pytest.approx(flow["free"], abs=0.2)
    assert budget["today"]["spent"] == spent_today()


async def test_the_calculation_is_the_day_budget(hass: HomeAssistant, household) -> None:
    budget = day_budget(hass)
    found = budget["calculation"]
    lines = {
        (line["key"], line["person"]): (line["done"], line["expected"]) for line in found["lines"]
    }
    period = [(day, amount, who) for day, amount, who in CURRENT if day >= PERIOD_START]
    paid = sum(amount for _, amount, who in period if who in BILLS)
    before_today = sum(
        amount for day, amount, who in period if who not in INCOME + BILLS and day < TODAY
    )
    saved = sum(amount for day, amount in SAVINGS if day >= PERIOD_START)
    # The balances less every payment since; between the own accounts it's zero.
    opening = ON_ACCOUNTS - sum(amount for _, amount, _ in period) + saved
    assert lines == {
        ("salary", "Person A"): (3000, 0),
        ("salary", "Person B"): (0, 2000),
        ("allowance", "Person A"): (0, 300),
        ("opening", None): (opening, 0),
        ("fixed_costs", None): (paid, -bills_due()),
        ("savings", None): (-saved, -budget["period_flow"]["to_savings"]),
        ("spent", None): (before_today, 0),
    }
    assert round(found["remaining"] - spent_today(), 2) == budget["period_flow"]["free"]
    (part,) = found["parts"]
    assert (
        part["per_day"] == budget["today"]["budget"] == round(found["remaining"] / found["days"], 2)
    )


async def test_the_payments_behind_a_line_add_up_to_it(hass: HomeAssistant, household) -> None:
    lines = [line for line in day_budget(hass)["calculation"]["lines"] if line["key"] != "opening"]
    behind = 0
    for line in lines:
        which = {"line": line["key"], **{k: line[k] for k in ("person", "name") if line[k]}}
        rows = (await ask(hass, "bank_transactions", **which))["transactions"]
        assert round(sum(row["amount"] for row in rows), 2) == line["done"], line
        behind += len(rows)
    # Everything but what moved between the current accounts and what was spent today.
    period = [
        raw
        for uid, rows in payments().items()
        if uid != "uid-savings"
        for raw in rows
        if booked(raw)[0] >= PERIOD_START
    ]
    to_savings = [
        raw
        for raw in period
        if (raw.get("creditor_account") or raw.get("debtor_account") or {}).get("iban")
        == data.IBAN_SAVINGS
    ]
    counted = [raw for raw in period if outside(raw) and booked(raw)[0] < TODAY]
    assert behind == len(counted) + len(to_savings)
    (phone,) = (await ask(hass, "bank_transactions", line="fixed_costs", search="phone"))[
        "transactions"
    ]
    assert phone["counterparty"] == "Phone Company"
    assert (await ask(hass, "bank_transactions", line="opening"))["transactions"] == []


async def test_what_if_ends_on_the_goal_when_the_day_budget_is_spent(
    hass: HomeAssistant, household
) -> None:
    budget = day_budget(hass)
    normal = budget["next_period"]["free"]
    this_period = (
        ON_ACCOUNTS
        + spent_today()
        + STILL_COMING
        - bills_due()
        - budget["period_flow"]["to_savings"]
    )
    days = (GOAL_DAY - TODAY).days
    # The payday on the goal date only saves; the five periods before it are spent.
    per_day = (this_period + (len(PAYDAYS) - 1) * normal) / days
    result = await ask(hass, "bank_budget", per_day=[per_day, per_day + 1])
    exact, more = result["what_if"]
    assert result["goal"]["days_left"] == days
    assert exact["projected"] == pytest.approx(GOAL, abs=1)
    assert exact["projected"] - more["projected"] == pytest.approx(days, abs=0.02)


@pytest.mark.parametrize("amount", [0.01, 75, 6000])
async def test_calculating_a_spend_is_spending_it(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory, amount: float
) -> None:
    after = (await ask(hass, "bank_preview", spend=amount))["after"]
    fake_client.transactions["uid-a"].append(data.raw(-amount, TODAY.isoformat(), "Example Shop"))
    (balance,) = fake_client.balances["uid-a"]
    balance["balance_amount"]["amount"] = f"{1000 - amount:.2f}"
    await later(hass, freezer, 9)
    budget = day_budget(hass)
    assert (
        budget["today"]["date"] == TODAY.isoformat()
        and budget["today"]["spent"] == spent_today() + amount
    )
    assert after["left_to_spend"] == budget["period_flow"]["free"]
    assert after["left_today"] == max(0, budget["today"]["left"])
    assert after["per_day"] == budget["tomorrow"]["budget"]
    assert after["shortfall"] == budget["saving"]["shortfall"]
    assert (await ask(hass, "bank_preview", spend=0))["after"] == after


async def test_the_months(hass: HomeAssistant, household, hass_ws_client, hass_admin_user) -> None:
    months = ["2026-09", "2026-10", "2026-11", "2026-12"]

    def per_month(rows) -> list[float]:
        totals: dict[str, float] = defaultdict(float)
        for day, amount in rows:
            totals[day.isoformat()[:7]] += amount
        return [round(totals[month], 2) for month in months]

    spent = per_month((day, amount) for day, amount, _ in SPENDING)
    came_in = per_month((day, amount) for day, amount, who in CURRENT if who in INCOME)
    client = await admin_client(hass, hass_ws_client, hass_admin_user)
    table = (await ws_call(client, {"type": "fibbers_bridge/spending_table", "months": 4}))[
        "result"
    ]
    assert [column["key"] for column in table["columns"]] == months
    assert table["total"]["values"] == spent
    assert [
        round(sum(values), 2) for values in zip(*(row["values"] for row in table["rows"]))
    ] == spent
    assert table["income"]["values"] == came_in
    saved = per_month(SAVINGS)
    assert table["savings"]["values"] == saved

    # What is left is every payment on the current accounts, so the change in their total.
    every = per_month(
        booked(raw)[:2] for uid, rows in payments().items() if uid != "uid-savings" for raw in rows
    )
    left = table["left"]
    assert left["values"] == every
    assert [round(sum(parts), 2) for parts in zip(*left["lines"].values())] == every
    assert left["lines"]["income"] == came_in and left["lines"]["spent"] == [
        -amount for amount in spent
    ]
    assert table["reimbursed"]["values"] == [0, 15, 0, 0]
    # On 7 December 100 went to Person B's account at another bank.
    assert table["other_pots"]["values"] == [0, 0, 0, 100]

    # A usual month is the two whole ones since the first payment, in every table.
    usual = {
        "total": round(sum(spent[1:3]) / 2, 2),
        "income": round(sum(came_in[1:3]) / 2, 2),
        "savings": round(sum(saved[1:3]) / 2, 2),
    }
    for count in (1, 4, 13):
        asked = (await ws_call(client, {"type": "fibbers_bridge/spending_table", "months": count}))[
            "result"
        ]
        assert {row: asked[row]["average"] for row in usual} == usual
        assert sum(row["average"] for row in asked["rows"]) == pytest.approx(
            usual["total"], abs=0.05
        )

    # The other two ways to ask for the same months.
    query = await ask(hass, "bank_query", range={"months": 4}, group_by=["month"], order="key")
    assert [row["total"] for row in query["rows"]] == spent
    rows = (await ask(hass, "bank_transactions", start_date="2026-09-01"))["transactions"]
    expenses = [
        (date.fromisoformat(row["date"]), -row["amount"])
        for row in rows
        if row["kind"] == "expense" and not row["account"].startswith("Savings")
    ]
    assert per_month(expenses) == spent


async def test_usual_spending(hass: HomeAssistant, household) -> None:
    """The three full periods; no payment is larger than an average week."""
    start, end = date(2026, 9, 25), PERIOD_START - timedelta(days=1)
    ordinary = sum(
        amount for day, amount, who in SPENDING if start <= day <= end and who not in BILLS
    )
    assert day_budget(hass)["usual_per_day"] == pytest.approx(
        ordinary / ((end - start).days + 1), abs=0.01
    )
