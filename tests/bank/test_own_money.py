"""Own money that comes in as income, or goes to a wallet as spending: the question
whether that account is one of yours. Every name and account is invented."""

from __future__ import annotations

from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.finance.classify import Classified
from custom_components.fibbers_bridge.finance.merchants import person_key
from custom_components.fibbers_bridge.finance.questions import holders, own_accounts
from custom_components.fibbers_bridge.household.data import finance
from homeassistant.core import HomeAssistant

from . import sample_household as sample
from .conftest import later, setup, subentries
from .household_data import raw

ELSEWHERE = "NL00TEST0000000177"
FULL_NAME = "S. Example-Sample"  # as Sam's bank writes it
WALLET = "Pocketly"


def item(
    key: str, amount: float, shop: str, iban: str | None = None, kind: str = "", **fields: Any
) -> Classified:
    kind = kind or ("spend" if amount < 0 else "extra_income")
    category = "overig" if kind == "spend" else None
    tx = {
        "d": f"2031-02-{int(key[1:]) + 1:02d}",
        "a": amount,
        "shop": shop,
        "text": "",
        "iban": iban,
    }
    return Classified(key, tx, kind, fields.pop("category", category), **fields)


HOLDERS = {person_key(FULL_NAME): "Sam"}


@pytest.mark.parametrize("name", ["S. Example-Sample", "Example Sample S", "HR S EXAMPLE SAMPLE"])
def test_a_name_is_the_same_whoever_writes_it(name: str) -> None:
    assert person_key(name) == person_key(FULL_NAME)


def test_the_names_are_on_the_transfers_between_the_own_accounts() -> None:
    transfers = [
        item("k1", 100, FULL_NAME, "OWN-SAM", "own"),
        item("k2", 100, "S Example-Sample en/of R Specimen", "OWN-JOINT", "own"),
        item("k3", -100, "Me", "OWN-JOINT", "own"),  # typed by whoever paid
        item("k4", 100, "Someone Else", ELSEWHERE),
        item("k5", 100, "Robin", "OWN-SAM", "own"),  # no full name
    ]
    found = holders(transfers, {"OWN-SAM": "Sam", "OWN-JOINT": "Joint"}, ("Robin", "Kim Specimen"))
    assert found == {
        person_key(FULL_NAME): "Sam", person_key("R Specimen"): "Joint", person_key("Kim Specimen"): "Kim Specimen",
    }  # fmt: skip


def test_money_from_a_member_at_another_bank_is_a_question() -> None:
    items = [item("k1", 300, "S Example-Sample", ELSEWHERE), item("k2", -50, "Sam", ELSEWHERE)]
    (question,) = own_accounts(items, set(), HOLDERS)
    assert question.as_dict() == {
        "id": question.id, "kind": "own_account", "name": "Sam", "total": 250, "count": 2,
    }  # fmt: skip
    assert (question.iban, question.title, question.whole_name) == (ELSEWHERE, "Sam", False)
    assert own_accounts(items, {question.id}, HOLDERS) == []
    # Without an account number it's the name.
    (question,) = own_accounts([item("k1", 300, "S Example-Sample")], set(), HOLDERS)
    assert (question.name, question.iban, question.keyword) == (
        "S Example-Sample",
        "",
        "S Example-Sample",
    )
    assert question.whole_name


@pytest.mark.parametrize(
    "one",
    [
        item("k1", 300, "Someone Example", ELSEWHERE),
        item("k1", 300, "Example", ELSEWHERE),
        item("k1", -300, "S Example-Sample", ELSEWHERE),
        item("k1", 300, "S Example-Sample", ELSEWHERE, "salary"),
        item("k1", 300, "S Example-Sample", ELSEWHERE, "own"),
        item(
            "k1", 300, "S Example-Sample", ELSEWHERE, "refund", category="hobby", source="override"
        ),
    ],
    ids=[
        "someone else",
        "half a name",
        "money to them",
        "a salary",
        "own already",
        "category by hand",
    ],
)
def test_what_isnt_asked_about_a_member(one: Classified) -> None:
    assert own_accounts([one], set(), HOLDERS) == []


def _topped_up(times: int, name: str = f"{WALLET}**0042*", **fields: Any) -> list[Classified]:
    return [item(f"k{n}", -25, name, **fields) for n in range(1, times + 1)]


def test_a_wallet_that_gets_money_more_than_five_times_is_a_question() -> None:
    wallets = (f"{WALLET.lower()}*",)
    assert own_accounts(_topped_up(5), set(), wallets=wallets) == []
    (question,) = own_accounts(_topped_up(6), set(), wallets=wallets)
    assert (question.name, question.total, question.keyword, question.whole_name) == (
        WALLET,
        150,
        "pocketly",
        False,
    )
    assert own_accounts(_topped_up(6), {question.id}, wallets=wallets) == []
    assert own_accounts(_topped_up(6, category="hobby"), set(), wallets=wallets) == []
    assert own_accounts(_topped_up(6, "Example Shop"), set(), wallets=wallets) == []
    assert own_accounts(_topped_up(6), set()) == []


# --- in Home Assistant ---------------------------------------------------------------


