"""Paid and not booked yet, on the household of `sample_household`: read from Sunday 2 to
Wednesday 5 March 2031 without anything open, so from Thursday the bridge knows."""

from __future__ import annotations

from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.bank.api import EnableBankingError
from homeassistant.core import HomeAssistant

from . import sample_household as sample
from .conftest import setup
from .household_data import raw
from .test_booked_later import card
from .test_day_complete import budget, read


class Purse:
    """Pay from an account: off the balance now, listed when it's booked."""

    def __init__(self, client: Any) -> None:
        self.client = client
        self.change: dict[str, float] = {}

    def pay(self, amount: float, account: str = "joint") -> None:
        uid = f"uid-{account}"
        self.change[uid] = round(self.change.get(uid, 0) - amount, 2)
        self.client.balances = sample.balances(self.change)

    def book(self, *payments: dict[str, Any], account: str = "joint") -> None:
        self.client.transactions[f"uid-{account}"] += payments


@pytest.fixture(name="purse")
async def purse_fixture(
    hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory
) -> Purse:
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to("2031-03-02T21:00:00+01:00")
    fake_client.transactions = sample.payments()
    fake_client.balances = sample.balances()
    # The insurance of the 5th is paid, or it's late and in the way.
    fake_client.transactions["uid-joint"].append(
        raw(-118.4, "2031-03-02", "Haven Insurance", ref="insured")
    )
    await setup(hass, sample.add_entries(hass, pem))
    assert budget(hass)["unbooked"] is None
    for moment in ("03T09:30", "03T13:30", "04T09:30", "04T13:30", "05T09:30", "05T13:30"):
        await read(hass, freezer, f"2031-03-{moment}")
    assert budget(hass)["unbooked"] == {"total": 0, "today": 0, "accounts": []}
    return Purse(fake_client)


def free(hass: HomeAssistant) -> float:
    return budget(hass)["period_flow"]["free"]


def line(hass: HomeAssistant, key: str) -> float:
    return next(
        (one["done"] for one in budget(hass)["calculation"]["lines"] if one["key"] == key), 0
    )


def per_day(hass: HomeAssistant) -> dict[str, float | None]:
    """What each day of this week spent, by the last two digits of its date."""
    return {day["date"][-2:]: day["spent"] for day in budget(hass)["this_week"]["days"]}


def open_(hass: HomeAssistant) -> tuple[float, float]:
    found = budget(hass)["unbooked"]
    return found["total"], found["today"]


@pytest.mark.parametrize(
    "made", ["2031-03-05 21:00", "2031-03-06 08:00"], ids=["at 21:00", "at 08:00"]
)
async def test_what_the_first_read_finds_was_spent_yesterday(
    hass: HomeAssistant, purse: Purse, freezer: FrozenDateTimeFactory, made: str
) -> None:
    was, opening = free(hass), line(hass, "opening")
    full = budget(hass)["today"]["budget"]
    purse.pay(37)
    # Something else is booked already, which alone would make yesterday complete.
    for account in ("joint", "robin"):
        purse.pay(1, account)
        purse.book(card(1, "2031-03-05", "2031-03-06", time="13:00"), account=account)
    await read(hass, freezer, "2031-03-06T09:30")
    assert open_(hass) == (37, 0)
    now = budget(hass)
    # Not from what is left today: every day gives a little.
    assert now["today"]["spent"] == 0 and now["today"]["left"] == now["today"]["budget"]
    assert full - 6 < now["today"]["budget"] < full + 6
    assert free(hass) == pytest.approx(was - 39)
    assert (line(hass, "unbooked"), line(hass, "opening")) == (-37, opening)
    # No green check while it's open, until a read at 12:00 or later.
    assert (now["reported_until"], now["yesterday"]) == ("2031-03-04", None)
    await read(hass, freezer, "2031-03-06T13:30")
    now = budget(hass)
    assert (now["reported_until"], now["yesterday"]["spent"]) == ("2031-03-05", 39)
    # Booked, on the day it was made.
    day, time = made.split()
    purse.book(card(37, day, "2031-03-07", time=time))
    await read(hass, freezer, "2031-03-07T09:30")
    assert open_(hass) == (0, 0)
    spent = per_day(hass)
    assert (spent["05"], spent["06"]) == ((39, 0) if time == "21:00" else (2, 37))
    assert free(hass) == pytest.approx(was - 39)
    assert (line(hass, "unbooked"), line(hass, "opening")) == (0, opening)


