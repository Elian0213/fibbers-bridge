"""`moves` on the savings sensor, on the household of `sample_household`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.bank.api import EnableBankingError
from homeassistant.core import HomeAssistant

from . import sample_household as sample
from .conftest import set_household, setup
from .household_data import raw
from .test_day_complete import read
from .test_not_booked_yet import Purse, purse  # noqa: F401 - the fixture

EXAMPLES = json.loads((Path(__file__).parent / "data" / "plan_page.json").read_text(encoding="utf-8"))
JOINT, ROBIN = "Joint", "Robin"


def moves(hass: HomeAssistant) -> list[dict[str, Any]]:
    return hass.states.get("sensor.household_savings").attributes["moves"]


def to_accounts(hass: HomeAssistant) -> dict[str, tuple[str, float]]:
    return {one["account"]: (one["date"], one["amount"]) for one in moves(hass) if one["to"] == "account"}


async def start(hass: HomeAssistant, pem: str, client: Any, freezer: FrozenDateTimeFactory, **change: float) -> None:
    freezer.move_to(sample.NOW)
    client.transactions = sample.payments()
    client.balances = sample.balances({f"uid-{name}": amount for name, amount in change.items()})
    await setup(hass, sample.add_entries(hass, pem))


@pytest.mark.parametrize(("change", "answer"), [({}, "moves"), ({"robin": -460.44}, "moves_when_robin_has_10")])
async def test_the_examples(
    hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory, change: dict[str, float], answer: str
) -> None:
    await start(hass, pem, fake_client, freezer, **change)
    found = moves(hass)
    expected = [{k: v for k, v in one.items() if k != "lowest"} for one in EXAMPLES[answer]]
    assert [{k: v for k, v in one.items() if k != "entity"} for one in found] == expected
    balances = {JOINT: 1412.3, ROBIN: 470.44 + change.get("robin", 0)}
    for one in found:
        if one["to"] == "savings":
            assert one["entity"] is None
        else:
            assert float(hass.states.get(one["entity"]).state) == pytest.approx(balances[one["account"]])


async def test_two_accounts_short_at_once(hass: HomeAssistant, pem: str, fake_client, freezer) -> None:
    await start(hass, pem, fake_client, freezer, robin=-460.44, sam=-230)
    assert to_accounts(hass) == {ROBIN: ("2031-03-03", 20), JOINT: ("2031-03-16", 10), "Sam": ("2031-03-15", 10)}
    assert len(moves(hass)) == 4


async def test_without_a_goal_only_the_accounts(hass: HomeAssistant, pem: str, fake_client, freezer) -> None:
    await start(hass, pem, fake_client, freezer, joint=-400)
    await set_household(hass, goal_amount=0)
    assert [one["to"] for one in moves(hass)] == ["account"]


async def test_a_bank_that_is_not_loaded_gives_no_account_moves(hass: HomeAssistant, pem: str, fake_client, freezer) -> None:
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


async def test_an_account_two_banks_link_counts_once(hass: HomeAssistant, pem: str, fake_client, freezer) -> None:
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


async def test_a_cost_goes_from_the_account_that_paid_it_last(hass: HomeAssistant, pem: str, fake_client, freezer) -> None:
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


# From here on the bridge knows what isn't booked yet. It's Wednesday 5 March; the insurance is
# paid without lowering the balance, so 118.40 is there to go: the joint account ends on 117.65.


async def test_a_bill_off_the_balance_is_not_taken_off_again(hass: HomeAssistant, purse: Purse, freezer) -> None:  # noqa: F811
    assert to_accounts(hass) == {}
    purse.pay(110)
    await read(hass, freezer, "2031-03-06T13:30")
    assert to_accounts(hass) == {}  # 7.65 left
    # One rent of the two is off the balance, and not booked yet.
    purse.pay(422.5)
    await read(hass, freezer, "2031-03-07T09:30")
    assert to_accounts(hass) == {}


async def test_what_is_paid_and_not_booked_counts_once(hass: HomeAssistant, purse: Purse, freezer) -> None:  # noqa: F811
    purse.pay(120)
    await read(hass, freezer, "2031-03-06T13:30")
    assert to_accounts(hass) == {JOINT: ("2031-03-16", 10)}  # 2.35 short, not 122.35


async def short_joint(hass: HomeAssistant, purse: Purse, freezer) -> None:  # noqa: F811
    purse.pay(130)
    await read(hass, freezer, "2031-03-06T09:30")
    assert to_accounts(hass) == {JOINT: ("2031-03-11", 20)}


async def test_a_move_goes_once_the_money_is_in_and_not_booked(hass: HomeAssistant, purse: Purse, freezer) -> None:  # noqa: F811
    await short_joint(hass, purse, freezer)
    purse.pay(-20)
    purse.pay(20, "sam")
    await read(hass, freezer, "2031-03-06T13:30")
    assert to_accounts(hass) == {}
    # Then only the account it left has it booked: it isn't counted a second time either.
    purse.book(raw(-20, "2031-03-06", "Joint", iban=sample.IBANS["joint"], ref="out"), account="sam")
    await read(hass, freezer, "2031-03-06T20:30")
    assert to_accounts(hass) == {}
    purse.book(raw(20, "2031-03-06", "Sam", iban=sample.IBANS["sam"], ref="in"))
    await read(hass, freezer, "2031-03-07T09:30")
    assert to_accounts(hass) == {}


async def test_a_move_goes_when_only_the_other_side_has_it(hass: HomeAssistant, purse: Purse, freezer) -> None:  # noqa: F811
    await short_joint(hass, purse, freezer)
    purse.pay(20, "sam")
    purse.book(raw(-20, "2031-03-06", "Joint", iban=sample.IBANS["joint"], ref="out"), account="sam")
    await read(hass, freezer, "2031-03-06T13:30")
    assert to_accounts(hass) == {}
    # And it stays away when it arrives.
    purse.pay(-20)
    purse.book(raw(20, "2031-03-07", "Sam", iban=sample.IBANS["sam"], ref="in"))
    await read(hass, freezer, "2031-03-07T09:30")
    assert to_accounts(hass) == {}
