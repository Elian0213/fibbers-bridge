"""The questions only the household can answer: which are asked, and what an answer does."""

from __future__ import annotations

from datetime import date
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.finance.classify import Classified
from custom_components.fibbers_bridge.finance.income import Income
from custom_components.fibbers_bridge.finance.payday import PaydayRule
from custom_components.fibbers_bridge.finance.questions import (
    Awaited,
    one_offs,
    own_accounts,
    salaries,
    shops,
)
from custom_components.fibbers_bridge.household.data import finance
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError, Unauthorized

from . import sample_household as sample
from .conftest import later, setup, ws_call
from .household_data import raw

IBAN = "NL00TEST0000000166"
DAYS = ("2030-12-27", "2031-01-27", "2031-02-27")


def _paid(
    name: str = "Rainy Day Savings", days=DAYS, category: str = "overig", **fields: Any
) -> list[Classified]:
    return [
        Classified(
            f"{name}{day}",
            {"d": day, "a": -50.0, "shop": name, "text": "", "iban": IBAN},
            "spend",
            category,
            **fields,
        )
        for day in days
    ]


def test_regular_money_to_what_looks_like_savings_is_a_question() -> None:
    back = Classified(
        "back",
        {"d": "2031-02-28", "a": 20.0, "shop": "Rainy Day", "text": "", "iban": IBAN},
        "extra_income",
        None,
    )
    (question,) = own_accounts([*_paid(), back], set())
    assert question.keys == {"back", *(f"Rainy Day Savings{day}" for day in DAYS)}
    assert (question.total, question.iban) == (130, IBAN)
    assert question.as_dict() == {
        "id": question.id, "kind": "own_account", "name": "Rainy Day", "total": 130, "count": 4,
    }  # fmt: skip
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
    ids=[
        "another name",
        "two months",
        "one month",
        "a bill",
        "category by hand",
        "no account",
        "own already",
    ],
)
def test_what_is_no_question(items: list[Classified]) -> None:
    assert own_accounts(items, set()) == []


@pytest.mark.parametrize("name", [f"Savings {IBAN}", f"{IBAN} Savings", "Savings 12345678"])
def test_a_number_in_the_name_is_left_out(name: str) -> None:
    (question,) = own_accounts(_paid(name), set())
    assert question.name == "Savings"
    assert question.id not in IBAN and "0166" not in question.id


# --- salaries ------------------------------------------------------------------------


def _income(person: str = "Robin", amount: float | None = 2000, due: str = "2031-02-28") -> Income:
    return Income(
        person=person,
        kind="salary",
        payday=PaydayRule(day=28),
        starts=(date(2031, 1, 28),),
        last_amount=amount,
        next_date=date.fromisoformat(due),
        amount=amount,
        late=False,
    )


def _received(
    amount: float = 2000,
    day: str = "2031-02-28",
    shop: str = "New Works Ltd",
    kind: str = "extra_income",
    key: str = "in",
) -> Classified:
    return Classified(
        key, {"d": day, "a": amount, "shop": shop, "text": "", "iban": None}, kind, None
    )


def _asked(
    *received: Classified, income: Income | None = None, declined: frozenset[str] = frozenset()
):
    return salaries([Awaited("entry", income or _income(), received)], declined)


def test_a_salary_nobody_recognised_is_a_question() -> None:
    (question,) = _asked(_received(2100, "2031-02-27"))
    assert question.as_dict() == {
        "id": question.id, "kind": "salary", "name": "New Works", "person": "Robin", "date": "2031-02-27",
        "total": 2100, "count": 1,
    }  # fmt: skip
    assert (question.entry_id, question.keyword) == ("entry", "new works ltd")
    assert _asked(_received(2100, "2031-02-27"), declined=frozenset({question.id})) == []


