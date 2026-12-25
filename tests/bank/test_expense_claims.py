"""Expense claims an employer pays back, next to the salary: they are money in, but never
change what a salary usually is, start a pay period or move the next payday."""

from __future__ import annotations

from datetime import date
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.finance import income as inc
from custom_components.fibbers_bridge.finance.classify import Classified, classify
from custom_components.fibbers_bridge.finance.payday import PaydayRule
from custom_components.fibbers_bridge.finance.questions import Awaited, salaries
from custom_components.fibbers_bridge.finance.rules import default_rules
from custom_components.fibbers_bridge.finance.transactions import Names, to_item
from homeassistant.core import HomeAssistant

from . import household_data as data
from .conftest import admin_client, bank_entry, household_mock, setup, ws_call

PAYDAYS = (
    "2031-01-23", "2031-02-25", "2031-03-25", "2031-04-24", "2031-05-22", "2031-06-25",
    "2031-07-24", "2031-08-25", "2031-09-25", "2031-10-24", "2031-11-25", "2031-12-19",
)  # fmt: skip
SALARY = {day: 2700.0 for day in PAYDAYS}
HOLIDAY_PAY = {"2031-06-29": 1450.0}
CLAIMS = {
    "2031-06-04": 20.0, "2031-06-12": 300.0, "2031-07-09": 70.0, "2031-08-07": 50.0,
    "2031-09-15": 170.0, "2031-10-14": 340.0, "2031-10-27": 90.0, "2031-11-19": 690.0,
}  # fmt: skip
JANUARY = {"2032-01-06": 400.0, "2032-01-14": 650.0}
RULE = inc.IncomeRule("Sam", ("employer",), PaydayRule(day=25, shift="previous"))
TODAY = date(2032, 1, 20)


def paid(
    *parts: dict[str, float], shop: str = "Employer A", text: str = ""
) -> list[dict[str, Any]]:
    return [
        {"d": day, "a": amount, "shop": shop, "text": text}
        for part in parts
        for day, amount in part.items()
    ]


def starts(payments: list[dict[str, Any]], today: date = TODAY) -> list[str]:
    found = inc.expected(RULE, payments, today)
    assert found is not None
    return [day.isoformat() for day in found.starts]


@pytest.mark.parametrize("extra", [(), (JANUARY,)], ids=["2031", "with January"])
def test_only_the_salary_starts_a_period(extra: tuple[dict[str, float], ...]) -> None:
    payments = paid(SALARY, HOLIDAY_PAY, CLAIMS, *extra)
    assert starts(payments) == list(PAYDAYS)
    found = inc.expected(RULE, payments, TODAY)
    # The next one follows December's salary, not a claim of January.
    assert (found.last_date, found.last_amount, found.amount) == (date(2031, 12, 19), 2700, 2700)
    assert (found.next_date, found.late) == (date(2032, 1, 23), False)


def test_the_median_amount_is_of_the_salaries() -> None:
    rule = inc.IncomeRule("Sam", ("employer",), RULE.payday, amount="median")
    assert inc.expected(rule, paid(SALARY, HOLIDAY_PAY, CLAIMS, JANUARY), TODAY).amount == 2700


def test_claims_in_every_month_change_nothing() -> None:
    many = {
        f"2031-{month:02d}-{day:02d}": 40.0 + day
        for month in range(1, 13)
        for day in (2, 6, 10, 14, 17)
    }
    assert starts(paid(SALARY, HOLIDAY_PAY, many, JANUARY)) == list(PAYDAYS)


def test_a_claim_on_payday_isnt_salary() -> None:
    claim = {"2031-12-19": 340.0}
    found = inc.expected(RULE, [*paid(SALARY, CLAIMS), *paid(claim)], TODAY)
    assert (found.last_amount, found.amount) == (2700, 2700)
    # A salary that always comes in two parts is both.
    parts = [*paid({day: 2400.0 for day in PAYDAYS}), *paid({day: 300.0 for day in PAYDAYS})]
    assert inc.expected(RULE, parts, TODAY).amount == 2700


@pytest.mark.parametrize(
    ("day", "amount"), [("2031-06-29", 1450.0), ("2031-06-29", 2300.0), ("2031-06-20", 1900.0)]
)
def test_holiday_pay_starts_no_period(day: str, amount: float) -> None:
    assert starts(paid(SALARY, {day: amount}, CLAIMS)) == list(PAYDAYS)


