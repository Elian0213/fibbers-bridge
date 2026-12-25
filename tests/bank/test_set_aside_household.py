"""An account set aside, on the household of `sample_household`: every moment of a transfer in
both directions, the setting itself, and what stays the same without it."""

from __future__ import annotations

from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.setup import async_setup_component

from . import sample_household as sample
from .conftest import (
    add_subentry,
    household,
    household_form,
    later,
    set_household,
    setup,
    subentries,
    ws_call,
)
from .household_data import raw
from .test_day_complete import read
from .test_not_booked_yet import Purse
from .test_set_aside_examples import (
    BUFFER,
    NOTHING_THEN,
    NUMBER,
    attributes,
    lines,
    moved,
    moves,
    set_aside,
    start,
)

IBAN = "NL00TEST0000000105"
LINKED = "hash-buffer"
BEFORE = "2031-02-27"


class Home:
    """The household with Buffer, `linked` or only known from transfers. It's read from Sunday 2 to
    Wednesday 5 March 2031 with nothing open, so from Thursday the bridge sees unlisted money."""

    def __init__(
        self, hass: HomeAssistant, purse: Purse, freezer: FrozenDateTimeFactory, linked: bool
    ) -> None:
        self.hass, self.purse, self.freezer, self.linked = hass, purse, freezer, linked

    def off(self, amount: float, account: str) -> None:
        """Off a balance and not listed; a negative amount is on it."""
        if account == "joint" or self.linked:
            self.purse.pay(amount, account)

    def book(self, amount: float, ref: str, sides: tuple[str, ...] = ("joint", "buffer")) -> None:
        """Listed; a positive amount went to Buffer."""
        if not self.linked:
            if "joint" in sides:
                self.purse.book(moved(amount, "2031-03-06", ref))
            return
        if "joint" in sides:
            self.purse.book(raw(-amount, "2031-03-06", "Buffer", iban=IBAN, ref=f"{ref}-joint"))
        if "buffer" in sides:
            self.purse.book(
                raw(amount, "2031-03-06", "Joint", iban=sample.IBANS["joint"], ref=f"{ref}-buffer"),
                account="buffer",
            )

    async def read(self, moment: str) -> None:
        await read(self.hass, self.freezer, f"2031-03-{moment}")

    @property
    def free(self) -> float:
        return attributes(self.hass)["period_flow"]["free"]

    @property
    def spent(self) -> float:
        return attributes(self.hass)["today"]["spent"]

    @property
    def ready(self) -> list[tuple[str, float]]:
        return [(one["date"], one["amount"]) for one in moves(self.hass) if one["from"]]

    @property
    def covered(self) -> float:
        return sum(
            (row["set_aside"] or {"amount": 0})["amount"]
            for row in attributes(self.hass)["fixed_costs_due"]
        )

    @property
    def adds_up(self) -> bool:
        found = attributes(self.hass)["calculation"]
        return round(sum(line["amount"] for line in found["lines"]), 2) == found["remaining"]


async def make(
    hass, pem, client, freezer, monkeypatch, linked: bool, in_it: float, purpose: str = "rent"
) -> Home:
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to("2031-03-02T21:00:00+01:00")
    monkeypatch.setitem(sample.IBANS, "buffer", IBAN)
    monkeypatch.setitem(sample.BALANCES, "uid-joint", 1412.3 - in_it)
    client.transactions = sample.payments()
    joint = client.transactions["uid-joint"]
    joint.append(raw(-118.4, "2031-03-02", "Haven Insurance", ref="insured"))
    if linked:
        monkeypatch.setitem(sample.BALANCES, "uid-buffer", in_it)
        client.transactions["uid-buffer"] = []
        if in_it:
            joint.append(raw(-in_it, BEFORE, "Buffer", iban=IBAN, ref="old-joint"))
            client.transactions["uid-buffer"].append(
                raw(in_it, BEFORE, "Joint", iban=sample.IBANS["joint"], ref="old-buffer")
            )
    elif in_it:
        joint.append(moved(in_it, BEFORE, "old"))
    client.balances = sample.balances()
    first = sample.add_entries(hass, pem)
    if linked:
        accounts = [*first.data["accounts"], sample.account("buffer", "SVGS")]
        hass.config_entries.async_update_entry(first, data={**first.data, "accounts": accounts})
    await setup(hass, first)
    if linked:
        await add_subentry(hass, "savings_account", "Buffer", account=LINKED, **{"for": purpose})
    else:
        await set_aside(hass, purpose)
    for moment in (
        "03T09:30",
        "03T13:30",
        "04T09:30",
        "04T13:30",
        "05T09:30",
        "05T13:30",
        "06T09:30",
    ):
        await read(hass, freezer, f"2031-03-{moment}")
    assert attributes(hass)["unbooked"] == {"total": 0, "today": 0, "accounts": []}
    return Home(hass, Purse(client), freezer, linked)