async def test_what_a_later_read_finds_is_spent_today(
    hass: HomeAssistant, purse: Purse, freezer: FrozenDateTimeFactory
) -> None:
    await read(hass, freezer, "2031-03-06T09:30")
    was, opening, full = free(hass), line(hass, "opening"), budget(hass)["today"]["budget"]
    purse.pay(37)
    await read(hass, freezer, "2031-03-06T13:00")
    now = budget(hass)
    assert open_(hass) == (37, 37)
    assert (now["today"]["spent"], now["today"]["left"]) == (37, pytest.approx(full - 37))
    assert now["today"]["budget"] == full
    # The sum stops at the start of the day: today's isn't in it.
    assert (line(hass, "unbooked"), line(hass, "opening")) == (0, opening)
    assert free(hass) == pytest.approx(was - 37)
    assert now["reported_until"] == "2031-03-05"
    purse.book(card(37, "2031-03-06", "2031-03-07", time="12:30"))
    await read(hass, freezer, "2031-03-07T09:30")
    assert (open_(hass), per_day(hass)["06"]) == ((0, 0), 37)
    assert free(hass) == pytest.approx(was - 37)
    assert line(hass, "opening") == opening


async def test_a_first_read_after_noon_gives_it_no_day(
    hass: HomeAssistant, purse: Purse, freezer: FrozenDateTimeFactory
) -> None:
    was, opening = free(hass), line(hass, "opening")
    purse.client.fail = EnableBankingError("down")  # the planned read of 09:00
    freezer.move_to("2031-03-06T09:30:00+01:00")
    purse.pay(37)
    await read(hass, freezer, "2031-03-06T10:00")
    purse.client.fail = None
    await read(hass, freezer, "2031-03-06T14:00")
    now = budget(hass)
    assert open_(hass) == (37, 0)
    assert (now["today"]["spent"], now["yesterday"]["spent"], now["reported_until"]) == (
        0,
        0,
        "2031-03-05",
    )
    assert free(hass) == pytest.approx(was - 37)
    assert (line(hass, "unbooked"), line(hass, "opening")) == (-37, opening)
    purse.book(card(37, "2031-03-06", "2031-03-07", time="10:00"))
    await read(hass, freezer, "2031-03-07T09:30")
    assert (open_(hass), per_day(hass)["06"]) == ((0, 0), 37)
    assert free(hass) == pytest.approx(was - 37)


async def test_two_accounts_each_with_their_own(
    hass: HomeAssistant, purse: Purse, freezer: FrozenDateTimeFactory
) -> None:
    await read(hass, freezer, "2031-03-06T09:30")
    was = free(hass)
    purse.pay(37)
    purse.pay(20, "robin")
    await read(hass, freezer, "2031-03-06T13:30")
    assert open_(hass) == (57, 57)
    assert sorted(budget(hass)["unbooked"]["accounts"], key=lambda one: one["account"]) == [
        {"account": "Joint", "amount": 37, "entity": "sensor.example_bank_sam_joint_0103_balance"},
        {
            "account": "Robin",
            "amount": 20,
            "entity": "sensor.example_bank_robin_robin_0102_balance",
        },
    ]
    # Booked in two parts, and Robin's never: back on the balance.
    purse.book(card(30, "2031-03-06", "2031-03-07", time="12:00"))
    await read(hass, freezer, "2031-03-07T09:30")
    assert open_(hass) == (27, 0) and free(hass) == pytest.approx(was - 57)
    purse.book(card(7, "2031-03-06", "2031-03-07", time="12:00", name="Daily Basket 2"))
    purse.pay(-20, "robin")
    await read(hass, freezer, "2031-03-07T13:30")
    assert open_(hass) == (0, 0) and free(hass) == pytest.approx(was - 37)


async def test_an_own_transfer_halfway_is_no_spending(
    hass: HomeAssistant, purse: Purse, freezer: FrozenDateTimeFactory
) -> None:
    await read(hass, freezer, "2031-03-06T09:30")
    was = free(hass)
    purse.pay(200)
    purse.pay(-200, "robin")
    purse.book(raw(200, "2031-03-06", "From joint", iban=sample.IBANS["joint"]), account="robin")
    await read(hass, freezer, "2031-03-06T13:30")
    assert open_(hass) == (0, 0)
    assert free(hass) == pytest.approx(was)
    purse.book(raw(-200, "2031-03-07", "To Robin", iban=sample.IBANS["robin"]))
    await read(hass, freezer, "2031-03-07T09:30")
    assert open_(hass) == (0, 0)
    assert free(hass) == pytest.approx(was)


