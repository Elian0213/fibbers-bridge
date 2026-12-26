"""Choosing what to save and trying out an amount, on the household of
`sample_household`."""

from __future__ import annotations

from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.bank.api import EnableBankingError
from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.finance.merchants import savings_key
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import sample_household as sample
from .conftest import add_subentry, later, set_household, setup, ws_call
from .household_data import raw

NUMBER = "number.household_save_this_period"
RESET = "button.household_use_the_calculated_amount"


@pytest.fixture
async def household(hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory):
    freezer.move_to(sample.NOW)
    fake_client.transactions = sample.payments()
    fake_client.balances = sample.balances()
    entry = sample.add_entries(hass, pem)
    await setup(hass, entry)
    return entry


def budget(hass: HomeAssistant) -> dict[str, Any]:
    return hass.states.get("sensor.household_day_budget").attributes


def savings(hass: HomeAssistant) -> dict[str, Any]:
    return hass.states.get("sensor.household_savings").attributes


async def choose(hass: HomeAssistant, amount: float) -> None:
    await hass.services.async_call(
        "number", "set_value", {"entity_id": NUMBER, "value": amount}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)


async def preview(hass: HomeAssistant, **amount: float) -> dict[str, Any]:
    return await hass.services.async_call(
        DOMAIN, "bank_preview", amount, blocking=True, return_response=True
    )


async def test_the_household_as_it_starts(hass: HomeAssistant, household) -> None:
    now = budget(hass)
    assert now["period_flow"] == {
        "until": "2031-03-20",
        "days": 18,
        "bills": 1098.99,
        "to_savings": 350,
        "free": 756.9,
    }
    assert now["today"] == {
        "date": "2031-03-03",
        "budget": 42.05,
        "spent": 0,
        "left": 42.05,
        "holiday": None,
    }
    assert now["usual_per_day"] == 90
    assert now["saving"] == {
        "amount": 350, "calculated": 350, "chosen": False, "most": 1106.9, "shortfall": 0, "saved": 250,
        "date": "2031-03-07", "per_payday": 600, "paydays_left": 7, "goal_date": "2031-09-30",
        "number": NUMBER, "reset": RESET,
    }  # fmt: skip
    plan = savings(hass)["plan"]
    assert [move["after"] for move in plan] == [
        7450,
        7800,
        8400,
        9000,
        9600,
        10200,
        10800,
        11400,
        12000,
    ]
    assert plan[:2] == [
        {"date": "2031-02-26", "amount": 250, "done": True, "after": 7450, "taken_out": 0},
        {"date": "2031-03-07", "amount": 350, "done": False, "after": 7800},
    ]


async def test_how_it_is_going(hass: HomeAssistant, household) -> None:
    found = budget(hass)["insights"]
    # 756.90 is left and 927.96 was spent since 21 February: 60.17 over 28 days.
    assert (found["per_day"], found["streak"]) == (90, 0)
    assert found["plan"] == {
        "per_day": 60.17,
        "days": 10,
        "planned": 601.7,
        "spent": 927.96,
        "difference": -326.26,
    }
    assert [(day["spent"], day["known"]) for day in found["days"]] == [
        (spent, True) for spent in sample.WEEK
    ]
    assert [day["within"] for day in found["days"]] == [False, False, True, True, True, True, False]
    # Nothing was saved in March yet and more than usual is spent, but February was cheap.
    assert [line["kind"] for line in found["good"]] == ["month_less"]
    # The phone bill of the 1st isn't late yet.
    (asked,) = [line for line in found["watch"] if line["kind"] == "questions"]
    open_ones = await hass.services.async_call(
        DOMAIN, "bank_questions", {}, blocking=True, return_response=True
    )
    assert asked["params"]["count"] == len(open_ones["questions"]) > 0


