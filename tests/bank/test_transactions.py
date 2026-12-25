"""Transactions per account: kinds, own transfers by name, masking, paging and
the websocket command, on a salary day across two bank entries."""

from __future__ import annotations

import json

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.finance import household as hh, transactions as tv
from custom_components.fibbers_bridge.finance.classify import Classified
from custom_components.fibbers_bridge.household.data import finance
from homeassistant.components.recorder.db_schema import StateAttributes
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from . import household_data as data
from .conftest import bank_entry, household_mock, update_category

SALARY_DAY = "2026-12-18"
NOW = "2026-12-18T20:00:00+01:00"
X, Y, Z = "X11112222", "Y33334444", "Z55556666"


def _savings(number: str) -> str:
    return f"Oranje spaarrekening {number}"


def salary_day() -> dict[str, list[dict]]:
    """Person A is paid and sends money to the joint account, which sends it on
    to savings X; some comes back from X and goes on to Person A; card payments
    round up to savings Y; savings Z pays into the joint account."""
    raw, day = data.raw, SALARY_DAY
    a = [
        raw(1200, day, "Employer A", text="Salary december", ref="a1"),
        raw(-1200, day, "Joint", iban=data.IBAN_JOINT, text="Naar Joint", ref="a2"),
        raw(-0.6, day, "Person A", text=f"Afronding {_savings(Y)}", ref="a3"),
        raw(-0.25, day, "Person A", text=f"Afronding {_savings(Y)}", ref="a4"),
        raw(75, day, "Joint", iban=data.IBAN_JOINT, text="Terug", ref="a5"),
        raw(-12.4, day, "Cafe", ref="a6"),
    ]
    joint = [
        raw(1200, day, "Person A", iban=data.IBAN_A, text="Naar Joint", ref="j1"),
        raw(-1200, day, "Person A", text=f"Naar {_savings(X)}", ref="j2"),
        raw(75, day, "Person A", text=f"Van {_savings(X)}", ref="j3"),
        raw(-75, day, "Person A", iban=data.IBAN_A, text=f"Terug naar {data.IBAN_A}", ref="j4"),
        raw(50, "2026-12-15", "Person B", text=f"Van {_savings(Z)}", ref="j5"),
        raw(-42.1, day, "Albert Heijn 1234", ref="j6"),
    ]
    b = [
        raw(1900, "2026-12-01", "Employer B", text="Salary", ref="b1"),
        raw(-400, "2026-12-01", "Joint", iban=data.IBAN_JOINT, text="Naar Joint", ref="b2"),
    ]
    return {"uid-a": a, "uid-joint": joint, "uid-b": b}


@pytest.fixture(autouse=True)
def fake_bank(fake_client):
    fake_client.transactions = salary_day()
    fake_client.balances = {uid: data.balances(uid) for uid in ("uid-a", "uid-joint", "uid-b")}
    return fake_client


@pytest.fixture
async def household(hass: HomeAssistant, pem: str, freezer: FrozenDateTimeFactory):
    freezer.move_to(NOW)
    a = bank_entry(
        "a",
        "Bank A",
        [data.ACCOUNT_A, data.ACCOUNT_JOINT],
        pem,
        person_name="Person A",
        account_roles={"hash-joint": "joint"},
        income_match="employer a",
    )
    b = bank_entry(
        "b",
        "Bank B",
        [data.ACCOUNT_B],
        pem,
        person_name="Person B",
        income_match="employer b",
        payday_day=1,
    )
    a.add_to_hass(hass)
    b.add_to_hass(hass)
    await hass.config_entries.async_setup("entry-a")
    await hass.async_block_till_done(wait_background_tasks=True)
    return a, b


def _entity(hass: HomeAssistant, entry: str, account: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", "fibbers_bridge", f"{entry}_balance_{account}"
    )
    assert entity_id
    return entity_id


async def test_the_payments_stay_out_of_the_recorder(hass: HomeAssistant, household) -> None:
    state = hass.states.get(_entity(hass, "entry-a", "hash-a"))
    assert state.attributes["recent_transactions"]
    stored = json.loads(StateAttributes.shared_attrs_bytes_from_event(_changed(state), None))
    assert stored["account_type"] == "CACC" and "recent_transactions" not in stored