async def test_a_bill_that_is_taken_early_stays_a_bill(
    hass: HomeAssistant, purse: Purse, freezer: FrozenDateTimeFactory
) -> None:
    """Half the rent, due on the 7th, leaves the balance the evening before."""
    was, opening = free(hass), line(hass, "opening")
    purse.pay(422.5)
    await read(hass, freezer, "2031-03-06T09:30")
    assert open_(hass) == (0, 0)
    assert (free(hass), line(hass, "opening")) == (pytest.approx(was), opening)
    purse.book(raw(-422.5, "2031-03-06", "Landlord Co", text="Huur", ref="rent-1"))
    await read(hass, freezer, "2031-03-06T13:30")
    assert (free(hass), line(hass, "opening")) == (pytest.approx(was), opening)


async def test_a_balance_of_zero_for_one_read_changes_nothing(
    hass: HomeAssistant, purse: Purse, freezer: FrozenDateTimeFactory
) -> None:
    """Something is spent today, booked and not: a budget made of 0 would be far over."""
    await read(hass, freezer, "2031-03-06T09:30")
    purse.pay(50)
    purse.book(raw(-13, "2031-03-06", "Daily Basket", text="06-03-2031 11:00"))
    await read(hass, freezer, "2031-03-06T11:00")
    before = dict(budget(hass))
    assert open_(hass) == (37, 37) and before["today"]["spent"] == 50
    good = purse.client.balances
    purse.client.balances = {
        uid: [{"balance_type": "CLBD", "balance_amount": {"amount": "0.00"}}] for uid in good
    }
    await read(hass, freezer, "2031-03-06T13:30")
    now = budget(hass)
    assert now["unbooked"] is None
    assert now["today"]["left"] > 0 and now["today"]["budget"] > 40
    assert free(hass) == before["period_flow"]["free"]
    assert hass.states.get("sensor.example_bank_sam_joint_0103_balance").state == str(1412.3 - 50)
    purse.client.balances = good
    await read(hass, freezer, "2031-03-06T15:00")
    now = budget(hass)
    for key in ("unbooked", "today", "period_flow", "calculation"):
        assert now[key] == before[key], key


async def test_an_account_that_is_really_empty_is_believed_the_second_time(
    hass: HomeAssistant, purse: Purse, freezer: FrozenDateTimeFactory
) -> None:
    purse.pay(470.44, "robin")
    balance = "sensor.example_bank_robin_robin_0102_balance"
    await read(hass, freezer, "2031-03-06T09:30")
    assert hass.states.get(balance).state == "470.44"
    await read(hass, freezer, "2031-03-06T11:00")
    assert float(hass.states.get(balance).state) == 0


def fails(monkeypatch, client: Any, *uids: str) -> None:
    """These accounts can't be read."""
    ask = client.get_balances

    async def some_fail(self, uid: str):
        if uid in uids:
            raise EnableBankingError("down")
        return await ask(self, uid)

    monkeypatch.setattr(client, "get_balances", some_fail)


async def test_a_bank_that_fails_keeps_its_own_amount(
    hass: HomeAssistant, purse: Purse, freezer: FrozenDateTimeFactory, monkeypatch
) -> None:
    """Robin's bank is down for a day; the joint account's payment is booked meanwhile."""
    await read(hass, freezer, "2031-03-06T09:30")
    was = free(hass)
    purse.pay(37)
    purse.pay(20, "robin")
    await read(hass, freezer, "2031-03-06T13:30")

    def amounts() -> dict[str, float]:
        return {one["account"]: one["amount"] for one in budget(hass)["unbooked"]["accounts"]}

    assert amounts() == {"Joint": 37, "Robin": 20}
    fails(monkeypatch, purse.client, "uid-robin")
    await read(hass, freezer, "2031-03-06T20:30")
    assert amounts() == {"Joint": 37, "Robin": 20}
    assert (open_(hass), free(hass)) == ((57, 57), pytest.approx(was - 57))
    purse.book(card(37, "2031-03-06", "2031-03-07", time="12:30"))
    await read(hass, freezer, "2031-03-07T09:30")
    assert amounts() == {"Robin": 20}
    assert (per_day(hass)["06"], free(hass)) == (57, pytest.approx(was - 57))


