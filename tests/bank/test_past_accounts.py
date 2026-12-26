"""The answers of `data/past_accounts.json`: the pay periods of the spending table and
`money_flow`, on the household of `past_household`."""

from __future__ import annotations

from collections.abc import Callable
import json
import re
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.finance.merchants import savings_key
from homeassistant.core import HomeAssistant

from . import past_household as past
from .conftest import add_subentry, admin_client, later, refresh, set_household, setup, ws_call

PERIODS = past.EXAMPLES["pay_periods"]
FLOW = past.EXAMPLES["money_flow"]
FLOWS = ("in", "out", "moved")
Ask = Callable[..., Any]


@pytest.fixture
async def start(hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory):
    """Set it up, with `change` made to the payments first."""

    async def _start(
        change: Callable[[dict[str, list[dict[str, Any]]]], None] | None = None, **more: Any
    ) -> None:
        freezer.move_to(past.NOW)
        fake_client.transactions = past.payments()
        if change:
            change(fake_client.transactions)
        fake_client.balances = past.balances()
        await setup(hass, past.add_entries(hass, pem, **more))

    return _start


@pytest.fixture
def ask(hass: HomeAssistant, hass_ws_client, hass_read_only_user) -> Ask:
    """Ask as a user who isn't an admin."""
    clients: list[Any] = []

    async def _ask(command: str, **fields: Any) -> dict[str, Any]:
        if not clients:
            clients.append(await admin_client(hass, hass_ws_client, hass_read_only_user))
        answer = await ws_call(clients[0], {"type": f"{DOMAIN}/{command}", **fields})
        assert answer["success"], answer
        return answer["result"]

    return _ask


def added(rows: list[dict[str, Any]]) -> float:
    return round(sum(row["amount"] for row in rows), 2)


async def test_the_pay_periods(hass: HomeAssistant, start, ask: Ask) -> None:
    await start()
    table = await ask("spending_table", periods=13)
    assert [c["start"] for c in table["columns"]] == [p["start"] for p in PERIODS]
    assert table["came_in"]["values"] == [p["came_in"] for p in PERIODS]
    assert table["total"]["values"] == [p["spent"] for p in PERIODS]
    assert table["savings"]["values"] == [p["saved"] for p in PERIODS]
    assert table["savings"]["after"] == [p["savings_after"] for p in PERIODS]
    assert table["savings"]["after"][-1] == float(hass.states.get("sensor.household_savings").state)
    # What was paid back is in what came in and not in the income.
    assert table["reimbursed"]["values"] == [0, 260, *[0] * 11]
    assert table["came_in"]["average"] == 3912
    rows = {row["label"]: row for row in table["rows"]}
    assert {name: row["average"] for name, row in rows.items()} == past.EXAMPLES["usual"]
    for i, period in enumerate(PERIODS):
        for category in period["categories"]:
            row, says = rows[category["category"]], category["says"]
            assert row["values"][i] == category["amount"]
            if i == len(PERIODS) - 1:
                assert row["flags"][i] is None
                continue
            flag = {"more": "above", "less": "below", "usual": "normal"}[says.split()[-1]]
            assert row["flags"][i] == flag, (period["start"], category)
            if flag != "normal":
                assert says.startswith(f"€{abs(row['values'][i] - row['average']):.0f} ")
    # The running period: what is left of the usual amount, or over it.
    for category in PERIODS[-1]["categories"]:
        left = rows[category["category"]]["average"] - category["amount"]
        if category["category"] != "Rent":
            assert category["says"].startswith(f"€{abs(left):.0f} {'left' if left > 0 else 'over'}")
    due = hass.states.get("sensor.household_day_budget").attributes["fixed_costs_due"]
    assert [(d["due_date"], d["amount"]) for d in due if d["rent"]] == [("2031-03-07", 845)]


