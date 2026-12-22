"""Accounts that may be the household's own: which are asked about, and the answers."""

from __future__ import annotations

from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.finance.classify import Classified
from custom_components.fibbers_bridge.finance.questions import own_accounts
from custom_components.fibbers_bridge.household.data import finance
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from . import sample_household as sample
from .conftest import setup
from .household_data import raw

IBAN = "NL00TEST0000000166"
DAYS = ("2030-12-27", "2031-01-27", "2031-02-27")


def _paid(name: str = "Rainy Day Savings", days=DAYS, category: str = "overig", **fields: Any) -> list[Classified]:
    return [
        Classified(f"{name}{day}", {"d": day, "a": -50.0, "shop": name, "text": "", "iban": IBAN}, "spend", category, **fields)
        for day in days
    ]


def test_regular_money_to_what_looks_like_savings_is_a_question() -> None:
    back = Classified("back", {"d": "2031-02-28", "a": 20.0, "shop": "Rainy Day", "text": "", "iban": IBAN}, "extra_income", None)
    (question,) = own_accounts([*_paid(), back], set())
    assert question.keys == {"back", *(f"Rainy Day Savings{day}" for day in DAYS)}
    assert (question.total, question.iban) == (130, IBAN)
    assert question.as_dict() == {"id": question.id, "name": "Rainy Day", "total": 130, "count": 4}
    assert own_accounts(_paid(), {question.id}) == []
    # A category for saving says enough by itself.
    assert own_accounts(_paid("Someone", category="sparen"), set())[0].name == "Someone"


@pytest.mark.parametrize(
    "items",
    [
        _paid("Someone"),
        _paid(days=DAYS[:2]),
        _paid(days=("2031-02-01", "2031-02-11", "2031-02-21")),
        _paid(category="wonen"),
        _paid(source="override"),
        [Classified(i.key, {**i.tx, "iban": None}, i.kind, i.category) for i in _paid()],
        [Classified(i.key, i.tx, "own", None) for i in _paid()],
    ],
    ids=["another name", "two months", "one month", "a bill", "category by hand", "no account", "own already"],
)
def test_what_is_no_question(items: list[Classified]) -> None:
    assert own_accounts(items, set()) == []


@pytest.mark.parametrize("name", [f"Savings {IBAN}", f"{IBAN} Savings", "Savings 12345678"])
def test_a_number_in_the_name_is_left_out(name: str) -> None:
    (question,) = own_accounts(_paid(name), set())
    assert question.name == "Savings"
    assert question.id not in IBAN and "0166" not in question.id


@pytest.fixture
async def household(hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory) -> None:
    freezer.move_to(sample.NOW)
    fake_client.transactions = sample.payments()
    fake_client.transactions["uid-sam"] += [raw(-50, day, "Rainy Day Savings", iban=IBAN) for day in DAYS]
    fake_client.balances = sample.balances()
    await setup(hass, sample.add_entries(hass, pem))


async def ask(hass: HomeAssistant, action: str, **fields: Any) -> dict[str, Any]:
    result = await hass.services.async_call(DOMAIN, action, fields, blocking=True, return_response=True)
    await hass.async_block_till_done(wait_background_tasks=True)
    return result


async def test_yes_makes_it_an_own_account(hass: HomeAssistant, household, caplog) -> None:
    (question,) = (await ask(hass, "bank_account_questions"))["questions"]
    assert (question["name"], question["total"], question["count"]) == ("Rainy Day Savings", 150, 3)
    behind = await ask(hass, "bank_transactions", question=question["id"])
    assert sorted(row["date"] for row in behind["transactions"]) == list(DAYS)
    assert -sum(row["amount"] for row in behind["transactions"]) == question["total"]

    def lines() -> dict[str, float]:
        found = hass.states.get("sensor.household_day_budget").attributes["calculation"]["lines"]
        return {line["key"]: line["done"] for line in found}

    before = lines()  # every month the same amount: it was a bill
    answer = await ask(hass, "bank_answer_account_question", question=question["id"], own=True)
    assert answer == {"question": question["id"], "own": True}
    assert (await ask(hass, "bank_account_questions"))["questions"] == []
    assert lines()["own_accounts"] == -50
    assert lines()["fixed_costs"] == before["fixed_costs"] + 50
    assert IBAN in finance(hass).home.own_ibans
    with pytest.raises(ServiceValidationError, match="no open question"):
        await ask(hass, "bank_transactions", question=question["id"])
    # The number is in the household's list of own accounts, nowhere to be read.
    shown = [str(state.as_dict()) for state in hass.states.async_all()]
    assert not any(IBAN in text for text in [*shown, caplog.text, str(answer), str(question)])


async def test_without_dates_a_question_and_a_line_return_all_their_payments(hass: HomeAssistant, household) -> None:
    """Also the ones from before this pay period, which starts on 21 February."""
    for question in (await ask(hass, "bank_account_questions"))["questions"]:
        rows = (await ask(hass, "bank_transactions", question=question["id"]))["transactions"]
        assert min(row["date"] for row in rows) == "2030-12-27"
        assert (len(rows), -sum(row["amount"] for row in rows)) == (question["count"], question["total"])
    for line in hass.states.get("sensor.household_day_budget").attributes["calculation"]["lines"]:
        which = {key: value for key, value in {"line": line["key"], "person": line["person"]}.items() if value}
        rows = (await ask(hass, "bank_transactions", **which))["transactions"]
        done = 0 if line["key"] == "opening" else line["done"]
        assert round(sum(row["amount"] for row in rows), 2) == done, line
        assert all("2031-02-21" <= row["date"] < "2031-03-03" for row in rows)


async def test_no_is_remembered(hass: HomeAssistant, household) -> None:
    (question,) = (await ask(hass, "bank_account_questions"))["questions"]
    await ask(hass, "bank_answer_account_question", question=question["id"], own=False)
    entries = hass.config_entries.async_entries(DOMAIN)
    for step in (hass.config_entries.async_unload, hass.config_entries.async_setup):
        for entry in entries:
            await step(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (await ask(hass, "bank_account_questions"))["questions"] == []
    assert IBAN not in finance(hass).home.own_ibans
