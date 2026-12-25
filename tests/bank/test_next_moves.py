"""`moves` on the savings sensor, on the household of `sample_household`."""

from __future__ import annotations

import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.bank.api import EnableBankingError
from custom_components.fibbers_bridge.const import HOUSEHOLD_UNIQUE_ID
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant

from . import sample_household as sample
from .conftest import household, set_household, setup
from .household_data import raw
from .test_day_complete import read
from .test_not_booked_yet import Purse, purse_fixture  # noqa: F401

EXAMPLES = json.loads(
    (Path(__file__).parent / "data" / "plan_page.json").read_text(encoding="utf-8")
)
JOINT, ROBIN = "Joint", "Robin"


def moves(hass: HomeAssistant) -> list[dict[str, Any]]:
    return hass.states.get("sensor.household_savings").attributes["moves"]


def to_accounts(hass: HomeAssistant) -> dict[str, tuple[str, float]]:
    return {
        one["account"]: (one["date"], one["amount"])
        for one in moves(hass)
        if one["to"] == "account"
    }


def add_cost(hass: HomeAssistant, title: str, data: dict[str, Any]) -> None:
    """A fixed cost, before the household is set up."""
    entry = household(hass)
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(data), subentry_type="fixed_cost", title=title, unique_id=None
        ),
    )


async def start(
    hass: HomeAssistant, pem: str, client: Any, freezer: FrozenDateTimeFactory, **change: float
) -> None:
    freezer.move_to(sample.NOW)
    client.transactions = sample.payments()
    client.balances = sample.balances({f"uid-{name}": amount for name, amount in change.items()})
    await setup(hass, sample.add_entries(hass, pem))


@pytest.mark.parametrize(
    ("change", "answer"), [({}, "moves"), ({"robin": -460.44}, "moves_when_robin_has_10")]
)
async def test_the_examples(
    hass: HomeAssistant,
    pem: str,
    fake_client,
    freezer: FrozenDateTimeFactory,
    change: dict[str, float],
    answer: str,
) -> None:
    await start(hass, pem, fake_client, freezer, **change)
    found = moves(hass)
    expected = [
        {**{k: v for k, v in one.items() if k != "lowest"}, "from": None}
        for one in EXAMPLES[answer]
    ]
    assert [{k: v for k, v in one.items() if k != "entity"} for one in found] == expected
    balances = {JOINT: 1412.3, ROBIN: 470.44 + change.get("robin", 0)}
    for one in found:
        if one["to"] == "savings":
            assert one["entity"] is None
        else:
            assert float(hass.states.get(one["entity"]).state) == pytest.approx(
                balances[one["account"]]
            )


async def test_two_accounts_short_at_once(
    hass: HomeAssistant, pem: str, fake_client, freezer
) -> None:
    await start(hass, pem, fake_client, freezer, robin=-460.44, sam=-230)
    assert to_accounts(hass) == {
        ROBIN: ("2031-03-03", 20),
        JOINT: ("2031-03-16", 10),
        "Sam": ("2031-03-15", 10),
    }
    assert len(moves(hass)) == 4


async def test_without_a_goal_only_the_accounts(
    hass: HomeAssistant, pem: str, fake_client, freezer
) -> None:
    await start(hass, pem, fake_client, freezer, joint=-400)
    await set_household(hass, goal_amount=0)
    assert [one["to"] for one in moves(hass)] == ["account"]


async def test_a_bank_that_is_not_loaded_gives_no_account_moves(
    hass: HomeAssistant, pem: str, fake_client, freezer
) -> None:
    await start(hass, pem, fake_client, freezer)
    assert to_accounts(hass)
    await hass.config_entries.async_unload("entry-robin")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert to_accounts(hass) == {} and moves(hass)