@pytest.fixture(params=[True, False], ids=["linked", "not linked"])
def linked(request: pytest.FixtureRequest) -> bool:
    return request.param


async def test_moving_all_of_it_there_never_changes_what_is_free(
    hass: HomeAssistant, pem: str, fake_client, freezer, monkeypatch, linked: bool
) -> None:
    home = await make(hass, pem, fake_client, freezer, monkeypatch, linked, 0)
    free = home.free
    assert (home.covered, home.ready) == (0, [])
    home.off(845, "joint")
    await home.read("06T13:30")
    # It can also be the rent itself that was paid: nothing to move back until it's booked.
    assert (home.free, home.spent, home.covered, home.ready, home.adds_up) == (
        free,
        0,
        845,
        [],
        True,
    )
    if linked:
        home.off(-845, "buffer")
        await home.read("06T16:30")
        assert (home.free, home.spent, home.covered, home.adds_up) == (free, 0, 845, True)
    home.book(845, "there")
    await home.read("06T20:30")
    assert (home.free, home.spent, home.covered, home.ready, home.adds_up) == (
        free,
        0,
        845,
        [("2031-03-06", 845)],
        True,
    )
    line = lines(hass)["set_aside"]
    assert (line["done"], line["expected"], line["amount"], line["for"]) == (-845, 845, 0, "rent")


async def test_moving_it_back_never_changes_what_is_free(
    hass: HomeAssistant, pem: str, fake_client, freezer, monkeypatch, linked: bool
) -> None:
    home = await make(hass, pem, fake_client, freezer, monkeypatch, linked, 845)
    free = home.free
    assert (home.covered, home.ready) == (845, [("2031-03-06", 845)])
    if linked:
        home.off(845, "buffer")
        await home.read("06T13:30")
        assert (home.free, home.spent, home.ready, home.adds_up) == (free, 0, [], True)
    home.off(-845, "joint")
    await home.read("06T16:30")
    assert (home.free, home.spent, home.covered, home.ready, home.adds_up) == (free, 0, 0, [], True)
    home.book(-845, "back")
    await home.read("06T20:30")
    assert (home.free, home.spent, home.covered, home.ready, home.adds_up) == (free, 0, 0, [], True)
    # Back where it was, and nothing is expected of it: only what moved in and out.
    assert "set_aside" not in lines(hass)


@pytest.mark.parametrize("amount", [845, 500], ids=["all", "a part"])
async def test_a_transfer_only_one_bank_lists(
    hass: HomeAssistant, pem: str, fake_client, freezer, monkeypatch, amount: float
) -> None:
    home = await make(hass, pem, fake_client, freezer, monkeypatch, True, 0)
    free = home.free
    home.off(amount, "joint")
    home.book(amount, "there", ("joint",))
    await home.read("06T13:30")
    assert (home.free, home.covered, home.ready, home.adds_up) == (free, amount, [], True)
    home.off(-amount, "buffer")
    home.book(amount, "there", ("buffer",))
    await home.read("06T16:30")
    assert (home.free, home.covered, home.ready) == (free, amount, [("2031-03-06", amount)])
    # And back: first only Buffer lists it, then the joint account too.
    home.off(amount, "buffer")
    home.book(-amount, "back", ("buffer",))
    await home.read("06T18:30")
    assert (home.free, home.covered, home.ready, home.adds_up) == (free, 0, [], True)
    home.off(-amount, "joint")
    home.book(-amount, "back", ("joint",))
    await home.read("06T20:30")
    assert (home.free, home.covered, home.ready) == (free, 0, [])