# --- what was right stays right ------------------------------------------------------


def test_a_raise() -> None:
    raised = {**SALARY, **{day: 3100.0 for day in PAYDAYS[6:]}}
    assert starts(paid(raised, CLAIMS)) == list(PAYDAYS)
    assert inc.expected(RULE, paid(raised, CLAIMS), TODAY).amount == 3100
    # Twice the salary for a year doesn't take the periods before it away.
    before = {f"2030-{month:02d}-25": 1400.0 for month in range(1, 13)}
    assert starts(paid(before, SALARY, CLAIMS)) == [*before, *PAYDAYS]


@pytest.mark.parametrize("months", [1, 3])
def test_a_new_employer_with_a_lower_salary(months: int) -> None:
    """From its first salary on, also far below what the other one paid."""
    new = {day: 1500.0 for day in ("2032-01-23", "2032-02-25", "2032-03-25")[:months]}
    payments = [*paid(SALARY, HOLIDAY_PAY, CLAIMS, JANUARY), *paid(new, shop="Employer B")]
    today = date.fromisoformat(max(new))
    assert starts(payments, today) == [*PAYDAYS, *new]
    assert inc.expected(RULE, payments, today).amount == 1500


def test_a_side_job_starts_no_period() -> None:
    side = {day[:8] + "10": 450.0 for day in PAYDAYS}
    payments = [*paid(SALARY, CLAIMS), *paid({**side, "2032-01-10": 450.0}, shop="Employer B")]
    assert starts(payments) == list(PAYDAYS)


def test_claims_from_another_account_of_the_employer() -> None:
    other = [{**tx, "iban": "NL00TEST0000000201"} for tx in paid(CLAIMS, JANUARY)]
    assert starts([*paid(SALARY), *other]) == list(PAYDAYS)
    # Even when the first one ever comes just before the salary.
    first = [{**tx, "iban": "NL00TEST0000000201"} for tx in paid({"2032-01-14": 650.0})]
    assert starts([*paid(SALARY), *first]) == list(PAYDAYS)


def test_two_salaries_in_one_month() -> None:
    twice = {"2031-08-01": 2700.0, "2031-08-29": 2700.0, "2031-10-01": 2700.0, "2031-10-31": 2700.0}
    assert starts(
        paid(twice, {"2031-08-12": 300.0, "2031-09-09": 200.0}), date(2031, 11, 5)
    ) == list(twice)


def test_a_first_month_with_one_payment() -> None:
    assert starts(paid({"2031-01-23": 2700.0}), date(2031, 2, 1)) == ["2031-01-23"]
    # A claim before the first salary is no salary once that is there.
    assert starts(paid({"2031-01-08": 300.0, "2031-01-23": 2700.0}), date(2031, 2, 1)) == [
        "2031-01-23"
    ]
    assert starts(paid({"2031-01-29": 300.0, "2031-02-25": 2700.0}), date(2031, 3, 1)) == [
        "2031-02-25"
    ]


# --- a payment that says it's a claim -------------------------------------------------


def sort(tx: dict[str, Any], **more: Any) -> Classified:
    (found,) = classify(
        {"k": {"iban": None, **tx, **more}},
        rules=default_rules(),
        own_ibans=set(),
        salary_keywords=["employer", "salaris"],
    )
    return found


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("Declaratie maart", "extra"),
        ("DECLARATIES 2031-03", "extra"),
        ("Onkostenvergoeding reiskosten", "extra"),
        ("Expense claim travel", "extra"),
        ("Vakantiegeld 2031", "salary"),
        ("Holiday pay", "salary"),
        ("", "salary"),
        # A salary with a fixed allowance for costs in it is still the salary.
        ("Salaris maart incl. onkostenvergoeding", "salary"),
    ],
)
def test_a_claim_is_extra_income(text: str, shown: str) -> None:
    (tx,) = paid({"2031-03-10": 1900.0}, text=text)
    assert to_item("a", sort(tx), Names(), "EUR")["income"] == shown


def test_what_was_no_salary_stays_what_it_was() -> None:
    """Money in from others is sorted as before, or the totals would change."""
    (tx,) = paid({"2031-03-10": 40.0}, shop="Haven Insurance", text="Declaratie")
    assert sort(tx).kind == "extra_income"
    (back,) = paid({"2031-03-10": 40.0}, shop="Supermarkt", text="Declaratie")
    assert sort(back).kind == "reimbursement"