@pytest.mark.parametrize(
    ("received", "asked"),
    [
        (_received(day="2031-02-21"), True),
        (_received(day="2031-02-20"), False),  # more than a week early
        (_received(day="2031-03-07"), True),
        (_received(day="2031-03-08"), False),
        (_received(1200), True),  # 60%, as a salary that starts a period
        (_received(1199), False),
        (_received(3334), False),  # and as far the other way
        (_received(kind="refund"), False),
        (_received(kind="reimbursement"), False),
        (_received(kind="own"), False),
        (_received(kind="savings"), False),
        (_received(kind="salary"), False),
        (_received(shop="Belastingdienst"), False),
        (_received(shop="?"), False),  # nothing to find the next one by
    ],
)
def test_what_may_be_a_salary(received: Classified, asked: bool) -> None:
    assert bool(_asked(received)) is asked


def test_no_salary_known_or_already_in_is_no_question() -> None:
    assert _asked(_received(), income=_income(amount=None)) == []
    assert _asked(_received(day="2031-01-28"), income=_income(due="2031-02-01")) == []


def test_one_payment_per_salary_and_one_salary_per_payment() -> None:
    near, far = _received(1900, key="near"), _received(2000, "2031-02-25", key="far")
    (question,) = _asked(far, near)
    assert question.keys == {"near"}
    # On the joint account two banks link: asked about once, for the salary it is nearest to.
    both = [Awaited("a", _income("Sam", 1500), (near,)), Awaited("b", _income(), (near,))]
    assert [question.person for question in salaries(both, set())] == ["Robin"]


@pytest.mark.parametrize(
    ("shop", "keyword"),
    [
        ("New Works B.V.", "new works"),
        ("NEW  WORKS, SOMETOWN", "sometown"),  # the longest part it can be found by
        (f"New Works {IBAN}", "new works"),
        ("CCV*New Works 1234", "new works"),
    ],
)
def test_the_keyword_finds_the_payment(shop: str, keyword: str) -> None:
    (question,) = _asked(_received(shop=shop))
    assert question.keyword == keyword


# --- one-offs and shops --------------------------------------------------------------


def _bought(
    *amounts: float, shop: str = "Example Garage", category: str = "vervoer", **fields: Any
) -> list[Classified]:
    """A payment on the 1st of each month up to February 2031, the last one last."""
    first = 24374 - len(amounts)  # months since year 0
    return [
        Classified(
            f"{shop}{n}",
            {
                "d": f"{(first + n) // 12}-{(first + n) % 12 + 1:02d}-01",
                "a": -amount,
                "shop": shop,
                "text": "",
                "iban": None,
            },
            "spend",
            category,
            **fields,
        )
        for n, amount in enumerate(amounts)
    ]


SINCE = date(2031, 1, 1)


def test_far_more_than_a_shop_normally_gets_is_a_question() -> None:
    (question,) = one_offs(_bought(30, 50, 40, 250), set(), SINCE, set())
    assert question.as_dict() == {
        "id": question.id, "kind": "one_off", "name": "Example Garage", "date": "2031-02-01", "total": 250, "count": 1,
        "usual": 40,
    }  # fmt: skip
    assert question.keys == {"Example Garage3"}
    assert one_offs(_bought(30, 50, 40, 250), set(), SINCE, {question.id}) == []


@pytest.mark.parametrize(
    "items",
    [
        _bought(30, 50, 40, 199.99),
        _bought(30, 50, 40.1, 200),
        _bought(50, 40, 250),
        _bought(30, 50, 40, 250, category="eenmalig"),
        _bought(30, 50, 40, 250, source="override"),
        _bought(30, 50, 40, 250, 40, 40),
    ],
    ids=[
        "under 200",
        "under five times",
        "two earlier ones",
        "a one-off already",
        "by hand",
        "too long ago",
    ],
)
def test_what_is_no_one_off(items: list[Classified]) -> None:
    assert one_offs(items, set(), SINCE, set()) == []


def test_a_bill_is_no_one_off() -> None:
    assert one_offs(_bought(30, 50, 40, 250), {"Example Garage3"}, SINCE, set()) == []