async def test_back_and_only_the_joint_account_lists_it(
    hass: HomeAssistant, pem: str, fake_client, freezer, monkeypatch
) -> None:
    home = await make(hass, pem, fake_client, freezer, monkeypatch, True, 845)
    free = home.free
    home.off(-845, "joint")
    home.book(-845, "back", ("joint",))
    await home.read("06T13:30")
    assert (home.free, home.covered, home.ready) == (free, 0, [])
    home.off(845, "buffer")
    await home.read("06T16:30")
    assert (home.free, home.covered, home.ready) == (free, 0, [])


async def test_an_amount_that_does_not_fit_is_spent_until_it_is_booked(
    hass: HomeAssistant, pem: str, fake_client, freezer, monkeypatch
) -> None:
    home = await make(hass, pem, fake_client, freezer, monkeypatch, False, 0)
    free = home.free
    home.off(500, "joint")
    await home.read("06T13:30")
    assert (home.free, home.spent) == (pytest.approx(free - 500), 500)
    home.book(500, "there")
    await home.read("06T20:30")
    assert (home.free, home.spent, home.covered) == (free, 0, 500)


async def test_the_rent_leaves_the_joint_account_and_is_not_booked(
    hass: HomeAssistant, pem: str, fake_client, freezer, monkeypatch, linked: bool
) -> None:
    """The money is still in Buffer, and doesn't pay a rent that is paid."""
    home = await make(hass, pem, fake_client, freezer, monkeypatch, linked, 845)
    free = home.free
    home.off(422.5, "joint")
    await home.read("06T13:30")
    assert (home.covered, home.free) == (422.5, pytest.approx(free - 422.5))
    home.purse.book(raw(-422.5, "2031-03-06", "Landlord Co", text="Huur", ref="rent-1"))
    await home.read("06T20:30")
    # One part paid: Buffer has the other, and what is over isn't free.
    assert (home.covered, home.free, home.ready) == (
        422.5,
        pytest.approx(free - 422.5),
        [("2031-03-06", 422.5)],
    )


async def test_the_first_and_the_last_day_and_a_late_rent(
    hass: HomeAssistant, pem: str, fake_client, freezer, monkeypatch
) -> None:
    home = await make(hass, pem, fake_client, freezer, monkeypatch, False, 845)
    await home.read("12T13:30")
    row = next(row for row in attributes(hass)["fixed_costs_due"] if row["group"] == "rent")
    assert (row["status"], row["set_aside"]["group_amount"], row["set_aside"]["group_all"]) == (
        "late",
        845,
        True,
    )
    assert home.ready == [("2031-03-12", 845)]
    await home.read("20T13:30")  # the last day of the period
    assert (home.covered, home.ready) == (845, [("2031-03-20", 845)])


async def test_all_fixed_costs(hass: HomeAssistant, pem: str, fake_client, freezer) -> None:
    await start(hass, pem, fake_client, freezer, 1000)
    before = attributes(hass)["fixed_costs_summary"]
    await set_aside(hass, "fixed_costs")
    now = attributes(hass)
    # 24 is late, then 118.40 and 845, of which 12.60 isn't there.
    parts = [
        (row["name"], row["set_aside"]["amount"], row["set_aside"]["all"])
        for row in now["fixed_costs_due"]
        if row["set_aside"]
    ]
    assert parts == [
        ("Blinkfone", 24, True),
        ("Haven Insurance", 118.4, True),
        ("Landlord Co", 422.5, True),
        ("Landlord Co", 422.5, True),
        ("Gridline Energy", 12.6, False),
    ]
    assert now["fixed_costs_summary"] == before
    assert lines(hass)["set_aside"]["for"] == "fixed_costs"
    ready = [(one["date"], one["account"], one["amount"]) for one in moves(hass) if one["from"]]
    assert ready == [
        ("2031-03-03", "Robin", 24),
        ("2031-03-04", "Joint", 118.4),
        ("2031-03-06", "Joint", 845),
        ("2031-03-11", "Joint", 12.6),
    ]
    assert now["today"]["budget"] == 42.05