def test_a_claim_counts_on_the_day_it_did() -> None:
    (tx,) = paid({"2031-03-21": 40.0}, text="Declaratie 20-03-2031 10:00")
    item = to_item("a", inc.when_booked(sort(tx, made="2031-03-20", t="10:00")), Names(), "EUR")
    assert (item["date"], item["income"]) == ("2031-03-21", "extra")


def test_a_claim_as_large_as_a_salary_starts_nothing_and_is_no_question() -> None:
    claim = paid({"2032-01-14": 2600.0}, text="Declaratie verhuizing")
    assert starts([*paid(SALARY), *claim]) == list(PAYDAYS)
    income = inc.expected(RULE, paid(SALARY), date(2032, 1, 25))
    item = Classified("c", {**claim[0], "iban": None, "d": "2032-01-22"}, "extra_income", None)
    assert salaries([Awaited("entry", income, (item,))], set()) == []


def test_a_claim_belongs_to_no_income() -> None:
    received = {
        "s": paid({"2031-12-19": 2700.0})[0],
        "c": paid({"2031-12-22": 90.0}, text="Declaratie")[0],
    }
    assert [set(found) for found in inc.assign([(RULE, received)])] == [{"s"}]


# --- the bank and the household ------------------------------------------------------


@pytest.fixture
async def household(hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory):
    freezer.move_to("2032-01-20T12:00:00-08:00")
    texts = {"2031-10-14": "Declaratie oktober", "2032-01-14": "Expense claim"}
    fake_client.transactions = {
        "uid-a": [
            data.raw(amount, day, "Employer A", text=texts.get(day, ""), ref=f"in-{day}-{amount}")
            for part in (SALARY, HOLIDAY_PAY, CLAIMS, JANUARY)
            for day, amount in part.items()
        ]
        + [data.raw(-100, day, "Supermarkt", ref=f"out-{day}") for day in PAYDAYS]
    }
    fake_client.balances = {"uid-a": data.balances("uid-a")}
    household_mock(hass)
    entry = bank_entry(
        "a",
        "Bank A",
        [data.ACCOUNT_A],
        pem,
        person_name="Sam",
        income_match="employer a",
        payday_day=25,
    )
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "valid_until": "2032-08-01T00:00:00+00:00"}
    )
    await setup(hass, entry)
    return entry


async def test_the_bank_and_the_household_have_the_same_periods(
    hass: HomeAssistant, household
) -> None:
    bank = household.runtime_data.data
    assert (bank.period.start, bank.period.next_payday) == (date(2031, 12, 19), date(2032, 1, 23))
    assert (bank.period_start, bank.periods_seen, bank.employer) == (
        date(2031, 12, 19),
        12,
        "Employer A",
    )


async def test_the_pay_periods_and_the_money_that_came_in(
    hass: HomeAssistant, household, hass_ws_client, hass_admin_user
) -> None:
    client = await admin_client(hass, hass_ws_client, hass_admin_user)

    async def ask(command: str, **fields: Any) -> dict[str, Any]:
        return (await ws_call(client, {"type": f"{DOMAIN}/{command}", **fields}))["result"]

    table = await ask("spending_table", periods=13)
    assert [column["start"] for column in table["columns"]] == list(PAYDAYS)
    # Every claim is in what came in, in the period it was paid.
    everything = {**CLAIMS, **HOLIDAY_PAY, **JANUARY}
    ends = [*PAYDAYS[1:], "2032-01-21"]
    expected = [
        2700 + sum(a for day, a in everything.items() if start <= day < end)
        for start, end in zip(PAYDAYS, ends)
    ]
    assert table["income"]["values"] == expected
    for back, total in enumerate(reversed(expected)):
        assert (await ask("money_flow", flow="in", period=-back))["totals"]["in"] == total
    rows = (await ask("money_flow", flow="in", period=0))["transactions"]
    assert {(row["date"], row["income"]) for row in rows} == {
        ("2032-01-14", "extra"), ("2032-01-06", "salary"), ("2031-12-19", "salary"),
    }  # fmt: skip


async def test_the_calculation_has_a_claim_next_to_the_salary(
    hass: HomeAssistant, household
) -> None:
    lines = hass.states.get("sensor.household_day_budget").attributes["calculation"]["lines"]
    done = {line["key"]: line["done"] for line in lines}
    assert done["other_income"] == 650  # the one that says so
    assert done["salary"] == 2700 + 400