async def test_an_account_that_was_never_read_gives_none_either(
    hass: HomeAssistant, pem: str, fake_client, freezer, monkeypatch
) -> None:
    get = fake_client.get_transactions

    async def robin_fails(self, uid: str, **kwargs):
        if uid == "uid-robin":
            raise EnableBankingError("closed")
        return await get(self, uid, **kwargs)

    monkeypatch.setattr(fake_client, "get_transactions", robin_fails)
    await start(hass, pem, fake_client, freezer)
    assert to_accounts(hass) == {}


async def test_an_account_two_banks_link_counts_once(
    hass: HomeAssistant, pem: str, fake_client, freezer
) -> None:
    freezer.move_to(sample.NOW)
    fake_client.transactions, fake_client.balances = sample.payments(), sample.balances()
    first = sample.add_entries(hass, pem)
    second = hass.config_entries.async_get_entry("entry-robin")
    hass.config_entries.async_update_entry(
        second,
        data={**second.data, "accounts": [*second.data["accounts"], sample.account("joint")]},
        options={**second.options, "account_roles": {"hash-joint": "joint"}},
    )
    await setup(hass, first)
    assert to_accounts(hass) == {JOINT: ("2031-03-16", 10)}


async def test_a_cost_goes_from_the_account_that_paid_it_last(
    hass: HomeAssistant, pem: str, fake_client, freezer
) -> None:
    freezer.move_to(sample.NOW)
    fake_client.transactions, fake_client.balances = sample.payments(), sample.balances()
    paid = fake_client.transactions["uid-joint"]
    energy = next(tx for tx in paid if tx["entry_reference"] == "bill-5")
    paid.remove(energy)
    fake_client.transactions["uid-sam"].append(energy)
    paid.append(raw(-96.2, "2031-01-12", "Gridline Energy", text="Energy", ref="before"))
    fake_client.balances = sample.balances({"uid-sam": -200})
    await setup(hass, sample.add_entries(hass, pem))
    # Sam has 36.15: 96.20 on the 12th, 8.99 and 2.95 later. The joint account no longer pays it.
    assert to_accounts(hass) == {"Sam": ("2031-03-11", 80)}


INSURED = (("Sam", 24, 150.0), ("Robin", 27, 140.0))


@pytest.mark.parametrize(
    ("today", "short"),
    [
        ("2031-02-23", {"Sam": ("2031-02-23", 50), ROBIN: ("2031-02-26", 40)}),
        ("2031-02-25", {ROBIN: ("2031-02-26", 40)}),
        ("2031-02-28", {}),
    ],
    ids=["before", "after Sam", "after both"],
)
async def test_two_people_with_a_cost_at_one_company(
    hass: HomeAssistant,
    pem: str,
    fake_client,
    freezer,
    monkeypatch,
    today: str,
    short: dict[str, tuple[str, float]],
) -> None:
    """Sam and Robin each have 100, and both pay the same insurer from their own account."""
    freezer.move_to(f"{today}T12:00:00-08:00")
    found = {
        uid: [tx for tx in rows if tx["booking_date"] <= today]
        for uid, rows in sample.payments().items()
    }
    for who, day, amount in INSURED:
        uid = f"uid-{who.lower()}"
        # Nothing else of theirs is still to come.
        monkeypatch.setattr(sample, "BILLS", [bill for bill in sample.BILLS if bill[1] != who])
        found[uid] += [
            raw(-amount, f"2031-{month}-{day}", "Harbour Health", ref=f"{who}-{month}")
            for month in ("01", "02")
            if f"2031-{month}-{day}" <= today
        ]
    fake_client.transactions = found
    fake_client.balances = sample.balances({"uid-sam": 100 - 236.15, "uid-robin": 100 - 470.44})
    first = sample.add_entries(hass, pem)
    for who, day, amount in INSURED:
        data = {
            "match": "Harbour Health",
            "day": day,
            "amount": amount,
            "owner": who,
            "ignore": False,
        }
        add_cost(hass, "Health insurance", data)
    await setup(hass, first)
    asked = to_accounts(hass)
    assert {account: move for account, move in asked.items() if account != JOINT} == short