def _changed(state: State) -> Event[EventStateChangedData]:
    return Event(
        EVENT_STATE_CHANGED, {"entity_id": state.entity_id, "old_state": None, "new_state": state}
    )


async def test_a_salary_day_is_income_and_transfers(hass: HomeAssistant, household) -> None:
    attrs = hass.states.get(_entity(hass, "entry-a", "hash-a")).attributes
    rows = attrs["recent_transactions"]
    assert [r["date"] for r in rows] == sorted((r["date"] for r in rows), reverse=True)
    seen = {(r["counterparty"], r["amount"]): (r["kind"], r["transfer_account"]) for r in rows}
    assert seen == {
        ("Employer A", 1200): ("income", None),
        ("Joint", -1200): ("transfer", "Joint"),
        ("Savings Y", -0.6): ("transfer", "Savings Y"),
        ("Savings Y", -0.25): ("transfer", "Savings Y"),
        ("Joint", 75): ("transfer", "Joint"),
        ("Cafe", -12.4): ("expense", None),
    }
    salary = next(r for r in rows if r["kind"] == "income")
    assert salary["category"] is None and salary["pending"] is False
    assert salary["currency"] == "EUR" and salary["account"] == "Person A"

    joint = hass.states.get(_entity(hass, "entry-a", "hash-joint")).attributes[
        "recent_transactions"
    ]
    seen = {(r["amount"], r["kind"], r["transfer_account"]) for r in joint}
    assert seen == {
        (1200, "transfer", "Person A"),
        (-1200, "transfer", "Savings X"),
        (75, "transfer", "Savings X"),
        (-75, "transfer", "Person A"),
        (50, "transfer", "Savings Z"),
        (-42.1, "expense", None),
    }
    groceries = next(r for r in joint if r["kind"] == "expense")
    # Labels follow Home Assistant's language (English here).
    assert (groceries["category"], groceries["category_label"]) == ("boodschappen", "Groceries")
    assert groceries["account"] == "Joint"

    b = hass.states.get(_entity(hass, "entry-b", "hash-b")).attributes["recent_transactions"]
    assert {(r["amount"], r["kind"], r["transfer_account"]) for r in b} == {
        (1900, "income", None),
        (-400, "transfer", "Joint"),
    }


async def test_category_label_follows_the_subentry_title(hass: HomeAssistant, household) -> None:
    await update_category(hass, "boodschappen", title="Food")
    joint = hass.states.get(_entity(hass, "entry-a", "hash-joint")).attributes[
        "recent_transactions"
    ]
    groceries = next(r for r in joint if r["kind"] == "expense")
    assert (groceries["category"], groceries["category_label"]) == ("boodschappen", "Food")
    assert (
        hass.states.get("sensor.bank_boodschappen_periode").attributes["friendly_name"]
        == "Household Food this period"
    )
    assert {e.state for e in hass.config_entries.async_entries("fibbers_bridge")} == {
        ConfigEntryState.LOADED
    }


async def test_account_numbers_are_masked(hass: HomeAssistant, household) -> None:
    joint = hass.states.get(_entity(hass, "entry-a", "hash-joint")).attributes
    text = json.dumps(joint)
    assert data.IBAN_A not in text and "12345678" not in text
    descriptions = {r["description"] for r in joint["recent_transactions"]}
    assert "Terug naar NL..0001" in descriptions
    assert "Naar Oranje spaarrekening X ···· 2222" in descriptions


async def test_transfers_are_not_spending(hass: HomeAssistant, household) -> None:
    budget = hass.states.get("sensor.household_day_budget").attributes
    assert budget["today"]["spent"] == round(42.1 + 12.4, 2)
    registry = er.async_get(hass)

    def periode(category: str):
        entity_id = registry.async_get_entity_id(
            "sensor", "fibbers_bridge", f"household_category_{category}"
        )
        return hass.states.get(entity_id)

    total = sum(
        float(periode(c).state)
        for c in ("boodschappen", "eten_buiten", "overig", "winkelen", "vaste_lasten", "wonen")
    )
    assert round(total, 2) == round(42.1 + 12.4, 2)
    items = periode("boodschappen").attributes["transactions"]
    assert items == [
        {
            "date": SALARY_DAY,
            "amount": 42.1,
            "shop": "Albert Heijn 1234",
            "kind": "expense",
            "account": "Joint",
        }
    ]