PAST = [
    47.96,
    46.15,
    43.67,
    44.35,
    44.63,
    44.56,
    44.22,
]  # 24 February to 2 March, with nothing moved


@pytest.mark.parametrize(
    "data", [NOTHING_THEN, {"balance": 845, "date": "2031-03-03"}], ids=["before", "today"]
)
@pytest.mark.parametrize("amount", [0, 845])
async def test_a_past_day_uses_the_balance_of_that_day(
    hass: HomeAssistant, pem: str, fake_client, freezer, amount: float, data: dict[str, Any]
) -> None:
    """Also when the balance was filled in for a later day."""
    await start(hass, pem, fake_client, freezer, amount)
    if amount:
        await set_aside(hass, **data)
    budgets = [day["budget"] for day in attributes(hass)["last_week"]["days"]]
    # The day it moved is the last one before an income: what is on the accounts has to last until
    # then, and the 845 isn't on them.
    assert budgets == ([*PAST[:3], 0, *PAST[4:]] if amount else PAST)


async def test_the_day_before_a_salary_is_lower_and_the_days_after_it_are_not(
    hass: HomeAssistant, pem: str, fake_client, freezer
) -> None:
    """It moved on the 27th, and Robin's salary came on the 28th."""
    await start(hass, pem, fake_client, freezer, 845)
    await set_aside(hass)
    budgets = {day["date"]: day["budget"] for day in attributes(hass)["last_week"]["days"]}
    assert budgets["2031-02-27"] == 0 < PAST[3]
    assert [budgets[day] for day in ("2031-02-28", "2031-03-01", "2031-03-02")] == PAST[4:]
    assert attributes(hass)["today"]["budget"] == 42.05