@pytest.mark.parametrize("flow", FLOWS)
async def test_the_running_period(start, ask: Ask, flow: str) -> None:
    await start()
    found = await ask("money_flow", flow=flow, limit=100)
    assert (found["since"], found["totals"]) == (FLOW["since"], FLOW["totals"])
    assert found["has_more"] is False
    fields = (
        "date",
        "time",
        "amount",
        "method",
        "detail",
        *(("from", "to") if flow == "moved" else ("title", "account")),
    )
    fields += {"in": ("income",), "out": (), "moved": ()}[flow]
    _same(found["transactions"], FLOW["rows"][flow], fields)
    if flow == "out":
        assert sorted(
            (r["title"], r["amount"], r["category_label"]) for r in found["transactions"]
        ) == sorted((r["title"], r["amount"], r["category"]) for r in FLOW["rows"]["out"])
    if flow == "moved":
        assert {r["to"]: r["savings"] for r in found["transactions"]} == {
            "Joint": None,
            "Trip pot": "in",
        }
    assert added(found["transactions"]) == FLOW["totals"][flow]


def _same(
    found: list[dict[str, Any]], expected: list[dict[str, Any]], fields: tuple[str, ...]
) -> None:
    """The order of payments without a time on one day is nobody's promise."""

    def key(row: dict[str, Any]) -> str:
        return json.dumps({f: row[f] for f in fields}, sort_keys=True)

    assert sorted(map(key, found)) == sorted(map(key, expected))
    assert [r["date"] for r in found] == sorted((r["date"] for r in expected), reverse=True)


async def test_every_period_adds_up_to_its_column(start, ask: Ask) -> None:
    await start()
    table = await ask("spending_table", periods=13)
    for i in range(13):
        found = await ask("money_flow", flow="all", period=i - 12, limit=500)
        assert found["since"] == table["columns"][i]["start"]
        assert found["totals"]["out"] == -table["total"]["values"][i]
        assert found["totals"]["in"] == round(
            table["income"]["values"][i] + table["reimbursed"]["values"][i], 2
        )
        assert found["totals"]["in"] == table["came_in"]["values"][i]
        rows = found["transactions"]
        assert {f: added([r for r in rows if r["flow"] == f]) for f in FLOWS} == found["totals"]
        assert [(r["date"], r["time"] or "") for r in rows] == sorted(
            ((r["date"], r["time"] or "") for r in rows), reverse=True
        )
        for flow in FLOWS:
            alone = await ask("money_flow", flow=flow, period=i - 12, limit=500)
            assert alone["transactions"] == [r for r in rows if r["flow"] == flow]


async def test_paging_and_search_leave_the_totals(start, ask: Ask) -> None:
    await start()
    whole = (await ask("money_flow", flow="out", limit=100))["transactions"]
    seen: list[dict[str, Any]] = []
    more: dict[str, Any] = {}
    while True:
        page = await ask("money_flow", flow="out", limit=10, **more)
        assert page["totals"] == FLOW["totals"]
        seen += page["transactions"]
        if not page["has_more"]:
            break
        more = {"before": seen[-1]["id"]}
    assert seen == whole
    for text, count in (
        ("bookworm", 1),
        ("eating", 6),
        ("52.10", 1),
        ("52,1", 1),
        ("nothing like it", 0),
    ):
        found = await ask("money_flow", flow="out", search=text)
        assert (len(found["transactions"]), found["totals"]) == (count, FLOW["totals"]), text
    assert len((await ask("money_flow", flow="moved", search="trip"))["transactions"]) == 1
    before = await ask("money_flow", flow="out", before="2031-02-23")
    assert {r["date"] for r in before["transactions"]} == {"2031-02-22", "2031-02-21"}


async def test_what_it_refuses(
    hass: HomeAssistant, start, hass_ws_client, hass_read_only_user
) -> None:
    await start()
    client = await admin_client(hass, hass_ws_client, hass_read_only_user)
    for fields, code in (
        ({}, "invalid_format"),
        ({"flow": "sideways"}, "invalid_format"),
        ({"flow": "in", "period": 1}, "invalid_format"),
        ({"flow": "in", "period": -13}, "invalid_format"),
        ({"flow": "in", "before": "nobody"}, "fibbers_bridge_error"),
    ):
        answer = await ws_call(client, {"type": f"{DOMAIN}/money_flow", **fields})
        assert (answer["success"], answer["error"]["code"]) == (False, code), fields