def test_shops_that_matter_are_asked_a_category_the_largest_first() -> None:
    back = Classified(
        "back",
        {"d": "2031-02-03", "a": 10.0, "shop": "Small", "text": "", "iban": None},
        "refund",
        "overig",
    )
    items = [
        *_bought(10, 15, shop="Little", category="overig"),
        *_bought(200, 20, 20, shop="Early", category="overig"),  # 40 of it since January
        *_bought(15, 15, shop="Small", category="overig"),
        back,
        *_bought(300, shop="Known", category="hobby"),
    ]
    found = shops(items, SINCE)
    assert [(question.name, question.total) for question in found] == [
        ("Early", 40),
        ("Little", 25),
    ]
    assert found[0].as_dict() == {
        "id": found[0].id,
        "kind": "category",
        "name": "Early",
        "total": 40,
        "count": 2,
    }


# --- in Home Assistant ---------------------------------------------------------------


@pytest.fixture
async def household(
    hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(sample.NOW)
    fake_client.transactions = sample.payments()
    fake_client.transactions["uid-sam"] += [
        raw(-50, day, "Rainy Day Savings", iban=IBAN) for day in DAYS
    ]
    fake_client.balances = sample.balances()
    await setup(hass, sample.add_entries(hass, pem))


async def ask(hass: HomeAssistant, action: str, **fields: Any) -> dict[str, Any]:
    result = await hass.services.async_call(
        DOMAIN, action, fields, blocking=True, return_response=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    return result


async def open_accounts(hass: HomeAssistant) -> list[dict[str, Any]]:
    return [
        one
        for one in (await ask(hass, "bank_questions"))["questions"]
        if one["kind"] == "own_account"
    ]


async def test_yes_makes_it_an_own_account(hass: HomeAssistant, household, caplog) -> None:
    (question,) = await open_accounts(hass)
    assert (question["name"], question["total"], question["count"]) == ("Rainy Day Savings", 150, 3)
    behind = await ask(hass, "bank_transactions", question=question["id"])
    assert sorted(row["date"] for row in behind["transactions"]) == list(DAYS)
    assert -sum(row["amount"] for row in behind["transactions"]) == question["total"]

    def lines() -> dict[str, float]:
        found = hass.states.get("sensor.household_day_budget").attributes["calculation"]["lines"]
        return {line["key"]: line["done"] for line in found}

    before = lines()  # every month the same amount: it was a bill
    answer = await ask(hass, "bank_answer_question", question=question["id"], yes=True)
    assert answer == {"question": question["id"], "yes": True}
    assert await open_accounts(hass) == []
    assert lines()["own_accounts"] == -50
    assert lines()["fixed_costs"] == before["fixed_costs"] + 50
    assert IBAN in finance(hass).home.own_ibans
    with pytest.raises(ServiceValidationError, match="no open question"):
        await ask(hass, "bank_transactions", question=question["id"])
    # The number is in the household's list of own accounts, nowhere to be read.
    shown = [str(state.as_dict()) for state in hass.states.async_all()]
    assert not any(IBAN in text for text in [*shown, caplog.text, str(answer), str(question)])


async def test_without_dates_a_question_and_a_line_return_all_their_payments(
    hass: HomeAssistant, household
) -> None:
    """Also the ones from before this pay period, which starts on 21 February."""
    for question in await open_accounts(hass):
        rows = (await ask(hass, "bank_transactions", question=question["id"]))["transactions"]
        assert min(row["date"] for row in rows) == "2030-12-27"
        assert (len(rows), -sum(row["amount"] for row in rows)) == (
            question["count"],
            question["total"],
        )
    for line in hass.states.get("sensor.household_day_budget").attributes["calculation"]["lines"]:
        which = {
            key: value
            for key, value in {"line": line["key"], "person": line["person"]}.items()
            if value
        }
        rows = (await ask(hass, "bank_transactions", **which))["transactions"]
        done = 0 if line["key"] == "opening" else line["done"]
        assert round(sum(row["amount"] for row in rows), 2) == done, line
        assert all("2031-02-21" <= row["date"] < "2031-03-03" for row in rows)


async def test_no_is_remembered(hass: HomeAssistant, household) -> None:
    (question,) = await open_accounts(hass)
    await ask(hass, "bank_answer_question", question=question["id"], yes=False)
    entries = hass.config_entries.async_entries(DOMAIN)
    for step in (hass.config_entries.async_unload, hass.config_entries.async_setup):
        for entry in entries:
            await step(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert await open_accounts(hass) == []
    assert IBAN not in finance(hass).home.own_ibans


# --- every kind, and its answer ------------------------------------------------------


@pytest.fixture
async def asking(
    hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    """Robin's February salary came from another employer, and Sam's garage was dear."""
    freezer.move_to(sample.NOW)
    found = sample.payments()
    robin = [
        tx for tx in found["uid-robin"] if tx["entry_reference"] != "Northwind Ltd-2031-02-28-1960"
    ]
    robin.append(raw(1960, "2031-02-28", "New Works Ltd", iban="NL00TEST0000000188"))
    found["uid-robin"] = robin
    found["uid-sam"] += [raw(-50, day, "Rainy Day Savings", iban=IBAN) for day in DAYS]
    garage = (("2030-12-22", 30), ("2031-01-09", 40), ("2031-02-04", 50), ("2031-02-27", 250))
    found["uid-sam"] += [raw(-amount, day, "Shell") for day, amount in garage]
    fake_client.transactions = found
    fake_client.balances = sample.balances()
    await setup(hass, sample.add_entries(hass, pem))


async def _open(hass: HomeAssistant) -> dict[str, dict[str, Any]]:
    """The first question of every kind."""
    found: dict[str, dict[str, Any]] = {}
    for question in (await ask(hass, "bank_questions"))["questions"]:
        found.setdefault(question["kind"], question)
    return found


def _budget(hass: HomeAssistant) -> dict[str, Any]:
    return hass.states.get("sensor.household_day_budget").attributes


async def test_every_kind_in_its_order(hass: HomeAssistant, asking, hass_ws_client, caplog) -> None:
    client = await hass_ws_client(hass)
    found = (await ws_call(client, {"type": "fibbers_bridge/questions"}))["result"]["questions"]
    assert [question["kind"] for question in found][:4] == [
        "salary",
        "own_account",
        "one_off",
        "category",
    ]
    salary, own, one_off, shop = found[:4]
    assert (salary["name"], salary["person"], salary["total"], salary["date"]) == (
        "New Works",
        "Robin",
        1960,
        "2031-02-28",
    )
    assert (one_off["name"], one_off["total"], one_off["usual"]) == ("Shell", 250, 40)
    assert (shop["name"], shop["total"] >= 25) == ("Daily Basket", True)
    assert _budget(hass)["income_check"] == {"question": salary["id"], "person": "Robin"}
    assert (own["name"], own["total"], own["count"]) == ("Rainy Day Savings", 150, 3)
    # The payments behind each one add up to it, and nothing shows an account number.
    for question in found:
        rows = (await ask(hass, "bank_transactions", question=question["id"]))["transactions"]
        assert (len(rows), abs(round(sum(row["amount"] for row in rows), 2))) == (
            question["count"],
            question["total"],
        )
    shown = [str(state.as_dict()) for state in hass.states.async_all()]
    assert not any("NL00TEST" in text for text in [*shown, caplog.text, str(found)])


async def test_yes_makes_it_the_salary(hass: HomeAssistant, asking) -> None:
    assert next(
        i for i in _budget(hass)["incomes"] if i["person"] == "Robin" and i["kind"] == "salary"
    )["late"]
    question = (await _open(hass))["salary"]
    answer = await ask(hass, "bank_answer_question", question=question["id"], yes=True)
    assert answer == {"question": question["id"], "yes": True}
    options = hass.config_entries.async_get_entry("entry-robin").options
    assert options["income_match"] == "northwind, new works ltd"
    robin = next(
        i for i in _budget(hass)["incomes"] if i["person"] == "Robin" and i["kind"] == "salary"
    )
    assert (robin["last_date"], robin["late"]) == ("2031-02-28", False)
    assert _budget(hass)["income_check"] is None and "salary" not in await _open(hass)


async def test_yes_makes_it_a_one_off(hass: HomeAssistant, asking) -> None:
    question = (await _open(hass))["one_off"]
    await ask(hass, "bank_answer_question", question=question["id"], yes=True)
    assert "one_off" not in await _open(hass)
    rows = (await ask(hass, "bank_transactions", category="eenmalig", start_date="2031-02-01"))[
        "transactions"
    ]
    assert [(row["amount"], row["category_source"]) for row in rows] == [(-250, "override")]


async def test_yes_makes_it_an_own_account_here_too(hass: HomeAssistant, asking) -> None:
    question = (await _open(hass))["own_account"]
    await ask(hass, "bank_answer_question", question=question["id"], yes=True)
    assert IBAN in finance(hass).home.own_ibans


@pytest.mark.parametrize("kind", ["salary", "own_account", "one_off"])
async def test_every_no_is_remembered(
    hass: HomeAssistant, asking, freezer: FrozenDateTimeFactory, kind: str
) -> None:
    question = (await _open(hass))[kind]
    await ask(hass, "bank_answer_question", question=question["id"], yes=False)
    assert kind not in await _open(hass)
    entries = hass.config_entries.async_entries(DOMAIN)
    for step in (hass.config_entries.async_unload, hass.config_entries.async_setup):
        for entry in entries:
            await step(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await later(hass, freezer, 9)
    assert kind not in await _open(hass)


async def test_answers_that_make_no_sense(hass: HomeAssistant, asking) -> None:
    found = await _open(hass)
    with pytest.raises(ServiceValidationError, match="asks for a category"):
        await ask(hass, "bank_answer_question", question=found["category"]["id"], yes=True)
    with pytest.raises(ServiceValidationError, match="no open question"):
        await ask(hass, "bank_answer_question", question="abc", yes=True)


async def test_ten_questions_at_most(
    hass: HomeAssistant, asking, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    names = [f"Shop {letter}" for letter in "abcdefghijkl"]
    fake_client.transactions["uid-joint"] += [
        raw(-30 - n, "2031-03-01", name) for n, name in enumerate(names)
    ]
    await later(hass, freezer, 9)
    found = (await ask(hass, "bank_questions"))["questions"]
    assert len(found) == 10
    totals = [question["total"] for question in found if question["kind"] == "category"]
    assert totals == sorted(totals, reverse=True)
    counted = await hass.services.async_call(
        DOMAIN, "bank_query", {"range": {"months": 3}, "categories": ["overig"], "group_by": ["shop"]},
        blocking=True, return_response=True,
    )  # fmt: skip
    assert len(counted["rows"]) > 10  # the rest stays without a category


async def test_questions_are_for_admins(
    hass: HomeAssistant, asking, hass_ws_client, hass_read_only_user, freezer: FrozenDateTimeFactory
) -> None:
    for action, fields in (
        ("bank_questions", {}),
        ("bank_answer_question", {"question": "abc", "yes": True}),
    ):
        with pytest.raises(Unauthorized):
            await hass.services.async_call(
                DOMAIN, action, fields, blocking=True, return_response=True,
                context=Context(user_id=hass_read_only_user.id),
            )  # fmt: skip
    refresh_token = await hass.auth.async_create_refresh_token(
        hass_read_only_user, "https://example.com/app"
    )
    client = await hass_ws_client(hass, hass.auth.async_create_access_token(refresh_token))
    for message in (
        {"type": "fibbers_bridge/questions"},
        {"type": "fibbers_bridge/answer_question", "question": "abc", "yes": True},
    ):
        assert (await ws_call(client, message))["error"]["code"] == "unauthorized"