# From here on the bridge knows what isn't booked yet. It's Wednesday 5 March; the insurance is
# paid without lowering the balance, so 118.40 is there to go: the joint account ends on 117.65.


async def test_a_bill_off_the_balance_is_not_taken_off_again(
    hass: HomeAssistant, purse: Purse, freezer
) -> None:
    assert to_accounts(hass) == {}
    purse.pay(110)
    await read(hass, freezer, "2031-03-06T13:30")
    assert to_accounts(hass) == {}  # 7.65 left
    # One rent of the two is off the balance, and not booked yet.
    purse.pay(422.5)
    await read(hass, freezer, "2031-03-07T09:30")
    assert to_accounts(hass) == {}


async def test_what_is_paid_and_not_booked_counts_once(
    hass: HomeAssistant, purse: Purse, freezer
) -> None:
    purse.pay(120)
    await read(hass, freezer, "2031-03-06T13:30")
    assert to_accounts(hass) == {JOINT: ("2031-03-16", 10)}  # 2.35 short, not 122.35


async def a_bill_of_robin(
    hass: HomeAssistant, purse: Purse, freezer, balance: float, amount: float, day: int
) -> None:
    """Robin has `balance` and one bill, read on the morning of the 6th."""
    home = hass.config_entries.async_entries("fibbers_bridge")
    entry = next(one for one in home if one.unique_id == HOUSEHOLD_UNIQUE_ID)
    phone = next(one for one in entry.subentries.values() if one.title == "Blinkfone")
    hass.config_entries.async_update_subentry(
        entry, phone, data={**phone.data, "day": day, "amount": amount}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    # Paid last month for the same amount, on its day.
    robin = purse.client.transactions["uid-robin"]
    robin[:] = [tx for tx in robin if tx["entry_reference"] != "bill-1"]
    robin.append(raw(-amount, f"2031-02-{day:02d}", "Blinkfone", ref="phone"))
    # The balance goes down with a payment that is booked, so nothing is open.
    gone = round(470.44 - balance, 2)
    robin.append(raw(-gone, "2031-03-05", "Daily Basket", ref="before"))
    purse.pay(gone, "robin")
    await read(hass, freezer, "2031-03-06T09:30")


async def test_only_its_own_account_pays_a_bill(hass: HomeAssistant, purse: Purse, freezer) -> None:
    await a_bill_of_robin(hass, purse, freezer, 10, 24, 7)
    assert to_accounts(hass)[ROBIN] == ("2031-03-06", 20)
    # Sam pays as much with a card: Robin's bill is still to come.
    purse.pay(24, "sam")
    await read(hass, freezer, "2031-03-06T13:30")
    assert to_accounts(hass)[ROBIN] == ("2031-03-06", 20)


async def test_with_the_same_amount_on_both_its_own_goes_first(
    hass: HomeAssistant, purse: Purse, freezer
) -> None:
    await a_bill_of_robin(hass, purse, freezer, 34, 24, 7)
    assert ROBIN not in to_accounts(hass)
    purse.pay(24, "sam")
    purse.pay(24, "robin")  # the bill: 10 left, and nothing more to pay
    await read(hass, freezer, "2031-03-06T13:30")
    assert ROBIN not in to_accounts(hass)


async def test_money_that_is_not_listed_is_only_the_income_of_its_account(
    hass: HomeAssistant, purse: Purse, freezer
) -> None:
    # 10 and the allowance of 87 on the 7th, for a bill of 100 on the 10th.
    await a_bill_of_robin(hass, purse, freezer, 10, 100, 10)
    assert to_accounts(hass)[ROBIN] == ("2031-03-09", 10)
    # As much on Sam's account isn't Robin's allowance.
    purse.pay(-87, "sam")
    await read(hass, freezer, "2031-03-06T13:30")
    assert to_accounts(hass)[ROBIN] == ("2031-03-09", 10)
    # On Robin's it is: in the balance, so not expected on top of it.
    purse.pay(-87, "robin")
    await read(hass, freezer, "2031-03-06T20:30")
    assert to_accounts(hass)[ROBIN] == ("2031-03-09", 10)


def to_savings(hass: HomeAssistant) -> list[tuple[str, float]]:
    return [(one["date"], one["amount"]) for one in moves(hass) if one["to"] == "savings"]


def planned(hass: HomeAssistant) -> list[str]:
    plan = hass.states.get("sensor.household_savings").attributes["plan"]
    return [row["date"] for row in plan if not row["done"]]


OUT = raw(-350, "2031-03-06", "To savings", iban=sample.IBANS["savings"], ref="saved-out")
IN = raw(350, "2031-03-06", "From joint", iban=sample.IBANS["joint"], ref="saved-in")


@pytest.mark.parametrize("halfway", ["left", "arrived", "listed by the joint account"])
async def test_a_saving_that_left_is_not_asked_again(
    hass: HomeAssistant, purse: Purse, freezer, halfway: str
) -> None:
    await read(hass, freezer, "2031-03-06T09:30")
    assert to_savings(hass)[0] == ("2031-03-07", 350)
    short = to_accounts(hass)
    purse.pay(350)
    if halfway == "arrived":
        purse.pay(-350, "savings")
    elif halfway != "left":
        purse.book(OUT)
    await read(hass, freezer, "2031-03-06T13:30")
    assert to_savings(hass)[0][0] == "2031-03-21"
    assert planned(hass)[0] == "2031-03-07"  # the plan waits for the bank
    assert to_accounts(hass) == short  # nor is it taken off the joint account twice
    if halfway != "arrived":
        purse.pay(-350, "savings")
    if halfway != "listed by the joint account":
        purse.book(OUT)
    purse.book(IN, account="savings")
    await read(hass, freezer, "2031-03-07T09:30")
    assert planned(hass)[0] == to_savings(hass)[0][0] == "2031-03-21"
    assert to_savings(hass)[0] == ("2031-03-21", 600)
    assert to_accounts(hass) == short


async def short_joint(hass: HomeAssistant, purse: Purse, freezer) -> None:
    purse.pay(130)
    await read(hass, freezer, "2031-03-06T09:30")
    assert to_accounts(hass) == {JOINT: ("2031-03-11", 20)}


async def test_a_move_goes_once_the_money_is_in_and_not_booked(
    hass: HomeAssistant, purse: Purse, freezer
) -> None:
    await short_joint(hass, purse, freezer)
    purse.pay(-20)
    purse.pay(20, "sam")
    await read(hass, freezer, "2031-03-06T13:30")
    assert to_accounts(hass) == {}
    # Then only the account it left has it booked: it isn't counted a second time either.
    purse.book(
        raw(-20, "2031-03-06", "Joint", iban=sample.IBANS["joint"], ref="out"), account="sam"
    )
    await read(hass, freezer, "2031-03-06T20:30")
    assert to_accounts(hass) == {}
    purse.book(raw(20, "2031-03-06", "Sam", iban=sample.IBANS["sam"], ref="in"))
    await read(hass, freezer, "2031-03-07T09:30")
    assert to_accounts(hass) == {}


async def test_a_move_goes_when_only_the_other_side_has_it(
    hass: HomeAssistant, purse: Purse, freezer
) -> None:
    await short_joint(hass, purse, freezer)
    purse.pay(20, "sam")
    purse.book(
        raw(-20, "2031-03-06", "Joint", iban=sample.IBANS["joint"], ref="out"), account="sam"
    )
    await read(hass, freezer, "2031-03-06T13:30")
    assert to_accounts(hass) == {}
    # And it stays away when it arrives.
    purse.pay(-20)
    purse.book(raw(20, "2031-03-07", "Sam", iban=sample.IBANS["sam"], ref="in"))
    await read(hass, freezer, "2031-03-07T09:30")
    assert to_accounts(hass) == {}