async def test_a_move_listed_on_one_side_and_then_on_both(
    hass: HomeAssistant, start, ask: Ask, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    left, arrived = past.transfer("Sam", "Joint", 75, "2031-03-02", booked="2031-03-03").values()
    await start(lambda payments: payments["uid-sam"].append(left))
    first = await ask("money_flow", flow="moved")
    fake_client.transactions["uid-joint"].append(arrived)
    await later(hass, freezer, 2)
    await refresh(hass)
    joint = [
        r
        for r in (
            await ask(
                "transactions",
                entity_id="sensor.example_bank_sam_joint_0203_balance",
                kind="transfer",
            )
        )["transactions"]
        if r["amount"] == 75
    ]
    second = await ask("money_flow", flow="moved")
    assert len(joint) == 1  # it did come in
    assert first == second
    assert first["totals"]["moved"] == FLOW["totals"]["moved"] + 75


async def test_a_move_across_payday(start, ask: Ask) -> None:
    def add(payments: dict[str, list[dict[str, Any]]]) -> None:
        for uid, tx in past.transfer("Sam", "Joint", 75, "2031-02-20", booked="2031-02-21").items():
            payments[uid].append(tx)

    await start(add)
    now, before = [
        await ask("money_flow", flow="moved", period=period, limit=100) for period in (0, -1)
    ]
    assert now["totals"] == FLOW["totals"]
    assert [r["date"] for r in before["transactions"] if r["amount"] == 75] == ["2031-02-20"]
    assert before["totals"]["moved"] == 200 + 250 + 75


async def test_an_account_two_banks_link_counts_once(start, ask: Ask) -> None:
    await start(joint_twice=True)
    for flow in FLOWS:
        found = await ask("money_flow", flow=flow, limit=100)
        assert found["totals"] == FLOW["totals"]
        assert added(found["transactions"]) == FLOW["totals"][flow]
        assert len(found["transactions"]) == len(FLOW["rows"][flow])


async def test_the_first_and_the_last_day(start, ask: Ask) -> None:
    def add(payments: dict[str, list[dict[str, Any]]]) -> None:
        for day, amount in (("2031-01-21", -1.01), ("2031-02-20", -2.02), ("2031-02-21", -4.04)):
            payments["uid-joint"].append(past.raw(amount, day, "Fresh Corner", ref=f"edge-{day}"))

    await start(add)
    amounts = {
        p: {
            r["amount"]
            for r in (await ask("money_flow", flow="out", period=p, limit=100))["transactions"]
        }
        for p in (0, -1)
    }
    assert {-1.01, -2.02} <= amounts[-1] and -4.04 in amounts[0]
    assert not {-1.01, -2.02} & amounts[0] and -4.04 not in amounts[-1]


async def test_a_salary_booked_a_day_after_it_was_made(start, ask: Ask) -> None:
    """The period starts when it's booked, so that is where the salary counts."""

    def late(payments: dict[str, list[dict[str, Any]]]) -> None:
        salary = next(
            t
            for t in payments["uid-sam"]
            if t["booking_date"] == "2031-02-21" and "Salary" in t["remittance_information"][0]
        )
        salary["transaction_datetime"] = "2031-02-20T23:10:00"

    await start(late)
    found = await ask("money_flow", flow="in")
    assert found["since"] == "2031-02-21" and found["totals"] == FLOW["totals"]
    salary = next(r for r in found["transactions"] if r["title"] == "Harbor Café")
    assert (salary["date"], salary["time"], salary["income"]) == ("2031-02-21", None, "salary")
    assert added(found["transactions"]) == found["totals"]["in"]


async def test_a_shop_without_a_category_asks_for_one(
    hass: HomeAssistant, start, ask: Ask, hass_ws_client, hass_admin_user
) -> None:
    await start()
    admin = await admin_client(hass, hass_ws_client, hass_admin_user)
    questions = (await ws_call(admin, {"type": f"{DOMAIN}/questions"}))["result"]["questions"]
    kiosk = next(q for q in questions if q["kind"] == "category" and q["name"] == "Corner Kiosk")
    rows = (await ask("money_flow", flow="all", limit=100))["transactions"]
    asked = {r["title"]: r["question"] for r in rows if r["question"]}
    assert asked["Corner Kiosk"] == {"id": kiosk["id"], "name": "Corner Kiosk"}
    assert set(asked) == {"Corner Kiosk", "Market Stall"}
    await add_subentry(
        hass, "category", "Snacks", key="snacks", keywords=["corner kiosk"], order=20
    )
    rows = (await ask("money_flow", flow="out", limit=100))["transactions"]
    assert {r["title"] for r in rows if r["question"]} == {"Market Stall"}


async def test_savings_after_is_unknown_without_a_balance(
    hass: HomeAssistant, start, ask: Ask
) -> None:
    await start()
    await set_household(hass, savings_account="cp:0123456789abcdef")
    hass.config_entries.async_update_entry(
        next(e for e in hass.config_entries.async_entries(DOMAIN) if e.entry_id == "entry-sam"),
        options={
            "payday_entity": "",
            "person_name": "Sam",
            "account_roles": {"hash-joint": "joint", "hash-savings": "person"},
            "income_match": "harbor café",
            "payday_day": 21,
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.household_savings").state == "unknown"
    assert (await ask("spending_table", periods=3))["savings"]["after"] == [None] * 3


async def test_the_habits_are_the_last_periods_of_the_table(
    hass: HomeAssistant, start, ask: Ask
) -> None:
    await start()
    await set_household(hass, goal_amount=12_000, goal_date="2031-09-30")
    attributes = hass.states.get("sensor.household_savings").attributes
    # September to February by calendar month: 2,900 over six.
    assert attributes["avg_per_payday"] == 483.33
    assert attributes["projected_at_goal_date"] == 10_833.31
    assert attributes["outlook"]["six_months"] == {
        "per_payday": 483.33,
        "projected": 10_833.31,
        "reached_on": "2031-12-21",
    }
    habits = attributes["outlook"]["habits"]
    table = await ask("spending_table", periods=9)
    assert habits["periods"] == [
        {key: column[key] for key in ("start", "end", "partial")} | {"saved": saved}
        for column, saved in zip(table["columns"], table["savings"]["values"])
    ]
    assert {key: habits[key] for key in ("per_payday", "reached_on", "made", "of")} == {
        "per_payday": 287.5,
        "reached_on": "2032-06-21",
        "made": 1,
        "of": 9,
    }


async def test_an_account_set_aside_is_not_in_the_savings(
    hass: HomeAssistant, start, ask: Ask
) -> None:
    def add(payments: dict[str, list[dict[str, Any]]]) -> None:
        payments["uid-joint"].append(
            past.raw(-300, "2031-02-25", "Sam", text="To savings account B5550123")
        )

    await start(add)
    before = (await ask("spending_table", periods=13))["savings"]
    await add_subentry(
        hass,
        "savings_account",
        "Buffer",
        account=savings_key("B5550123"),
        **{"for": "rent", "balance": 0, "date": "2031-02-20"},
    )
    after = (await ask("spending_table", periods=13))["savings"]
    assert before == after and after["after"][-1] == 7450
    (moved,) = [
        r for r in (await ask("money_flow", flow="moved"))["transactions"] if r["amount"] == 300
    ]
    assert (moved["from"], moved["to"], moved["savings"]) == ("Joint", "Buffer", None)


async def test_nothing_the_bank_wrote_gets_out(
    start, ask: Ask, caplog: pytest.LogCaptureFixture
) -> None:
    await start()
    shown = json.dumps(await ask("money_flow", flow="all", limit=500))
    for text in (shown, caplog.text):
        assert not re.search(r"NL00TEST\d{10}|Machtiging ID: ..550123", text)