async def _ask(client, **msg):
    await client.send_json_auto_id(msg)
    return await client.receive_json()


async def test_websocket_pages_through_an_account(
    hass: HomeAssistant, household, hass_ws_client
) -> None:
    client = await hass_ws_client(hass)
    entity_id = _entity(hass, "entry-a", "hash-joint")
    first = await _ask(client, type="fibbers_bridge/transactions", entity_id=entity_id, limit=4)
    assert first["success"]
    assert len(first["result"]["transactions"]) == 4 and first["result"]["has_more"] is True
    last = first["result"]["transactions"][-1]["id"]
    rest = await _ask(client, type="fibbers_bridge/transactions", entity_id=entity_id, before=last)
    assert len(rest["result"]["transactions"]) == 2 and rest["result"]["has_more"] is False
    older = await _ask(
        client, type="fibbers_bridge/transactions", entity_id=entity_id, before=SALARY_DAY
    )
    assert [t["amount"] for t in older["result"]["transactions"]] == [50]
    spent = await _ask(
        client, type="fibbers_bridge/transactions", entity_id=entity_id, kind="expense"
    )
    assert [t["amount"] for t in spent["result"]["transactions"]] == [-42.1]


async def test_websocket_errors(hass: HomeAssistant, household, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    entity_id = _entity(hass, "entry-a", "hash-joint")
    for bad in ("sensor.household_savings", "sensor.nothing_here"):
        reply = await _ask(client, type="fibbers_bridge/transactions", entity_id=bad)
        assert reply["error"]["code"] == "not_found"
    reply = await _ask(
        client, type="fibbers_bridge/transactions", entity_id=entity_id, before="nope"
    )
    assert reply["error"]["code"] == "not_found"
    reply = await _ask(client, type="fibbers_bridge/transactions", entity_id=entity_id, limit=501)
    assert reply["error"]["code"] == "invalid_format"


async def test_websocket_is_open_to_any_user(
    hass: HomeAssistant, household, hass_ws_client, hass_read_only_access_token
) -> None:
    client = await hass_ws_client(hass, hass_read_only_access_token)
    entity_id = _entity(hass, "entry-b", "hash-b")
    reply = await _ask(client, type="fibbers_bridge/transactions", entity_id=entity_id)
    assert reply["success"] and len(reply["result"]["transactions"]) == 2


async def test_an_account_two_banks_link_comes_back_once(
    hass: HomeAssistant, pem: str, fake_bank, freezer
) -> None:
    """Two equal payments on one day are two transactions; both logins see both."""
    freezer.move_to(NOW)
    fake_bank.transactions["uid-joint"] += [
        data.raw(-50, SALARY_DAY, "Landlord", ref=ref) for ref in ("r1", "r2")
    ]
    joint = {"account_roles": {"hash-joint": "joint"}}
    a = bank_entry(
        "a", "Bank A", [data.ACCOUNT_A, data.ACCOUNT_JOINT], pem, person_name="Person A", **joint
    )
    b = bank_entry(
        "b", "Bank B", [data.ACCOUNT_B, data.ACCOUNT_JOINT], pem, person_name="Person B", **joint
    )
    a.add_to_hass(hass)
    b.add_to_hass(hass)
    await hass.config_entries.async_setup("entry-a")
    await hass.async_block_till_done(wait_background_tasks=True)

    async def ask(**fields) -> dict:
        return await hass.services.async_call(
            "fibbers_bridge", "bank_transactions", fields, blocking=True, return_response=True
        )

    everything = await ask(limit=100)
    ids = [t["id"] for t in everything["transactions"]]
    assert len(ids) == len(set(ids)) == sum(len(rows) for rows in fake_bank.transactions.values())
    assert [t["amount"] for t in everything["transactions"]].count(-50) == 2
    # A page at a time gives the same list.
    paged: list[str] = []
    more = True
    while more:
        page = await ask(limit=3, **({"before": paged[-1]} if paged else {}))
        paged += [t["id"] for t in page["transactions"]]
        more = page["has_more"]
    assert paged == ids
    for entry in ("entry-a", "entry-b"):
        rows = (await ask(entry_id=entry, limit=100))["transactions"]
        assert sum(t["account"] == "Joint" for t in rows) == len(
            fake_bank.transactions["uid-joint"]
        )


# --- pure ---------------------------------------------------------------------------


def _classified(
    n: int, *, text: str = "x" * 200, shop: str = "y" * 80
) -> list[tuple[str, Classified]]:
    return [
        (
            "hash-a",
            Classified(
                f"hash-a:{i}",
                {"d": f"2026-12-{1 + i % 28:02d}", "a": -1.0 - i, "shop": shop, "text": text},
                "spend",
                "winkelen_en_meer_spul",
            ),
        )
        for i in range(n)
    ]


def test_the_attribute_stays_small() -> None:
    names = tv.names(hh.build([hh.Member("entry-a", "Person A" * 4, (data.ACCOUNT_A,))]))
    rows = tv.items(_classified(60), names, "EUR")
    recent = tv.recent(rows)
    assert len(recent) == 25
    # Every field at its longest. It is unrecorded, so the recorder's 16 KB doesn't count for it.
    assert len(json.dumps({"account_type": "CACC", "recent_transactions": recent})) < 20_000
    assert len(rows[0]["description"]) == 200 and len(recent[0]["description"]) == 100


def test_paging_by_date_id_and_kind() -> None:
    rows = tv.items(_classified(10, text="t"), tv.Names(), "EUR")
    page, more = tv.page(rows, 3)
    assert len(page) == 3 and more
    page, more = tv.page(rows, 50, before=page[-1]["id"])
    assert len(page) == 7 and not more
    assert all(r["date"] < "2026-12-05" for r in tv.page(rows, 50, before="2026-12-05")[0])
    assert tv.select(rows, kind="income") == [] and tv.select(rows, kind="expense") == rows
    with pytest.raises(KeyError):
        tv.page(rows, 50, before="0123456789abcdef")


@pytest.mark.parametrize(
    ("search", "found"),
    [
        ("corner", ["Fresh Corner"]),
        ("GROC", ["Fresh Corner", "Daily Basket"]),
        ("12.34", ["Daily Basket"]),
        ("-€12,34", ["Daily Basket"]),
        ("12.3", ["Daily Basket"]),
        ("12", ["Daily Basket", "Noodle Bar"]),
        ("24", ["Webshop 24"]),
        ("1,960", ["Northwind"]),
        ("1960.00", ["Northwind"]),
        ("nothing", []),
        (" ", ["Fresh Corner", "Daily Basket", "Noodle Bar", "Webshop 24", "Northwind"]),
    ],
)
def test_search_looks_at_shop_category_and_amount(search: str, found: list[str]) -> None:
    rows = [
        {
            "id": shop,
            "kind": "expense",
            "counterparty": shop,
            "category": category,
            "category_label": label,
            "amount": amount,
        }
        for shop, category, label, amount in (
            ("Fresh Corner", "food", "Groceries", -46.18),
            ("Daily Basket", "food", "Groceries", -12.34),
            ("Noodle Bar", "out", "Eating out", -12.0),
            ("Webshop 24", "other", "Other", -112.34),
            ("Northwind", None, None, 1960.0),
        )
    ]
    assert [row["id"] for row in tv.select(rows, search=search)] == found
    both = tv.select(rows, search=search, category="food", ids={"Fresh Corner"})
    assert [row["id"] for row in both] == [shop for shop in found if shop == "Fresh Corner"]


def test_masking() -> None:
    assert (
        tv.mask("Naar NL91 ABNA 0417 1643 00 en NL00TEST0000000001") == "Naar NL..4300 en NL..0001"
    )
    assert tv.mask("Oranje Spaarrekening V 1234567") == "Oranje Spaarrekening V ···· 4567"
    assert tv.mask("Kassabon 2026 12 18 Albert Heijn") == "Kassabon 2026 12 18 Albert Heijn"
    assert tv.savings_name("X11112222") == "Savings X"


async def test_account_names_follow_the_household_options(
    hass: HomeAssistant, pem: str, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    household_mock(hass, {"joint_account_name": "Shared", "savings_account_name": "Pot"})
    a = bank_entry(
        "a",
        "Bank A",
        [data.ACCOUNT_A, data.ACCOUNT_JOINT],
        pem,
        person_name="Person A",
        account_roles={"hash-joint": "joint"},
        income_match="employer a",
    )
    a.add_to_hass(hass)
    await hass.config_entries.async_setup("entry-a")
    await hass.async_block_till_done(wait_background_tasks=True)
    joint = hass.states.get(_entity(hass, "entry-a", "hash-joint")).attributes[
        "recent_transactions"
    ]
    assert {r["account"] for r in joint} == {"Shared"}
    assert {r["transfer_account"] for r in joint} >= {"Pot X", "Pot Z", "Person A"}


def test_parties() -> None:
    """Own accounts by their name, payment requests by the person, shops cleaned."""
    names = tv.Names(by_iban={data.IBAN_JOINT: "Joint"})
    assert tv.parties({"shop": "Joint", "iban": data.IBAN_JOINT, "text": ""}, names) == (
        "Joint",
        None,
    )
    assert tv.parties({"shop": "Alex via Tikkie", "text": "hobby"}, names) == ("Alex", "hobby")
    assert tv.parties({"shop": "SumUp *Example Shop   SOMETOWN NL", "text": ""}, names) == (
        "Example Shop",
        None,
    )
    assert tv.parties({"shop": "", "text": "Example Shop 1234"}, names) == ("Example Shop", None)
    assert tv.parties({"shop": "", "text": ""}, names) == ("?", None)


async def test_a_category_set_by_hand_wins_and_survives_a_resync(
    hass: HomeAssistant, household, hass_ws_client
) -> None:
    entity = _entity(hass, "entry-a", "hash-a")
    cafe = next(
        r
        for r in hass.states.get(entity).attributes["recent_transactions"]
        if r["counterparty"] == "Cafe"
    )
    assert cafe["category_source"] == "rule"
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "fibbers_bridge/set_category", "transaction_id": cafe["id"], "category": "uitjes"}
    )
    reply = await client.receive_json()
    assert reply["success"] and reply["result"] == {"id": cafe["id"], "category": "uitjes"}
    await hass.async_block_till_done(wait_background_tasks=True)
    again = next(
        r
        for r in hass.states.get(entity).attributes["recent_transactions"]
        if r["id"] == cafe["id"]
    )
    assert (again["category"], again["category_source"]) == ("uitjes", "override")
    # Stored: a fresh load of the overrides still has it.
    db = finance(hass).db
    assert list((await db.async_overrides()).values()) == ["uitjes"]
    # Cleared: the rules decide again.
    await hass.services.async_call(
        "fibbers_bridge", "bank_set_category", {"transaction_id": cafe["id"]}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    again = next(
        r
        for r in hass.states.get(entity).attributes["recent_transactions"]
        if r["id"] == cafe["id"]
    )
    assert again["category_source"] == "rule"
    await client.send_json_auto_id(
        {"type": "fibbers_bridge/set_category", "transaction_id": "nope", "category": "uitjes"}
    )
    assert not (await client.receive_json())["success"]
    await client.send_json_auto_id(
        {"type": "fibbers_bridge/set_category", "transaction_id": cafe["id"], "category": "nope"}
    )
    assert not (await client.receive_json())["success"]


async def test_savings_accounts_are_listed_and_renamed(
    hass: HomeAssistant, household, hass_ws_client
) -> None:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "fibbers_bridge/savings_accounts"})
    reply = await client.receive_json()
    assert reply["success"]
    accounts = {a["name"]: a for a in reply["result"]["accounts"]}
    assert {"Savings X", "Savings Y", "Savings Z"} <= set(accounts)
    x = accounts["Savings X"]
    assert (x["number"], x["linked"], x["renamed"]) == ("X ···· 2222", False, False)
    assert X not in json.dumps(reply["result"])  # never the full number

    await client.send_json_auto_id(
        {"type": "fibbers_bridge/rename_savings_account", "account": x["id"], "name": "Holiday"}
    )
    assert (await client.receive_json())["result"] == {"account": x["id"], "name": "Holiday"}
    await hass.async_block_till_done(wait_background_tasks=True)
    joint = hass.states.get(_entity(hass, "entry-a", "hash-joint")).attributes[
        "recent_transactions"
    ]
    assert "Holiday" in {r["transfer_account"] for r in joint}
    await client.send_json_auto_id(
        {"type": "fibbers_bridge/rename_savings_account", "account": x["id"]}
    )
    assert (await client.receive_json())["result"]["name"] is None
    await client.send_json_auto_id(
        {"type": "fibbers_bridge/rename_savings_account", "account": "nope", "name": "x"}
    )
    assert not (await client.receive_json())["success"]
