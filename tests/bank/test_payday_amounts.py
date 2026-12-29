"""An amount for each payday: what the others add, where the plan ends, and what is kept."""

from __future__ import annotations

from datetime import date, timedelta
import random
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.finance import income, savings as sv
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError, Unauthorized

from .conftest import household as household_entry, later, set_household, ws_call
from .household_data import raw
from .test_sample_household import (
    NUMBER,
    RESET,
    budget,
    choose,
    household as household,
    preview,
    savings,
)

PAYDAYS = ["2031-03-21", "2031-04-21", "2031-05-21", "2031-06-20", "2031-07-21", "2031-08-21"]
LAST = "2031-09-19"


async def put(hass: HomeAssistant, day: str, amount: float | None, **more: Any) -> dict[str, Any]:
    fields = {"date": day} | ({} if amount is None else {"amount": amount})
    found = await hass.services.async_call(
        DOMAIN, "bank_set_payday_amount", fields, blocking=True, return_response=True, **more
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    return found


async def restart(hass: HomeAssistant) -> None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        await hass.config_entries.async_unload(entry.entry_id)
    for entry in hass.config_entries.async_entries(DOMAIN):
        await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


def ahead(hass: HomeAssistant) -> list[tuple[str, float, bool]]:
    """(day, amount, chosen) of each payday after this period."""
    return [
        (row["date"], row["amount"], row["chosen"])
        for row in savings(hass)["plan"]
        if "chosen" in row
    ]


# --- the sums --------------------------------------------------------------------------


def standing(*chosen: float | None, goal: float = 12_000) -> sv.Standing:
    return sv.Standing(sv.Goal(goal, date(2031, 9, 30)), 7450, 0, len(chosen), chosen)


@pytest.mark.parametrize(
    ("chosen", "amounts", "share", "end", "short"),
    [
        ((None,) * 7, [600] * 7, 600, 12_000, 0),
        ((0, *(None,) * 6), [0, *[700] * 6], 700, 12_000, 0),
        ((1200, 600, *(None,) * 5), [1200, 600, *[480] * 5], 480, 12_000, 0),
        # Every payday has one, and together they are too low or too high.
        ((500,) * 7, [500] * 7, None, 11_300, 700),
        ((700,) * 7, [700] * 7, None, 12_700, 0),
        # More than is missing: nothing is left for the others.
        ((3400, 3000, 3000, *(None,) * 4), [3400, 3000, 3000, 0, 0, 0, 0], 0, 17_200, 0),
    ],
)
def test_the_others_share_what_is_left(
    chosen: tuple[float | None, ...],
    amounts: list[float],
    share: float | None,
    end: float,
    short: float,
) -> None:
    now = standing(*chosen)
    assert now.amounts(350) == amounts
    assert sv.ahead(now, 350) == {
        "next_payday_amount": amounts[0],
        "share_per_payday": share,
        "plan_end": end,
        "plan_short": short,
    }
    # The even share doesn't depend on what was chosen.
    assert now.per_payday(350) == 600


def test_three_amounts_and_the_rest_shared() -> None:
    now = standing(3400, 3000, 3000, *(None,) * 4, goal=22_000)
    assert now.amounts(350) == [3400, 3000, 3000, 1200, 1200, 1200, 1200]


def test_this_period_and_every_payday_are_what_is_missing() -> None:
    """To the cent, whatever was chosen, as long as one payday is free to make up the rest."""
    dice = random.Random(18)
    paydays = [date(2031, 3, 21) + timedelta(days=30 * n) for n in range(12)]
    for _ in range(3000):
        count = dice.randint(1, 12)
        chosen = [dice.choice([None, 0, round(dice.uniform(0, 900), 2)]) for _ in range(count)]
        chosen[dice.randrange(count)] = None
        now = standing(*chosen, goal=round(dice.uniform(8000, 40_000), 2))
        this_period = round(dice.uniform(0, 500), 2)
        rows = sv.moves(now, this_period, paydays[0], [], paydays[:count], paydays[0])
        rows = [row for row in rows if not row["done"]]
        total = round(sum(row["amount"] for row in rows), 2)
        kept = this_period + sum(amount or 0 for amount in chosen)
        assert total == pytest.approx(max(now.missing, kept), abs=0.005)
        assert rows[-1]["after"] == pytest.approx(sv.ahead(now, this_period)["plan_end"], abs=0.005)
        assert all(row["amount"] >= 0 for row in rows)


MARCH, APRIL, MAY = date(2031, 3, 21), date(2031, 4, 21), date(2031, 5, 21)


@pytest.mark.parametrize(
    ("amounts", "found"),
    [
        ({MARCH: 10}, {MARCH: MARCH}),
        # A weekend, or a salary that came early or late.
        ({date(2031, 3, 23): 10, date(2031, 4, 18): 20}, {MARCH: date(2031, 3, 23), APRIL: date(2031, 4, 18)}),
        # Further than two weeks from any payday.
        ({date(2031, 6, 10): 10}, {}),
        # Two near one payday: the nearest gets it, the other none.
        ({date(2031, 5, 19): 10, date(2031, 5, 22): 20}, {MAY: date(2031, 5, 22)}),
    ],
)  # fmt: skip
def test_an_amount_goes_to_the_nearest_payday(
    amounts: dict[date, float], found: dict[date, date]
) -> None:
    assert sv.placed(amounts, [MARCH, APRIL, MAY]) == found


# --- in the household ------------------------------------------------------------------


async def test_an_amount_drives_every_number(hass: HomeAssistant, household) -> None:
    before, plan = budget(hass), savings(hass)
    assert ahead(hass) == [(day, 600, False) for day in [*PAYDAYS, LAST]]
    assert (plan["next_payday_amount"], plan["share_per_payday"]) == (600, 600)
    assert await put(hass, PAYDAYS[0], 900) == {"date": PAYDAYS[0], "amount": 900}

    now, plan = budget(hass), savings(hass)
    assert ahead(hass) == [
        (PAYDAYS[0], 900, True),
        *((day, 550, False) for day in [*PAYDAYS[1:], LAST]),
    ]
    assert (plan["next_payday_amount"], plan["share_per_payday"]) == (900, 550)
    assert plan["needed_per_payday"] == 600
    assert (plan["plan_end"], plan["plan_short"], plan["plan"][-1]["after"]) == (12_000, 0, 12_000)
    # This period is as it was, and the next one keeps 300 more aside.
    assert (now["today"], now["period_flow"]) == (before["today"], before["period_flow"])
    assert now["next_period"]["to_savings"] == 900
    assert now["next_period"]["free"] == pytest.approx(before["next_period"]["free"] - 300)
    assert [(move["date"], move["amount"]) for move in plan["moves"] if move["to"] == "savings"][:3] == [
        ("2031-03-07", 350), (PAYDAYS[0], 900), (PAYDAYS[1], 550),
    ]  # fmt: skip
    # Both the forecast and the what-if still end on the goal when the plan is kept.
    assert plan["outlook"]["plan"]["projected"] == 12_000


async def test_the_advice_has_the_next_paydays_own_amount(hass: HomeAssistant, household) -> None:
    await choose(hass, 0)
    await put(hass, PAYDAYS[0], 725)
    advice = hass.states.get("sensor.household_money_health").attributes["advice"]
    assert {
        "key": "save_on_payday",
        "params": {"amount": 725, "date": PAYDAYS[0]},
    } in advice


async def test_nothing_on_a_payday_is_an_amount_too(hass: HomeAssistant, household) -> None:
    await put(hass, PAYDAYS[1], 0)
    assert ahead(hass)[:3] == [
        (PAYDAYS[0], 700, False),
        (PAYDAYS[1], 0, True),
        (PAYDAYS[2], 700, False),
    ]
    # Nothing to move isn't a move.
    assert PAYDAYS[1] not in [move["date"] for move in savings(hass)["moves"]]
    # Without an amount it's calculated again.
    await put(hass, PAYDAYS[1], None)
    assert ahead(hass) == [(day, 600, False) for day in [*PAYDAYS, LAST]]


async def test_amounts_that_are_too_low_end_below_the_goal(hass: HomeAssistant, household) -> None:
    for day in [*PAYDAYS, LAST]:
        await put(hass, day, 500)
    plan = savings(hass)
    assert (plan["plan_end"], plan["plan_short"], plan["share_per_payday"]) == (11_300, 700, None)
    assert plan["plan"][-1]["after"] == plan["outlook"]["plan"]["projected"] == 11_300


async def test_an_amount_no_salary_can_pay(hass: HomeAssistant, household) -> None:
    normal = budget(hass)["next_period"]
    room = normal["income"] - normal["bills"]
    await put(hass, PAYDAYS[0], room + 100)
    now, (first, second, *_) = (
        budget(hass)["next_period"],
        [row for row in savings(hass)["plan"] if "chosen" in row],
    )
    assert (first["amount"], first["short"], second["short"]) == (
        room + 100,
        pytest.approx(100, abs=0.01),
        0,
    )
    assert (now["to_savings"], now["per_day"]) == (room + 100, 0)


async def test_it_survives_a_restart(hass: HomeAssistant, household) -> None:
    await put(hass, PAYDAYS[2], 1000)
    had = savings(hass)["plan"]
    await restart(hass)
    assert savings(hass)["plan"] == had and (PAYDAYS[2], 1000, True) in ahead(hass)


async def salary_comes(
    hass: HomeAssistant, fake_client, freezer: FrozenDateTimeFactory, day: str
) -> None:
    fake_client.transactions["uid-sam"].append(raw(1710, day, "Harbor Cafe", text="Wages"))
    freezer.move_to(f"{day}T12:00:00+01:00")
    await later(hass, freezer, 9)


@pytest.mark.parametrize("day", ["2031-03-19", "2031-03-21"])
async def test_on_payday_it_is_the_amount_of_the_new_period(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory, day: str
) -> None:
    await put(hass, PAYDAYS[0], 800)
    await put(hass, PAYDAYS[1], 500)
    await salary_comes(hass, fake_client, freezer, day)
    saving = budget(hass)["saving"]
    assert (saving["amount"], saving["chosen"]) == (800, True)
    assert ahead(hass)[0] == (PAYDAYS[1], 500, True)
    assert savings(hass)["unplaced"] == []
    await restart(hass)
    assert budget(hass)["saving"]["amount"] == 800
    # The number still changes it, and the button goes back to the calculated amount.
    await choose(hass, 300)
    assert budget(hass)["saving"]["amount"] == 300
    await hass.services.async_call("button", "press", {"entity_id": RESET}, blocking=True)
    assert not budget(hass)["saving"]["chosen"]
    assert ahead(hass)[0] == (PAYDAYS[1], 500, True)


async def test_what_was_moved_comes_off_it(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    await put(hass, PAYDAYS[0], 800)
    fake_client.transactions["uid-savings"].append(
        raw(300, "2031-03-21", "Joint", iban="NL00TEST0000000099")
    )
    await salary_comes(hass, fake_client, freezer, "2031-03-21")
    saved = budget(hass)["saving"]["saved"]
    assert float(hass.states.get(NUMBER).state) == 800 - saved


async def test_an_amount_after_the_goal_is_kept_and_said(hass: HomeAssistant, household) -> None:
    await put(hass, PAYDAYS[4], 1000)
    await set_household(hass, goal_date="2031-06-30")
    plan = savings(hass)
    assert plan["unplaced"] == [{"date": PAYDAYS[4], "amount": 1000, "reason": "after_goal"}]
    assert [chosen for *_, chosen in ahead(hass)] == [False] * 4
    assert plan["plan"][-1]["after"] == 12_000
    # It's back with the goal.
    await set_household(hass, goal_date="2031-09-30")
    assert savings(hass)["unplaced"] == [] and (PAYDAYS[4], 1000, True) in ahead(hass)


async def test_without_a_goal_the_amounts_are_kept(hass: HomeAssistant, household) -> None:
    await put(hass, PAYDAYS[0], 1000)
    await set_household(hass, goal_amount=0)
    assert savings(hass)["unplaced"] == [{"date": PAYDAYS[0], "amount": 1000, "reason": "no_goal"}]
    with pytest.raises(ServiceValidationError) as err:
        await put(hass, PAYDAYS[0], 5)
    assert err.value.translation_key == "no_goal"
    # It can still be cleared.
    await put(hass, PAYDAYS[0], None)
    assert savings(hass)["unplaced"] == []


async def test_an_amount_without_a_payday_is_kept_and_said(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    await put(hass, PAYDAYS[0], 800)
    await salary_comes(hass, fake_client, freezer, "2031-04-08")
    assert not budget(hass)["saving"]["chosen"]
    assert savings(hass)["unplaced"] == [{"date": PAYDAYS[0], "amount": 800, "reason": "no_payday"}]
    await put(hass, PAYDAYS[0], None)
    assert savings(hass)["unplaced"] == []


async def test_only_a_payday_gets_an_amount(hass: HomeAssistant, household) -> None:
    for day in ("2031-03-22", "2031-02-21", "2031-10-21"):
        with pytest.raises(ServiceValidationError) as err:
            await put(hass, day, 100)
        assert err.value.translation_key == "no_payday"
    assert ahead(hass) == [(day, 600, False) for day in [*PAYDAYS, LAST]]


async def test_who_may_set_the_number_may_set_a_payday(
    hass: HomeAssistant, household, hass_read_only_user, hass_admin_user
) -> None:
    with pytest.raises(Unauthorized):
        await put(hass, PAYDAYS[0], 100, context=Context(user_id=hass_read_only_user.id))
    person = await hass.auth.async_create_user("Robin", group_ids=["system-users"])
    assert not person.is_admin
    for user, amount in ((person, 100), (hass_admin_user, 200)):
        await put(hass, PAYDAYS[0], amount, context=Context(user_id=user.id))
        assert ahead(hass)[0] == (PAYDAYS[0], amount, True)


async def test_the_right_to_the_number_is_enough(
    hass: HomeAssistant, household, hass_ws_client, hass_read_only_user, hass_read_only_access_token
) -> None:
    client = await hass_ws_client(hass, hass_read_only_access_token)
    message = {"type": "fibbers_bridge/set_payday_amount", "date": PAYDAYS[0], "amount": 5}
    assert (await ws_call(client, message))["error"]["message"] == "Unauthorized"
    assert not ahead(hass)[0][2]
    hass_read_only_user.mock_policy({"entities": {"entity_ids": {NUMBER: {"control": True}}}})
    assert (await ws_call(client, message))["success"]
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ahead(hass)[0] == (PAYDAYS[0], 5, True)


async def test_the_days_before_keep_their_budget(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    """The salary of the 21st came on the 19th and is only read on the 21st: the two days between
    are worked out afterwards, and don't change with the amount."""
    await put(hass, PAYDAYS[0], 2000)
    fake_client.transactions["uid-sam"].append(raw(1710, "2031-03-19", "Harbor Cafe", text="Wages"))
    freezer.move_to("2031-03-21T12:00:00+01:00")
    await later(hass, freezer, 9)

    def before() -> list[float | None]:
        plan = household_entry(hass).runtime_data.data.plan
        return [plan.budget(date(2031, 3, day)) for day in (19, 20)]

    had = before()
    assert None not in had and budget(hass)["saving"]["amount"] == 2000
    await hass.services.async_call("button", "press", {"entity_id": RESET}, blocking=True)
    await restart(hass)
    assert not budget(hass)["saving"]["chosen"] and before() == had


async def test_a_salary_that_is_late(
    hass: HomeAssistant, household, freezer: FrozenDateTimeFactory
) -> None:
    for now in ("2031-03-21T09:00:00+01:00", "2031-03-25T09:00:00+01:00"):
        freezer.move_to(now)
        await later(hass, freezer, 1)
        await put(hass, PAYDAYS[0], 800)
        assert ahead(hass)[0] == (PAYDAYS[0], 800, True)
        plan = savings(hass)
        assert plan["plan_end"] == plan["outlook"]["plan"]["projected"] == 12_000
        assert plan["unplaced"] == []


async def test_a_goal_that_is_reached_already(hass: HomeAssistant, household) -> None:
    await set_household(hass, goal_amount=5000)
    assert ahead(hass) == [] and savings(hass)["share_per_payday"] == 0
    await put(hass, PAYDAYS[1], 300)
    assert [amount for _, amount, _ in ahead(hass)] == [0, 300, 0, 0, 0, 0, 0]
    assert (savings(hass)["plan_end"], savings(hass)["plan_short"]) == (7750, 0)


async def test_only_the_last_payday_has_one(hass: HomeAssistant, household) -> None:
    await put(hass, LAST, 100)
    rows = ahead(hass)
    assert rows[-1] == (LAST, 100, True) and rows[0] == (PAYDAYS[0], 683.33, False)
    assert savings(hass)["plan"][-1]["after"] == 12_000


async def test_without_a_balance_the_amounts_are_kept(
    hass: HomeAssistant, household, monkeypatch: pytest.MonkeyPatch
) -> None:
    await put(hass, PAYDAYS[0], 900)
    monkeypatch.setattr(sv, "balance", lambda *_: None)
    household_entry(hass).runtime_data.async_recompute()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert savings(hass)["plan"] == []
    assert savings(hass)["unplaced"] == [{"date": PAYDAYS[0], "amount": 900, "reason": "no_goal"}]


async def test_without_a_known_income_nothing_is_short(
    hass: HomeAssistant, household, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(income, "find", lambda *_: [])
    household_entry(hass).runtime_data.async_recompute()
    await hass.async_block_till_done(wait_background_tasks=True)
    day = savings(hass)["paydays_remaining"][0]["date"]
    await put(hass, day, 500)
    tried = await preview(hass, save=700, payday=day)
    assert (tried["before"]["short"], tried["after"]["short"], tried["most"]) == (None, None, None)
    assert next(row for row in savings(hass)["plan"] if row["date"] == day)["short"] is None


async def test_a_preview_of_this_period_says_what_the_others_share(
    hass: HomeAssistant, household
) -> None:
    for day in PAYDAYS:
        await put(hass, day, 500)
    after = (await preview(hass, save=100))["after"]
    assert (after["per_payday"], after["share_per_payday"]) == (635.71, 1450)


async def test_the_websocket_command(hass: HomeAssistant, household, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    message = {"type": "fibbers_bridge/set_payday_amount", "date": PAYDAYS[0], "amount": 450}
    answer = await ws_call(client, message)
    assert answer["result"] == {"date": PAYDAYS[0], "amount": 450}
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ahead(hass)[0] == (PAYDAYS[0], 450, True)
    assert (await ws_call(client, {**message, "amount": None}))["result"]["amount"] is None
    assert (await ws_call(client, {**message, "amount": -1}))["error"]["code"] == "invalid_format"


# --- trying it first -------------------------------------------------------------------


@pytest.mark.parametrize("amount", [0, 600, 900, 6000])
async def test_a_preview_of_a_payday_is_what_it_becomes(
    hass: HomeAssistant, household, amount: float
) -> None:
    await put(hass, PAYDAYS[1], 400)
    had = savings(hass)["plan"]
    tried = await preview(hass, save=amount, payday=PAYDAYS[0])
    assert savings(hass)["plan"] == had
    assert (tried["before"]["amount"], tried["before"]["chosen"]) == (633.33, False)
    assert tried["calculated"] == 633.33
    await put(hass, PAYDAYS[0], amount)
    plan, normal = savings(hass), budget(hass)["next_period"]
    row = next(row for row in plan["plan"] if row["date"] == PAYDAYS[0])
    assert tried["after"] == {
        "amount": row["amount"],
        "chosen": True,
        "short": row["short"],
        "per_day": normal["per_day"],
        "share_per_payday": plan["share_per_payday"],
        "plan_end": plan["plan_end"],
        "plan_short": plan["plan_short"],
    }
    assert tried["period"] == {key: normal[key] for key in ("start", "end", "days")}
    assert tried["most"] == round(normal["income"] - normal["bills"], 2)
    assert (tried["paydays_left"], tried["goal_date"]) == (7, "2031-09-30")


async def test_a_preview_asks_for_a_payday_with_what_to_save(
    hass: HomeAssistant, household
) -> None:
    for fields in ({"payday": PAYDAYS[0]}, {"spend": 5, "payday": PAYDAYS[0]}):
        with pytest.raises(ServiceValidationError) as err:
            await preview(hass, **fields)
        assert err.value.translation_key == "spend_or_save"
    with pytest.raises(ServiceValidationError) as err:
        await preview(hass, save=5, payday="2031-03-22")
    assert err.value.translation_key == "no_payday"


async def test_the_what_if_of_another_goal_date_keeps_the_amounts(
    hass: HomeAssistant, household
) -> None:
    await put(hass, PAYDAYS[0], 900)
    await put(hass, PAYDAYS[4], 100)
    asked = await hass.services.async_call(
        DOMAIN, "bank_budget", {"goal_date": "2031-06-30"}, blocking=True, return_response=True
    )
    # Four paydays, one of 900: the 100 is after this goal.
    goal = asked["goal"]
    assert (goal["next_payday_amount"], goal["paydays_left"]) == (900, 4)
    left = 4550 - goal["needed_this_period"] - 900
    assert goal["share_per_payday"] == pytest.approx(left / 3, abs=0.01)
    now = (
        await hass.services.async_call(
            DOMAIN, "bank_budget", {}, blocking=True, return_response=True
        )
    )["goal"]
    assert now["share_per_payday"] == savings(hass)["share_per_payday"]