@pytest.mark.parametrize(
    "down",
    [("uid-joint", "uid-sam", "uid-savings"), ("uid-joint-robin", "uid-robin")],
    ids=["Sam's", "Robin's"],
)
async def test_a_joint_account_at_two_banks_counts_once_when_one_fails(
    hass: HomeAssistant,
    purse: Purse,
    fake_client,
    freezer: FrozenDateTimeFactory,
    monkeypatch,
    down: tuple[str, ...],
) -> None:
    """Both link the joint account. One bank fails after it saw the payment go; the other then
    has it booked, so what the failing one last said is old."""
    robin = hass.config_entries.async_get_entry("entry-robin")
    accounts = [*robin.data["accounts"], {**sample.account("joint"), "uid": "uid-joint-robin"}]
    hass.config_entries.async_update_entry(
        robin,
        data={**robin.data, "accounts": accounts},
        options={**robin.options, "account_roles": {"hash-joint": "joint"}},
    )
    fake_client.transactions["uid-joint-robin"] = fake_client.transactions["uid-joint"]

    def mirror() -> None:
        fake_client.balances["uid-joint-robin"] = fake_client.balances["uid-joint"]

    mirror()
    await hass.config_entries.async_reload("entry-robin")
    await hass.async_block_till_done(wait_background_tasks=True)
    for day in ("06", "07", "08", "09"):
        await read(hass, freezer, f"2031-03-{day}T09:30")
    was = free(hass)
    purse.pay(37)
    mirror()
    await read(hass, freezer, "2031-03-09T13:30")
    assert open_(hass) == (37, 37) and budget(hass)["today"]["spent"] == 37
    fails(monkeypatch, fake_client, *down)
    purse.book(card(37, "2031-03-09", "2031-03-10", time="12:30"))
    await read(hass, freezer, "2031-03-10T09:30")
    spent = {day["date"][-2:]: day["spent"] for day in budget(hass)["last_week"]["days"]}
    assert (open_(hass), spent["09"], free(hass)) == ((0, 0), 37, pytest.approx(was - 37))


async def test_the_first_three_days_say_nothing(
    hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    """Null, not 0, also with something bought: the cards then leave the line out."""
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to("2031-03-03T09:30:00+01:00")
    fake_client.transactions = sample.payments()
    fake_client.balances = sample.balances()
    await setup(hass, sample.add_entries(hass, pem))
    purse = Purse(fake_client)
    for moment in ("03T13:30", "04T09:30", "04T13:30", "05T09:30", "05T13:30", "05T20:30"):
        if moment == "05T13:30":
            purse.pay(37)
        await read(hass, freezer, f"2031-03-{moment}")
        now = budget(hass)
        assert now["unbooked"] is None, moment
        assert "unbooked" not in [one["key"] for one in now["calculation"]["lines"]]
    await read(hass, freezer, "2031-03-06T09:30")
    assert open_(hass) == (37, 0)


async def test_a_balance_of_zero_says_nothing(
    hass: HomeAssistant, purse: Purse, freezer: FrozenDateTimeFactory
) -> None:
    await read(hass, freezer, "2031-03-06T09:30")
    good = purse.client.balances
    purse.client.balances = {
        uid: [{"balance_type": "CLBD", "balance_amount": {"amount": "0.00"}}] for uid in good
    }
    await read(hass, freezer, "2031-03-06T11:00")
    assert budget(hass)["unbooked"] is None
    assert budget(hass)["today"]["spent"] == 0
    purse.client.balances = good
    await read(hass, freezer, "2031-03-06T13:30")
    assert open_(hass) == (0, 0)


async def test_it_is_in_no_category(
    hass: HomeAssistant, purse: Purse, freezer: FrozenDateTimeFactory
) -> None:
    before = hass.states.get("sensor.bank_overig_periode").state
    await read(hass, freezer, "2031-03-06T09:30")
    purse.pay(37)
    await read(hass, freezer, "2031-03-06T13:30")
    assert hass.states.get("sensor.bank_overig_periode").state == before
    assert budget(hass)["usual_per_day"] == 90


async def test_a_restart_keeps_what_is_known(
    hass: HomeAssistant, purse: Purse, freezer: FrozenDateTimeFactory
) -> None:
    await read(hass, freezer, "2031-03-06T09:30")
    purse.pay(37)
    await read(hass, freezer, "2031-03-06T13:30")
    before = dict(budget(hass))
    for entry_id in ("entry-sam", "entry-robin"):
        await hass.config_entries.async_reload(entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert budget(hass)["unbooked"] == before["unbooked"]
    assert budget(hass)["today"] == before["today"]