async def test_without_the_setting_the_kept_budgets_stay(
    hass: HomeAssistant, pem: str, fake_client, freezer
) -> None:
    await start(hass, pem, fake_client, freezer, 845)
    coordinator = household(hass).runtime_data
    basis = coordinator._budget_basis(coordinator.data)
    # A name alone is not a setting.
    await add_subentry(hass, "savings_account", "Buffer", account=BUFFER)
    assert coordinator._budget_basis(coordinator.data) == basis
    assert all(row["set_aside"] is None for row in attributes(hass)["fixed_costs_due"])
    kept = await coordinator._finance.db.async_budgets()
    assert kept
    await hass.config_entries.async_reload(household(hass).entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert await household(hass).runtime_data._finance.db.async_budgets() == kept


async def test_a_linked_account_leaves_the_goal(
    hass: HomeAssistant, pem: str, fake_client, freezer, monkeypatch
) -> None:
    await make(hass, pem, fake_client, freezer, monkeypatch, True, 845)
    now = attributes(hass, "savings")
    assert float(hass.states.get("sensor.household_savings").state) == 7450
    assert now["months"][-2]["in"] == 1000  # nothing of the 845
    (pot,) = [s for s in subentries(hass, "savings_account")]
    hass.config_entries.async_remove_subentry(household(hass), pot.subentry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert float(hass.states.get("sensor.household_savings").state) == 8295


async def test_an_account_two_banks_link(
    hass: HomeAssistant, pem: str, fake_client, freezer, monkeypatch
) -> None:
    home = await make(hass, pem, fake_client, freezer, monkeypatch, True, 845)
    free = home.free
    second = hass.config_entries.async_get_entry("entry-robin")
    accounts = [*second.data["accounts"], sample.account("buffer", "SVGS"), sample.account("joint")]
    hass.config_entries.async_update_entry(
        second,
        data={**second.data, "accounts": accounts},
        options={**second.options, "account_roles": {"hash-joint": "joint"}},
    )
    await hass.config_entries.async_reload(second.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await home.read("06T13:30")
    assert (home.free, home.covered, home.ready, home.adds_up) == (
        free,
        845,
        [("2031-03-06", 845)],
        True,
    )


async def test_everything_that_uses_the_sum_agrees(
    hass: HomeAssistant, pem: str, fake_client, freezer
) -> None:
    """Moving the rent there leaves every one of these as `test_sample_household` has them."""
    await start(hass, pem, fake_client, freezer, 845)
    await set_aside(hass)
    tried = await hass.services.async_call(
        DOMAIN, "bank_preview", {"save": 500}, blocking=True, return_response=True
    )
    assert (tried["most"], tried["before"]["left_to_spend"], tried["after"]["left_to_spend"]) == (
        1106.9,
        756.9,
        606.9,
    )
    now, saved = attributes(hass), attributes(hass, "savings")
    assert (now["period_flow"]["bills"], now["period_flow"]["free"]) == (1098.99, 756.9)
    assert (now["saving"]["most"], now["saving"]["shortfall"]) == (1106.9, 0)
    assert saved["outlook"]["max_per_day"] == 67
    assert saved["outlook"]["keep_to"]["per_day"] == 42.05
    signals = {one["key"]: one["level"] for one in attributes(hass, "money_health")["signals"]}
    assert signals["fixed_costs_covered"] == "ok"
    behind = await hass.services.async_call(
        DOMAIN,
        "bank_transactions",
        {"line": "set_aside", "name": "Buffer"},
        blocking=True,
        return_response=True,
    )
    assert [
        (row["amount"], row["kind"], row["transfer_account"]) for row in behind["transactions"]
    ] == [(-845, "transfer", "Buffer")]


@pytest.mark.parametrize(
    ("day", "done"),
    [("2031-02-20", 0), ("2031-02-21", -845)],
    ids=["the day before", "the first day"],
)
async def test_the_first_day_of_the_period(
    hass: HomeAssistant, pem: str, fake_client, freezer, day: str, done: float
) -> None:
    await start(hass, pem, fake_client, freezer, 0)
    fake_client.transactions["uid-joint"].append(moved(845, day))
    fake_client.balances = sample.balances({"uid-joint": -845})
    await later(hass, freezer, 9)
    await set_aside(hass, date="2031-02-19")
    line = lines(hass)["set_aside"]
    assert (line["done"], line["expected"]) == (done, 845)
    assert attributes(hass)["today"]["budget"] == 42.05


# --- the setting ----------------------------------------------------------------------


@pytest.fixture
async def sample_home(hass: HomeAssistant, pem: str, fake_client, freezer) -> None:
    """Set up before the websocket client logs in: its token is of that day."""
    await start(hass, pem, fake_client, freezer, 0)


async def ask(hass: HomeAssistant, **data: Any) -> Any:
    found = await hass.services.async_call(
        DOMAIN, "bank_set_aside", data, blocking=True, return_response=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    return found


async def refused(
    hass: HomeAssistant, key: str, service: str = "bank_set_aside", **data: Any
) -> None:
    with pytest.raises(ServiceValidationError) as error:
        await hass.services.async_call(DOMAIN, service, data, blocking=True)
    assert error.value.translation_key == key


async def listed(hass: HomeAssistant, client: Any) -> dict[str, Any]:
    found = (await ws_call(client, {"type": "fibbers_bridge/savings_accounts"}))["result"][
        "accounts"
    ]
    return next(one for one in found if one["id"] == BUFFER)


async def test_the_action_and_its_twin(
    hass: HomeAssistant, sample_home, fake_client, freezer, hass_ws_client
) -> None:
    client = await hass_ws_client(hass)
    fake_client.transactions["uid-joint"].append(moved(845))
    fake_client.balances = sample.balances({"uid-joint": -845})
    await later(hass, freezer, 9)
    assert attributes(hass)["today"]["budget"] == 0
    given = {"account": BUFFER, "for": "rent", **NOTHING_THEN}
    assert await ask(hass, **given) == given
    assert attributes(hass)["today"]["budget"] == 42.05
    # Without a name of its own it has the one it had.
    one = await listed(hass, client)
    assert (one["name"], one["renamed"], one["set_aside_for"]) == ("Savings B", False, "rent")
    assert lines(hass)["set_aside"]["name"] == "Savings B"
    # A name leaves the purpose, taking the name away too, and the other way round.
    rename = {"type": "fibbers_bridge/rename_savings_account", "account": BUFFER}
    assert (await ws_call(client, {**rename, "name": "Buffer"}))["success"]
    await hass.async_block_till_done(wait_background_tasks=True)
    one = await listed(hass, client)
    assert (one["name"], one["renamed"], one["set_aside_for"]) == ("Buffer", True, "rent")
    assert (await ws_call(client, {"type": "fibbers_bridge/set_aside", "account": BUFFER}))[
        "result"
    ]["for"] is None
    await hass.async_block_till_done(wait_background_tasks=True)
    one = await listed(hass, client)
    assert (one["name"], one["set_aside_for"]) == ("Buffer", None)
    assert attributes(hass)["today"]["budget"] == 0
    await ask(hass, **given)
    assert (await ws_call(client, rename))["success"]
    await hass.async_block_till_done(wait_background_tasks=True)
    one = await listed(hass, client)
    assert (one["name"], one["renamed"], one["set_aside_for"]) == ("Savings B", False, "rent")
    # Neither: nothing is kept.
    await ask(hass, account=BUFFER)
    assert subentries(hass, "savings_account") == []


async def test_what_is_refused(hass: HomeAssistant, pem: str, fake_client, freezer) -> None:
    await start(hass, pem, fake_client, freezer, 845)
    fake_client.transactions["uid-joint"].append(
        raw(-1, "2031-02-27", "Sam", text="To savings account C22223333", ref="c")
    )
    await later(hass, freezer, 9)
    from custom_components.fibbers_bridge.finance.merchants import savings_key  # noqa: PLC0415

    other = savings_key("C22223333")
    await refused(hass, "no_account", account="nope")
    await refused(hass, "set_aside_goal", account="hash-savings", **{"for": "rent"})
    await refused(hass, "set_aside_balance", account=BUFFER, **{"for": "rent"})
    await refused(hass, "set_aside_balance", account=BUFFER, balance=5, **{"for": "rent"})
    await ask(hass, account=BUFFER, **{"for": "rent", **NOTHING_THEN})
    for purpose in ("rent", "fixed_costs"):
        await refused(hass, "set_aside_taken", account=other, **{"for": purpose, **NOTHING_THEN})
    # The same account can change its purpose, and can't become the goal's.
    assert (await ask(hass, account=BUFFER, **{"for": "fixed_costs", **NOTHING_THEN}))[
        "for"
    ] == "fixed_costs"
    await refused(hass, "goal_set_aside", "bank_set_savings_account", account=BUFFER)
    result = await household_form(hass, savings_account=BUFFER)
    assert result["errors"] == {"savings_account": "goal_set_aside"}
    # Whatever is stored, the goal's account is never set aside.
    await set_household(hass, savings_account=BUFFER)
    assert "set_aside" not in lines(hass)


async def test_the_form(hass: HomeAssistant, pem: str, fake_client, freezer) -> None:
    await start(hass, pem, fake_client, freezer, 845)
    assert await async_setup_component(hass, "config", {})
    key = (household(hass).entry_id, "savings_account")

    async def submit(**values: Any) -> dict[str, Any]:
        form = await hass.config_entries.subentries.async_init(key, context={"source": "user"})
        done = await hass.config_entries.subentries.async_configure(
            form["flow_id"], {"name": "Buffer", **values}
        )
        await hass.async_block_till_done(wait_background_tasks=True)
        return done

    assert (await submit(account="hash-savings", **{"for": "rent"}))["errors"] == {
        "base": "set_aside_goal"
    }
    assert (await submit(account=BUFFER, **{"for": "rent"}))["errors"] == {
        "base": "set_aside_balance"
    }
    assert (await submit(account=BUFFER, **{"for": "rent", **NOTHING_THEN}))[
        "type"
    ] == "create_entry"
    assert attributes(hass)["today"]["budget"] == 42.05
    (pot,) = subentries(hass, "savings_account")
    form = await household(hass).start_subentry_reconfigure_flow(hass, pot.subentry_id)
    await hass.config_entries.subentries.async_configure(
        form["flow_id"], {"account": BUFFER, "name": "Pot", "for": "nothing"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert dict(subentries(hass, "savings_account")[0].data) == {"account": BUFFER}
    assert NUMBER not in str(attributes(hass))
