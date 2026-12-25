"""Cases of the household of `sample_household` that take more than one step to work out, with the
amounts that matter in each."""

from __future__ import annotations

from datetime import date
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.finance.merchants import person_key
from custom_components.fibbers_bridge.household import config
from homeassistant.core import HomeAssistant

from . import sample_household as sample
from .conftest import household_mock, setup, sub
from .household_data import raw
from .test_day_complete import budget, read
from .test_not_booked_yet import Purse, free, open_, purse_fixture  # noqa: F401
from .test_set_aside_household import make


def _to_come(hass: HomeAssistant) -> dict[str, float]:
    flow = budget(hass)["period_flow"]
    return {key: flow[key] for key in ("bills", "to_savings", "free")}


async def test_a_late_bill_and_one_that_costs_more(
    hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    """On 16 March half of the rent and the phone aren't paid, and energy was 109.70, not 96.20."""
    freezer.move_to("2031-03-16T12:00:00-07:00")
    fake_client.transactions = sample.payments()
    fake_client.transactions["uid-joint"] += [
        raw(-118.4, "2031-03-05", "Haven Insurance", ref="insurance"),
        raw(-422.5, "2031-03-07", "Landlord Co", text="Huur", ref="rent"),
        raw(-109.7, "2031-03-13", "Gridline Energy", ref="energy"),
    ]
    fake_client.balances = sample.balances({"uid-joint": -650.6})
    await setup(hass, sample.add_entries(hass, pem))
    due = [(row["name"], row["status"], row["amount"]) for row in budget(hass)["fixed_costs_due"]]
    assert [row for row in due if row[1] == "late"] == [
        ("Blinkfone", "late", 24),
        ("Landlord Co", "late", 422.5),
    ]
    assert ("Gridline Energy", "paid", 109.7) in due
    # The two late ones, and the three small ones of the 16th to the 18th.
    assert _to_come(hass) == {"bills": 461.89, "to_savings": 350, "free": 743.4}
    assert budget(hass)["today"]["budget"] == 148.68  # over five days


async def test_without_a_salary_the_period_goes_by_the_day_number(
    hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(sample.NOW)
    fake_client.transactions = {
        uid: [tx for tx in rows if tx["remittance_information"] != ["Wages"]]
        for uid, rows in sample.payments().items()
    }
    fake_client.balances = sample.balances()
    await setup(hass, sample.add_entries(hass, pem))
    now = budget(hass)
    assert (now["period"]["start"], now["period"]["end"]) == ("2031-02-21", "2031-03-20")
    assert (now["next_period"]["income"], now["next_period"]["per_day"]) == (174, 0)
    assert _to_come(hass) == {"bills": 1098.99, "to_savings": 350, "free": 756.9}


async def test_money_in_and_a_purchase_that_is_cancelled(
    hass: HomeAssistant, purse: Purse, freezer: FrozenDateTimeFactory
) -> None:
    was = free(hass)
    purse.pay(37)
    await read(hass, freezer, "2031-03-06T09:30")
    assert (free(hass) - was, open_(hass)) == (pytest.approx(-37), (37, 0))
    # The balance can be from just before the money came in, so for one read nothing is said.
    purse.pay(-30)
    purse.book(raw(30, "2031-03-06", "Riverside Thrift", ref="today"))
    await read(hass, freezer, "2031-03-06T11:30")
    assert (free(hass) - was, open_(hass)) == (pytest.approx(-7), (0, 0))
    await read(hass, freezer, "2031-03-06T14:30")
    assert (free(hass) - was, open_(hass)) == (pytest.approx(-7), (37, 0))
    purse.pay(-20)
    await read(hass, freezer, "2031-03-06T16:30")
    assert (free(hass) - was, open_(hass)) == (pytest.approx(13), (17, 0))


async def test_a_transfer_the_savings_list_first_is_not_taken_from_a_purchase(
    hass: HomeAssistant, purse: Purse, freezer: FrozenDateTimeFactory
) -> None:
    purse.pay(17)
    await read(hass, freezer, "2031-03-06T09:30")
    purse.pay(-50, "savings")
    side = raw(50, "2031-03-06", "From joint", iban=sample.IBANS["joint"], ref="early")
    purse.book(side, account="savings")
    await read(hass, freezer, "2031-03-07T09:30")
    assert open_(hass) == (17, 0)
    purse.pay(50)
    await read(hass, freezer, "2031-03-07T13:30")
    assert open_(hass) == (17, 0)


@pytest.mark.parametrize(("in_it", "stays"), [(845, 0), (945, 100)])
async def test_the_rent_comes_back_and_only_buffer_lists_it(
    hass: HomeAssistant, pem: str, fake_client, freezer, monkeypatch, in_it: int, stays: int
) -> None:
    home = await make(hass, pem, fake_client, freezer, monkeypatch, True, in_it)
    assert (home.free, home.covered) == (875.3 - stays, 845)
    home.off(845, "buffer")
    home.book(-845, "back", ("buffer",))
    await home.read("06T13:30")
    # What stays is for the rent now, so it's free on the joint account.
    assert (home.free, home.covered, home.adds_up) == (875.3, stays, True)
    home.off(-845, "joint")
    await home.read("06T16:30")
    assert (home.free, home.covered, home.adds_up) == (875.3, stays, True)


def test_the_settings_of_the_household(hass: HomeAssistant) -> None:
    lists = [
        sub("store", "Fresh Corner", needles=["fresh corner", "corner fresh"]),
        sub("own_account", "Trip pot", match=["NL00 TEST 0000 0009 01", "Trip pot"]),
        sub("own_account", "Sam", match=["S Sample"], whole_name=True),
        sub("savings_account", "Trip pot", account="hash-savings"),
        sub("savings_account", "No name", account="hash-other", unnamed=True),
        sub("savings_account", "Buffer", account="hash-buffer", **{"for": "rent"}),
    ]
    options: dict[str, Any] = {
        "savings_account": "hash-savings",
        "savings_anchor_date": "2031-01-01",
        "savings_anchor_amount": 300,
    }
    found = config.from_entry(household_mock(hass, options, lists), "NL")
    assert (found.own_ibans, found.own_names) == ("NL00TEST0000000901", ("trip pot",))
    assert found.own_people == {person_key("S Sample")}
    assert found.savings_names == {"hash-savings": "Trip pot", "hash-buffer": "Buffer"}
    assert found.set_aside and (found.set_aside.account, found.set_aside.purpose) == (
        "hash-buffer",
        "rent",
    )
    assert found.anchor and (found.anchor.amount, found.anchor.day) == (300, date(2031, 1, 1))
