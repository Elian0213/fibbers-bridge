"""Payments that are booked a few days after they were made, on the household of
`sample_household`: today is Monday 3 March 2031, Sam was paid on Friday 21 February."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
import random
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.finance import classify as bl, income, periods, query, table
from custom_components.fibbers_bridge.finance.classify import Classified
from custom_components.fibbers_bridge.finance.questions import one_offs, shops
from custom_components.fibbers_bridge.finance.transactions import Names, items
from homeassistant.core import HomeAssistant

from . import sample_household as sample
from .conftest import add_subentry, admin_client, later, setup, ws_call
from .household_data import raw

Start = Callable[..., Any]
ENTITIES = (
    "sensor.household_day_budget",
    "sensor.household_savings",
    "sensor.household_money_health",
)


def card(
    amount: float, made: str, booked: str, name: str = "Daily Basket", time: str = "14:32"
) -> dict[str, Any]:
    """A card payment made on `made`, on the statement of `booked`."""
    day = date.fromisoformat(made)
    return raw(
        -amount, booked, name, text=f"Pasvolgnr: 001 {day:%d-%m-%Y} {time} Transactie: AB12C3"
    )


@pytest.fixture
def start(hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory) -> Start:
    """Set the household up with more payments, which are off the balances already."""

    async def _start(
        joint: list[dict[str, Any]], payments: dict[str, list[dict[str, Any]]] | None = None
    ) -> None:
        freezer.move_to(sample.NOW)
        fake_client.transactions = payments or sample.payments()
        fake_client.transactions["uid-joint"] += joint
        change = -sum(float(tx["transaction_amount"]["amount"]) for tx in joint)
        fake_client.balances = sample.balances({"uid-joint": change})
        await setup(hass, sample.add_entries(hass, pem))

    return _start


def budget(hass: HomeAssistant) -> dict[str, Any]:
    return dict(hass.states.get(ENTITIES[0]).attributes)


def lines(hass: HomeAssistant) -> dict[tuple[str, str | None], float]:
    return {
        (line["key"], line["person"]): line["done"] for line in budget(hass)["calculation"]["lines"]
    }


async def ask(hass: HomeAssistant, action: str, **fields: Any) -> dict[str, Any]:
    return await hass.services.async_call(
        DOMAIN, action, fields, blocking=True, return_response=True
    )


def _booked_later(
    payments: dict[str, list[dict[str, Any]]], seed: int
) -> dict[str, list[dict[str, Any]]]:
    """The same payments, each purchase booked up to a week after it was made."""
    rnd = random.Random(seed)
    for tx in payments["uid-joint"]:
        if tx.get("creditor", {}).get("name") == "Daily Basket":
            made = date.fromisoformat(tx["booking_date"])
            booked = min(made + timedelta(days=rnd.randrange(8)), date(2031, 3, 3))
            tx["booking_date"] = booked.isoformat()
            tx["remittance_information"] = [f"Datum: {made:%d-%m-%Y} Tijd: 14:32"]
    return payments


async def _everything(hass: HomeAssistant, client) -> dict[str, Any]:
    """Every number there is, without what only says when something was booked."""
    out: dict[str, Any] = {
        entity: hass.states.get(entity).as_dict()["attributes"] for entity in ENTITIES
    }
    for ask_for in ({"months": 3}, {"periods": 3}):
        out[str(ask_for)] = (
            await ws_call(client, {"type": "fibbers_bridge/spending_table", **ask_for})
        )["result"]
    out["groceries"] = hass.states.get("sensor.bank_overig_periode").as_dict()["attributes"]
    for day in ("2031-02-26", "2031-03-01"):
        out[day] = await ask(hass, "bank_day_budget", date=day)
    out["periods"] = await ask(hass, "bank_periods", count=3)
    out["per day"] = await ask(
        hass, "bank_query", range={"months": 3}, group_by=["day"], order="key"
    )
    rows = (await ask(hass, "bank_transactions", start_date="2031-01-15", end_date="2031-02-20"))[
        "transactions"
    ]
    out["rows"] = sorted((row["date"], row["amount"], row["counterparty"]) for row in rows)
    return out


@pytest.mark.parametrize("seed", [1, 2])
async def test_the_day_it_is_booked_changes_no_number(
    hass: HomeAssistant,
    start: Start,
    fake_client,
    freezer: FrozenDateTimeFactory,
    hass_ws_client,
    hass_admin_user,
    seed: int,
) -> None:
    """Not today, not on a day that is worked out afterwards, in no month or period."""
    await start([])
    client = await admin_client(hass, hass_ws_client, hass_admin_user)
    before = await _everything(hass, client)
    fake_client.transactions = _booked_later(sample.payments(), seed)
    await later(hass, freezer, 9)
    assert any(tx["booking_date"] == "2031-03-03" for tx in fake_client.transactions["uid-joint"])
    assert await _everything(hass, client) == before


async def test_made_on_friday_and_booked_on_monday(hass: HomeAssistant, start: Start) -> None:
    await start([card(40, "2031-02-28", "2031-03-03")])
    now = budget(hass)
    assert now["today"]["spent"] == 0
    assert now["last_week"]["days"][4]["spent"] == sample.WEEK[4] + 40
    # 40 less for the 18 days left.
    assert now["today"]["budget"] == pytest.approx((756.9 - 40) / 18, abs=0.01)
    (row,) = (
        await ask(
            hass, "bank_transactions", start_date="2031-02-28", end_date="2031-02-28", search="40"
        )
    )["transactions"]
    assert (row["date"], row["time"], row["booked"]) == ("2031-02-28", "14:32", "2031-03-03")


async def test_made_today_and_booked_already(hass: HomeAssistant, start: Start) -> None:
    """The money at the start of today is the balance with what today spent on top."""
    await start([card(12, "2031-03-03", "2031-03-03", time="09:05")])
    now = budget(hass)
    assert now["today"] == {
        "date": "2031-03-03",
        "budget": 42.05,
        "spent": 12,
        "left": 30.05,
        "holiday": None,
    }
    tried = await ask(hass, "bank_preview", spend=10)
    assert (tried["before"]["left_today"], tried["after"]["left_today"]) == (30.05, 20.05)


async def test_made_before_payday_and_booked_after_it(
    hass: HomeAssistant, start: Start, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    await start([])
    without = budget(hass)
    fake_client.transactions["uid-joint"].append(card(60, "2031-02-20", "2031-02-24"))
    fake_client.balances = sample.balances({"uid-joint": -60})
    await later(hass, freezer, 9)
    now = budget(hass)
    before, after = (
        {line["key"]: line["done"] for line in found["calculation"]["lines"] if not line["person"]}
        for found in (without, now)
    )
    # It's no spending of this period: the money was gone when it started.
    assert after["spent"] == before["spent"]
    assert after["opening"] == round(before["opening"] - 60, 2)
    found = now["calculation"]
    assert round(sum(line["amount"] for line in found["lines"]), 2) == found["remaining"] == 696.9
    assert found["remaining"] - now["today"]["spent"] == now["period_flow"]["free"]
    assert now["insights"]["plan"]["spent"] == without["insights"]["plan"]["spent"]
    # In the period before, and only there.
    rows = [(await ask(hass, "bank_transactions", search="60", **dates))["transactions"] for dates in (
        {"start_date": "2031-02-21"}, {"end_date": "2031-02-20", "start_date": "2031-01-21"},
    )]  # fmt: skip
    assert [len(found) for found in rows] == [0, 1]
    totals = [
        (await ask(hass, "bank_query", range={"period": n}, search="Pasvolgnr"))["total"]
        for n in (0, -1)
    ]
    assert totals == [0, 60]


async def test_a_bill_counts_when_it_is_booked(hass: HomeAssistant, start: Start) -> None:
    """Paid by card just before payday; the bank took it in this period."""
    await start([card(18, "2031-02-20", "2031-02-21", "Example Gym")])
    done = lines(hass)["fixed_costs", None]
    await add_subentry(hass, "fixed_cost", "Example Gym", match="Example Gym", day=21, amount=18.0)
    (due,) = [due for due in budget(hass)["fixed_costs_due"] if due["name"] == "Example Gym"]
    assert (due["status"], due["paid_on"]) == ("paid", "2031-02-21")
    assert lines(hass)["fixed_costs", None] == done - 18
    found = budget(hass)["calculation"]
    assert round(sum(line["amount"] for line in found["lines"]), 2) == found["remaining"]


async def test_a_salary_starts_its_period_when_it_is_booked(
    hass: HomeAssistant, start: Start
) -> None:
    payments = sample.payments()
    payments["uid-sam"][2]["remittance_information"] = ["Wages 20-02-2031 23:10"]
    await start([], payments)
    assert budget(hass)["period"]["start"] == "2031-02-21"
    assert lines(hass)["salary", "Sam"] == 1710
    (row,) = (await ask(hass, "bank_transactions", start_date="2031-02-20", search="1710"))[
        "transactions"
    ]
    assert (row["date"], row["time"], row["booked"]) == ("2031-02-21", None, "2031-02-21")


async def test_a_late_payment_works_its_day_out_again(
    hass: HomeAssistant, start: Start, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    """In the circles and the plan, also when the budget of that day was kept."""
    await start([])
    await later(hass, freezer, 24)
    before = budget(hass)["insights"]
    assert (
        before["days"][-1]["date"],
        before["days"][-1]["spent"],
        before["days"][-1]["within"],
    ) == ("2031-03-03", 0, True)
    fake_client.transactions["uid-joint"].append(card(90, "2031-03-03", "2031-03-04"))
    fake_client.balances = sample.balances({"uid-joint": -90})
    await later(hass, freezer, 9)
    after = budget(hass)["insights"]
    assert (after["days"][-1]["spent"], after["days"][-1]["within"]) == (90, False)
    assert after["plan"]["spent"] == before["plan"]["spent"] + 90 and after["streak"] == 0


# --- the rules by themselves ---------------------------------------------------------


def paid(
    key: str, booked: str, made: str | None = None, amount: float = -10.0, **fields: Any
) -> dict[str, Any]:
    tx = {"d": booked, "a": amount, "shop": "Example Shop", "text": "", "iban": None}
    return {key: {**tx, **({"made": made, "t": "14:32"} if made else {}), **fields}}


def spend(key: str, booked: str, made: str | None = None, **fields: Any) -> Classified:
    return Classified(key, paid(key, booked, made, **fields)[key], "spend", "overig")


END_OF_MONTH = spend("a:1", "2031-03-01", "2031-02-28")


def test_it_counts_in_the_month_period_and_day_it_was_made() -> None:
    today = date(2031, 3, 3)
    months = table.month_columns(today, 2)
    found = table.spending_table([("a", END_OF_MONTH)], months, ["overig"], [])
    assert found["total"]["values"] == [10, 0] and found["left"]["values"] == [-10, 0]
    bounds = [(date(2031, 2, 1), date(2031, 2, 28)), (date(2031, 3, 1), today)]
    rows = periods.periods_table([END_OF_MONTH], bounds, lambda _: False, [])
    assert [row["variable"] for row in rows] == [10, 0]
    asked = {"range": {"months": 2}, "group_by": ["day", "month"]}
    (row,) = query.run([("a", END_OF_MONTH)], asked, bounds, query.QueryRules(today))["rows"]
    assert row["key"] == {"day": "2031-02-28", "month": "2031-02"}
    assert (
        query.run([("a", END_OF_MONTH)], {"range": {"period": 0}}, bounds, query.QueryRules(today))[
            "count"
        ]
        == 0
    )
    totals = bl.category_totals([END_OF_MONTH], ["overig"], date(2031, 2, 1), date(2031, 3, 1))
    assert [row["date"] for row in totals["overig"]["transactions"]] == ["2031-02-28"]


def test_a_refund_looks_back_from_the_day_it_was_made() -> None:
    payments = {
        **paid("bought", "2031-02-10", amount=-30.0),
        **paid(
            "back", "2031-02-19", "2031-02-17", amount=30.0, shop="Payments Ltd", text="example"
        ),
    }
    rules = bl.Rules.build([bl_category("hobby", "example")])
    kinds = {
        item.key: item.kind
        for item in bl.classify(payments, rules=rules, own_ibans=set(), salary_keywords=[])
    }
    assert kinds == {"bought": "spend", "back": "refund"}  # seven days, and not nine


def bl_category(key: str, *keywords: str):
    from custom_components.fibbers_bridge.finance.rules import Category

    return Category(key, key.capitalize(), keywords=keywords)


def test_questions_go_by_the_day_it_was_made() -> None:
    usual = [spend(f"u{n}", f"2031-02-{n:02d}", amount=-20.0) for n in (3, 4, 5)]
    dear = spend("dear", "2031-03-01", "2031-02-28", amount=-300.0)
    (question,) = one_offs([*usual, dear], set(), date(2031, 2, 28), set())
    assert question.as_dict()["date"] == "2031-02-28"
    assert one_offs([*usual, dear], set(), date(2031, 3, 1), set()) == []
    assert shops([dear], date(2031, 3, 1)) == [] and len(shops([dear], date(2031, 2, 28))) == 1


def test_an_income_counts_when_it_is_booked() -> None:
    salary = Classified("s", paid("s", "2031-02-21", "2031-02-20", 1000.0)["s"], "salary", None)
    allowance = Classified(
        "a",
        paid("a", "2031-02-21", "2031-02-20", 87.0, shop="Belastingdienst")["a"],
        "extra_income",
        None,
    )
    gift = Classified("g", paid("g", "2031-02-21", "2031-02-20", 25.0)["g"], "extra_income", None)
    assert [
        ("made" in income.when_booked(item).tx, "t" in income.when_booked(item).tx)
        for item in (salary, allowance)
    ] == [(False, False)] * 2
    assert income.when_booked(gift) is gift


def test_an_income_booked_the_day_it_was_made_keeps_its_time() -> None:
    salary = Classified(
        "s",
        {"d": "2031-02-28", "made": "2031-02-28", "t": "08:12", "a": 10.0, "shop": "Employer"},
        "salary",
        None,
    )
    assert income.when_booked(salary).tx["t"] == "08:12"


def test_the_newest_is_the_last_one_made() -> None:
    late, early = spend("late", "2031-03-03", "2031-02-28"), spend("early", "2031-03-01")
    noon = spend("noon", "2031-03-03", "2031-02-28", t="12:00")
    rows = items([("a", item) for item in (noon, early, late)], Names(), "EUR")
    assert [(row["date"], row["time"], row["booked"]) for row in rows] == [
        ("2031-03-01", None, "2031-03-01"),
        ("2031-02-28", "14:32", "2031-03-03"),
        ("2031-02-28", "12:00", "2031-03-03"),
    ]