async def test_what_the_banks_have_reported(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    now = budget(hass)
    assert now["reported_until"] == "2031-03-02"
    # Rebuilt: 756.90 and yesterday's 83.30 over the 19 days there were left.
    assert now["yesterday"] == {"date": "2031-03-02", "spent": 83.3, "budget": 44.22}
    # A day nobody was read: what is known stops where it did.
    fake_client.fail = EnableBankingError("down")
    await later(hass, freezer, 24)
    now = budget(hass)
    assert (now["today"]["date"], now["reported_until"], now["yesterday"]) == (
        "2031-03-04",
        "2031-03-02",
        None,
    )
    fake_client.fail = None
    await later(hass, freezer, 9)
    now = budget(hass)
    assert (now["reported_until"], now["yesterday"]) == (
        "2031-03-03",
        {"date": "2031-03-03", "spent": 0, "budget": 42.05},
    )
    # With one of the banks off, nobody knows.
    await hass.config_entries.async_unload("entry-robin")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (budget(hass)["reported_until"], budget(hass)["yesterday"]) == (None, None)


@pytest.mark.parametrize(
    ("failing", "until"), [("uid-joint", "2031-03-02"), ("uid-savings", "2031-03-03")]
)
async def test_an_account_that_fails_holds_back_what_was_reported(
    hass: HomeAssistant,
    household,
    fake_client,
    freezer: FrozenDateTimeFactory,
    monkeypatch,
    failing: str,
    until: str,
) -> None:
    """The rest of its bank was read the next day; no one spends from the savings."""
    read = fake_client.get_transactions

    async def one_fails(self, uid: str, **kwargs):
        if uid == failing:
            raise EnableBankingError("closed for maintenance")
        return await read(self, uid, **kwargs)

    monkeypatch.setattr(fake_client, "get_transactions", one_fails)
    await later(hass, freezer, 24)
    assert budget(hass)["today"]["date"] == "2031-03-04"
    assert budget(hass)["reported_until"] == until


@pytest.mark.parametrize(
    ("december", "june"), [("2030-12-20", "2031-06-20"), ("2030-12-21", "2031-06-21")]
)
async def test_a_payday_in_the_weekend_stays_there_when_one_came_in_a_weekend(
    hass: HomeAssistant,
    pem: str,
    fake_client,
    freezer: FrozenDateTimeFactory,
    december: str,
    june: str,
) -> None:
    """Both the 21st of December and the 21st of June are a Saturday."""
    freezer.move_to(sample.NOW)
    fake_client.transactions = sample.payments()
    fake_client.transactions["uid-sam"][0] = raw(1710, december, "Harbor Cafe", text="Wages")
    fake_client.balances = sample.balances()
    await setup(hass, sample.add_entries(hass, pem))
    paydays = [row["date"] for row in savings(hass)["paydays_remaining"]]
    assert [day for day in paydays if day.startswith("2031-06")] == [june]
    # What is saved on payday moves with it.
    assert [
        move["date"] for move in savings(hass)["plan"] if move["date"].startswith("2031-06")
    ] == [june]


async def test_an_income_is_expected_until_it_is_in(hass: HomeAssistant, household) -> None:
    assert {
        (i["person"], i["kind"], i["next_date"]): i["expected"] for i in budget(hass)["incomes"]
    } == {
        ("Sam", "salary", "2031-03-21"): True,
        ("Sam", "allowance", "2031-03-21"): True,
        ("Robin", "salary", "2031-03-28"): True,
        ("Robin", "allowance", "2031-03-07"): True,
    }


async def test_where_the_savings_balance_comes_from(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    assert savings(hass)["balance_source"] == "bank"
    bank = hass.config_entries.async_get_entry("entry-sam")
    linked = [account for account in bank.data["accounts"] if account["uid"] != "uid-savings"]
    hass.config_entries.async_update_entry(bank, data={**bank.data, "accounts": linked})
    await hass.config_entries.async_reload(bank.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await set_household(
        hass,
        savings_account=savings_key("X11112222"),
        savings_anchor_amount=500,
        savings_anchor_date="2031-03-01",
    )
    fake_client.transactions["uid-joint"].append(
        raw(-40, "2031-03-03", "Sam", text="To savings account X11112222")
    )
    await later(hass, freezer, 9)
    assert hass.states.get("sensor.household_savings").state == "540.0"
    assert savings(hass)["balance_source"] == "transfers"


async def test_a_month_is_spent_saved_or_left(
    hass: HomeAssistant, household, hass_ws_client
) -> None:
    client = await hass_ws_client(hass)
    table = (await ws_call(client, {"type": "fibbers_bridge/spending_table", "months": 2}))[
        "result"
    ]
    february = [table[row]["values"][0] for row in ("income", "total", "savings", "left")]
    assert february == [3880.5, 2152.17, 1000, 728.33]


async def test_every_connection_says_how_many_reads_are_used(
    hass: HomeAssistant, household, freezer: FrozenDateTimeFactory
) -> None:
    def reads() -> dict[str, Any]:
        found = hass.states.get("sensor.example_bank_sam_last_sync").attributes
        return {key: found[key] for key in ("reads_used", "reads_per_day", "bank", "person")}

    assert reads() == {
        "reads_used": 1,
        "reads_per_day": 4,
        "bank": "Example Bank, Sam",
        "person": "Sam",
    }
    await later(hass, freezer, 9)
    assert reads()["reads_used"] == 2
    freezer.move_to("2031-03-04T07:59:30+00:00")  # just before midnight in the test's time zone
    await later(hass, freezer, 0.02)
    assert reads()["reads_used"] == 0  # a new day, not read yet


@pytest.mark.parametrize(
    ("amount", "free", "per_day", "per_payday", "short"),
    [
        (350, 756.9, 42.05, 600, 0),
        (500, 606.9, 33.72, 578.57, 0),
        (0, 1106.9, 61.49, 650, 0),
        (1200, -93.1, 0, 478.57, 93.1),
    ],
)
async def test_choosing_an_amount_changes_every_number(
    hass: HomeAssistant,
    household,
    amount: float,
    free: float,
    per_day: float,
    per_payday: float,
    short: float,
) -> None:
    tried = await preview(hass, save=amount)
    assert (tried["most"], tried["calculated"], tried["before"]["per_day"]) == (1106.9, 350, 42.05)
    await choose(hass, amount)
    now, plan = budget(hass), savings(hass)
    # The preview said so, and everything that uses the amount agrees.
    after = tried["after"]
    assert (
        after["left_to_spend"]
        == now["period_flow"]["free"]
        == now["calculation"]["remaining"]
        == free
    )
    assert after["per_day"] == now["today"]["budget"] == per_day
    assert after["parts"] == [
        {"start": "2031-03-03", "end": "2031-03-20", "days": 18, "per_day": per_day}
    ]
    assert after["shortfall"] == now["saving"]["shortfall"] == short
    assert after["to_save"] == now["saving"]["amount"] == now["period_flow"]["to_savings"] == amount
    assert (
        after["per_payday"]
        == plan["needed_per_payday"]
        == now["next_period"]["to_savings"]
        == per_payday
    )
    assert (after["saved"], after["save_on"], after["from_savings"]) == (250, "2031-03-07", None)
    assert now["saving"]["chosen"] and float(hass.states.get(NUMBER).state) == amount
    assert plan["plan"][-1]["after"] == 12_000
    health = hass.states.get("sensor.household_money_health").attributes
    signals = {signal["key"]: signal for signal in health["signals"]}
    if short:
        params = {"amount": amount, "shortfall": short}
        assert signals["saving_too_much"] == {
            "level": "bad",
            "key": "saving_too_much",
            "params": params,
        }
    else:
        assert "saving_too_much" not in signals
    advised = [
        item["params"]["amount"] for item in health["advice"] if item["key"] == "save_this_period"
    ]
    assert advised == ([amount] if amount else [])


async def test_what_if_ends_on_the_goal_with_a_chosen_amount(
    hass: HomeAssistant, household
) -> None:
    await choose(hass, 500)
    normal = budget(hass)["next_period"]
    left = budget(hass)["period_flow"]["free"]
    result = await hass.services.async_call(
        DOMAIN, "bank_budget", {}, blocking=True, return_response=True
    )
    goal = result["goal"]
    assert (goal["needed_this_period"], goal["needed_per_payday"]) == (500, 578.57)
    # Spending what is free: this period, six whole ones and the 11 of 32 days before the goal.
    spent = left + (6 + 11 / 32) * normal["free"]
    assert goal["base_at_goal"] - spent == pytest.approx(12_000, abs=1)


async def test_the_outlook_is_the_what_if(hass: HomeAssistant, household) -> None:
    outlook = savings(hass)["outlook"]
    # What the plan leaves to spend up to the goal, over the 211 days before it.
    free = budget(hass)["period_flow"]["free"] + (6 + 11 / 32) * budget(hass)["next_period"]["free"]
    assert outlook["max_per_day"] == int(free / 211) == 67
    assert outlook["plan"] == {
        "per_day": round(free / 211, 2),
        "projected": 12_000,
        "difference": 0,
    }
    # 927.96 in the ten days since payday.
    assert (outlook["pace"]["per_day"], outlook["pace"]["since"], outlook["status"]) == (
        92.8,
        "payday",
        "almost",
    )
    assert outlook["usual"]["per_day"] == 90
    # 1,000 in February is 166.67 a month over six; 4,550 takes 28 of those.
    assert outlook["six_months"] == {
        "per_payday": 166.67,
        "projected": 8616.69,
        "reached_on": "2033-06-21",
    }
    # Only one complete pay period has ended since the first deposit.
    assert outlook["habits"] is None
    per_day = [outlook[key]["per_day"] for key in ("pace", "usual")] + [
        outlook["max_per_day"],
        outlook["max_per_day"] + 1,
    ]
    asked = await hass.services.async_call(
        DOMAIN, "bank_budget", {"per_day": per_day}, blocking=True, return_response=True
    )
    pace, usual, most, over = asked["what_if"]
    assert {**pace, "since": "payday"} == outlook["pace"] and usual == outlook["usual"]
    assert most["difference"] >= 0 > over["difference"]
    slider = list(range(200))
    many = await hass.services.async_call(
        DOMAIN, "bank_budget", {"per_day": slider}, blocking=True, return_response=True
    )
    assert len(many["what_if"]) == 200


async def test_what_to_keep_to_agrees_with_today(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    def agrees() -> dict[str, float]:
        found, today = savings(hass)["outlook"], budget(hass)["today"]
        assert today["budget"] < found["max_per_day"]
        assert found["keep_to"]["per_day"] == today["budget"]
        return found["keep_to"]

    before = agrees()
    assert before["per_day"] == 42.05
    # A purchase today takes from what is left of the budget, not from the budget.
    fake_client.transactions["uid-joint"].append(
        raw(-30, "2031-03-03", "Daily Basket", ref="today")
    )
    fake_client.balances = sample.balances({"uid-joint": -30})
    await later(hass, freezer, 9)
    assert (budget(hass)["today"]["date"], budget(hass)["today"]["spent"]) == ("2031-03-03", 30)
    assert agrees()["per_day"] == before["per_day"]


async def test_without_a_goal_there_is_no_outlook(hass: HomeAssistant, household) -> None:
    await set_household(hass, goal_amount=0)
    assert savings(hass)["outlook"] is None


async def test_the_amount_is_what_is_still_to_move(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    await choose(hass, 499.99)

    async def move(amount: float, day: str) -> float:
        fake_client.transactions["uid-savings"].append(
            raw(amount, day, "Joint", iban=sample.IBANS["joint"])
        )
        fake_client.transactions["uid-joint"].append(
            raw(-amount, day, "Savings", iban=sample.IBANS["savings"])
        )
        await later(hass, freezer, 25)
        return float(hass.states.get(NUMBER).state)

    assert await move(300, "2031-03-04") == 199.99
    # Once it's all moved nothing is left, and more isn't less than nothing.
    assert await move(250, "2031-03-05") == 0
    assert await move(-100, "2031-03-06") == 49.99
    assert budget(hass)["saving"]["chosen"]


async def test_the_choice_survives_a_restart_and_ends_with_the_period(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    await choose(hass, 0)
    for entry in hass.config_entries.async_entries(DOMAIN):
        await hass.config_entries.async_unload(entry.entry_id)
    for entry in hass.config_entries.async_entries(DOMAIN):
        await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert float(hass.states.get(NUMBER).state) == 0 and budget(hass)["saving"]["chosen"]
    fake_client.transactions["uid-sam"].append(raw(1710, "2031-03-21", "Harbor Cafe", text="Wages"))
    freezer.move_to("2031-03-21T12:00:00+01:00")
    await later(hass, freezer, 9)
    assert not budget(hass)["saving"]["chosen"]
    # What is missing on the new period's first day, over it and the six paydays left.
    assert float(hass.states.get(NUMBER).state) == 650


async def test_the_button_goes_back_to_the_calculated_amount(
    hass: HomeAssistant, household
) -> None:
    await choose(hass, 1200)
    await hass.services.async_call("button", "press", {"entity_id": RESET}, blocking=True)
    assert float(hass.states.get(NUMBER).state) == 350 and not budget(hass)["saving"]["chosen"]


async def test_without_a_goal_there_is_nothing_to_choose(hass: HomeAssistant, household) -> None:
    await set_household(hass, goal_amount=0)
    assert hass.states.get(NUMBER).state == hass.states.get(RESET).state == "unavailable"
    assert budget(hass)["saving"] is None and savings(hass)["plan"] == []
    with pytest.raises(ServiceValidationError, match="savings goal"):
        await preview(hass, save=100)
    tried = await preview(hass, spend=5000)
    assert tried["after"]["per_payday"] is None and tried["after"]["from_savings"] is None
    assert [tried[key] for key in ("calculated", "most", "paydays_left", "goal_date")] == [None] * 4


async def test_renamed_entities_are_the_ones_named(hass: HomeAssistant, household) -> None:
    er.async_get(hass).async_update_entity(NUMBER, new_entity_id="number.to_the_pot")
    await hass.async_block_till_done()
    await add_subentry(hass, "store", "Example Shop", needles=["example shop"])
    assert budget(hass)["saving"]["number"] == "number.to_the_pot"


@pytest.mark.parametrize(
    ("cost", "left", "today", "per_day", "short", "from_savings"),
    [
        (0, 756.9, 42.05, 42.05, 0, None),
        (20, 736.9, 22.05, 42.05, 0, None),
        (180, 576.9, 0, 33.94, 0, None),
        (850, -93.1, 0, 0, 93.1, {"amount": 93.1, "per_payday": 613.3}),
    ],
)
async def test_calculating_a_spend(
    hass: HomeAssistant,
    household,
    cost: float,
    left: float,
    today: float,
    per_day: float,
    short: float,
    from_savings,
) -> None:
    before = budget(hass)
    tried = await preview(hass, spend=cost)
    after = tried["after"]
    assert (after["left_to_spend"], after["left_today"], after["per_day"]) == (left, today, per_day)
    assert (after["shortfall"], after["from_savings"]) == (short, from_savings)
    assert after["parts"] == [
        {"start": "2031-03-04", "end": "2031-03-20", "days": 17, "per_day": per_day}
    ]
    assert tried["before"] == (await preview(hass, spend=0))["after"]
    assert tried["period"] == {"until": "2031-03-20", "payday": "2031-03-21", "days": 18}
    assert (tried["bills"], tried["usual_per_day"], tried["paydays_left"]) == (1098.99, 90, 7)
    assert budget(hass) == before


async def test_a_spend_out_of_savings_that_arent_there(hass: HomeAssistant, household) -> None:
    after = (await preview(hass, spend=20_000))["after"]
    assert after["shortfall"] == 19_243.1 and after["from_savings"] is None


async def test_the_preview_is_one_amount_for_any_user(
    hass: HomeAssistant, household, hass_ws_client, hass_read_only_user
) -> None:
    refresh_token = await hass.auth.async_create_refresh_token(
        hass_read_only_user, "https://example.com/app"
    )
    client = await hass_ws_client(hass, hass.auth.async_create_access_token(refresh_token))
    reply = await ws_call(client, {"type": "fibbers_bridge/bank_preview", "spend": 180})
    assert reply["success"] and reply["result"]["after"]["left_to_spend"] == 576.9
    for wrong in ({}, {"spend": 1, "save": 1}, {"spend": -1}):
        assert not (await ws_call(client, {"type": "fibbers_bridge/bank_preview", **wrong}))[
            "success"
        ]