@pytest.fixture
async def household(
    hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory, monkeypatch
) -> None:
    """Sam moves money to the joint account, gets some from another bank and tops up a wallet."""
    monkeypatch.setattr(
        "custom_components.fibbers_bridge.finance.questions.WALLETS", ("pocketly*",)
    )
    freezer.move_to(sample.NOW)
    found = sample.payments()
    found["uid-sam"].append(raw(-100, "2031-01-22", "Joint", iban=sample.IBANS["joint"]))
    found["uid-joint"].append(raw(100, "2031-01-22", FULL_NAME, iban=sample.IBANS["sam"]))
    found["uid-sam"] += [
        raw(300, day, "S EXAMPLE SAMPLE", iban=ELSEWHERE) for day in ("2031-01-15", "2031-02-25")
    ]
    found["uid-joint"] += [raw(-25, f"2031-02-{day}", f"{WALLET}**0042*") for day in range(10, 17)]
    # Someone's note with the name in it is no payment to them.
    found["uid-robin"].append(
        raw(-12, "2031-02-25", "Example Florist", text="For S Example-Sample")
    )
    fake_client.transactions = found
    fake_client.balances = sample.balances()
    await setup(hass, sample.add_entries(hass, pem))


async def ask(hass: HomeAssistant, action: str, **fields: Any) -> dict[str, Any]:
    result = await hass.services.async_call(
        DOMAIN, action, fields, blocking=True, return_response=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    return result


async def own_questions(hass: HomeAssistant) -> dict[str, dict[str, Any]]:
    found = (await ask(hass, "bank_questions"))["questions"]
    return {question["name"]: question for question in found if question["kind"] == "own_account"}


async def kinds(hass: HomeAssistant, search: str) -> list[str]:
    rows = (await ask(hass, "bank_transactions", start_date="2030-12-01", search=search))[
        "transactions"
    ]
    return [row["kind"] for row in rows]


async def test_yes_makes_all_of_it_transfers(hass: HomeAssistant, household, caplog) -> None:
    found = await own_questions(hass)
    assert {name: (question["total"], question["count"]) for name, question in found.items()} == {
        "S Example Sample": (600, 2), WALLET: (175, 7),
    }  # fmt: skip
    # Not asked twice: the wallet needs no category while it may be an own account.
    asked = (await ask(hass, "bank_questions"))["questions"]
    assert WALLET not in [question["name"] for question in asked if question["kind"] == "category"]
    assert await kinds(hass, "example sample") == ["income", "income"]
    for question in found.values():
        rows = (await ask(hass, "bank_transactions", question=question["id"]))["transactions"]
        assert (len(rows), abs(sum(row["amount"] for row in rows))) == (
            question["count"],
            question["total"],
        )
        await ask(hass, "bank_answer_question", question=question["id"], yes=True)
    assert await own_questions(hass) == {}
    assert await kinds(hass, "example sample") == ["transfer"] * 2
    assert await kinds(hass, WALLET) == ["transfer"] * 7
    assert await kinds(hass, "florist") == ["expense"]
    # Kept as any own account elsewhere: the account under the member's own name.
    kept = {entry.title: dict(entry.data) for entry in subentries(hass, "own_account")}
    assert kept == {"Sam": {"match": [ELSEWHERE]}, WALLET: {"match": ["pocketly"]}}
    entries = [
        str(entry.options) + str(entry.title) for entry in hass.config_entries.async_entries(DOMAIN)
    ]
    states = [state.state for state in hass.states.async_all()]
    assert not any(
        "example sample" in text.lower() or ELSEWHERE in text
        for text in [caplog.text, *entries, *states]
    )
    assert not any(ELSEWHERE in str(state.as_dict()) for state in hass.states.async_all())


async def test_no_is_remembered(
    hass: HomeAssistant, household, freezer: FrozenDateTimeFactory
) -> None:
    for question in (await own_questions(hass)).values():
        await ask(hass, "bank_answer_question", question=question["id"], yes=False)
    await later(hass, freezer, 9)
    assert await own_questions(hass) == {}
    assert finance(hass).home.own_ibans.isdisjoint({ELSEWHERE})
    # Then the wallet is a shop like any other.
    asked = (await ask(hass, "bank_questions"))["questions"]
    assert WALLET in [question["name"] for question in asked if question["kind"] == "category"]


async def test_a_member_without_an_account_number_is_known_by_the_whole_name(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    fake_client.transactions["uid-sam"].append(
        raw(80, "2031-03-02", "S. Example-Sample", ref="no account")
    )
    await later(hass, freezer, 9)
    (question,) = [one for one in (await own_questions(hass)).values() if one["total"] == 80]
    await ask(hass, "bank_answer_question", question=question["id"], yes=True)
    (kept,) = subentries(hass, "own_account")
    assert (kept.title, kept.data["whole_name"]) == ("Sam", True)
    # The florist's note has the name too; the other 600 had it as the sender.
    assert await kinds(hass, "florist") == ["expense"]
    assert await kinds(hass, "example sample") == ["transfer"] * 2
    assert await kinds(hass, "example-sample") == ["transfer"]


async def test_a_members_own_money_is_no_salary(
    hass: HomeAssistant, household, fake_client, freezer: FrozenDateTimeFactory
) -> None:
    robin = [
        tx for tx in fake_client.transactions["uid-robin"] if tx["booking_date"] != "2031-02-28"
    ]
    fake_client.transactions["uid-robin"] = [
        *robin,
        raw(1960, "2031-02-28", "S Example Sample", iban=ELSEWHERE),
    ]
    for tx in list(fake_client.transactions["uid-robin"]):
        assert tx["booking_date"] != "2031-02-28" or "Northwind" not in str(tx)
    await later(hass, freezer, 9)
    kinds_asked = [
        question["kind"] for question in (await ask(hass, "bank_questions"))["questions"]
    ]
    assert "own_account" in kinds_asked and "salary" not in kinds_asked
