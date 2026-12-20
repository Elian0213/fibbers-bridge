"""Income per person: matching, the next payday and amount, the household period."""

from __future__ import annotations

from datetime import date

from custom_components.fibbers_bridge import income as inc
from custom_components.fibbers_bridge.payday import PaydayRule

from . import household_data as data

# New Year's Day moves Person B's January salary to the Thursday before.
HOLIDAYS = frozenset({date(2026, 12, 25), date(2026, 12, 26), date(2027, 1, 1)})

RULE_A = inc.IncomeRule(
    "Person A",
    ("employer a",),
    PaydayRule(day=25, shift="previous", december_day=19, december_weekday="friday"),
)
RULE_B = inc.IncomeRule("Person B", ("employer b",), PaydayRule(day=1, shift="previous"))
ALLOWANCE = inc.IncomeRule(
    "Person A", ("allowance",), PaydayRule(day=15, shift="none"), kind="allowance"
)


def holiday(day: date) -> bool:
    return day in HOLIDAYS


def txs(*uids: str) -> list[dict]:
    return [tx for uid in uids for tx in data.rows(uid).values()]


def test_salary_with_weekend_and_december_shifts() -> None:
    a = inc.expected(RULE_A, txs("uid-a"), data.TODAY, holiday)
    assert a is not None
    # 25 October was a Sunday (paid Friday the 23rd); December on the Friday before the 19th.
    assert [d.isoformat() for d in a.starts] == list(data.SALARY_A)
    assert (a.last_date, a.last_amount, a.amount) == (date(2026, 12, 18), 3000, 3000)
    assert a.next_date == date(2027, 1, 25) and not a.late


def test_a_holiday_moves_the_next_salary_back() -> None:
    b = inc.expected(RULE_B, txs("uid-b"), data.TODAY, holiday)
    assert b is not None and b.next_date == date(2026, 12, 31)
    assert inc.expected(RULE_B, txs("uid-b"), data.TODAY).next_date == date(2027, 1, 1)


def test_late_when_the_day_passes_without_it() -> None:
    b = inc.expected(RULE_B, txs("uid-b"), date(2027, 1, 3), holiday)
    assert b.late and b.next_date == date(2026, 12, 31)
    assert inc.arrives(b, date(2027, 1, 3)) == date(2027, 1, 4)


def test_only_matching_incoming_payments_count() -> None:
    # Person A's account also receives savings and Person B's transfer.
    paid = inc.payments(RULE_A, txs("uid-a"))
    assert [amount for _, amount in paid] == [3000] * 4
    assert inc.expected(inc.IncomeRule("Person A", ()), txs("uid-a"), data.TODAY) is None


def test_a_payment_within_the_gap_belongs_to_the_salary() -> None:
    extra = [*txs("uid-a"), {"d": "2026-12-22", "a": 500, "shop": "Employer A", "text": "Bonus"}]
    a = inc.expected(RULE_A, extra, data.TODAY)
    assert a.last_date == date(2026, 12, 18) and a.last_amount == 3000


def test_median_amount() -> None:
    raised = [
        {"d": d, "a": a, "shop": "Employer A", "text": ""}
        for d, a in (("2026-10-23", 2900), ("2026-11-25", 3100), ("2026-12-18", 4000))
    ]
    rule = inc.IncomeRule("Person A", ("employer a",), RULE_A.payday, amount="median")
    assert inc.expected(rule, raised, data.TODAY).amount == 3100
    assert inc.expected(RULE_A, raised, data.TODAY).amount == 4000


def test_allowance_has_its_own_day_without_a_shift() -> None:
    allowance = inc.expected(ALLOWANCE, txs("uid-joint"), data.TODAY)
    assert allowance.kind == "allowance" and allowance.amount == 300
    # 16 November was booked on the Monday, but the rule keeps the 15th.
    assert allowance.next_date == date(2027, 1, 15)


def test_not_seen_yet_predicts_from_today() -> None:
    nothing = inc.expected(RULE_A, [], data.TODAY, holiday)
    assert nothing.starts == () and nothing.amount is None
    assert nothing.next_date == date(2027, 1, 25)


def test_main_earner_and_household_period() -> None:
    a = inc.expected(RULE_A, txs("uid-a"), data.TODAY, holiday)
    b = inc.expected(RULE_B, txs("uid-b"), data.TODAY, holiday)
    allowance = inc.expected(ALLOWANCE, txs("uid-joint"), data.TODAY)
    assert inc.main_earner([b, a, allowance]) is a
    assert inc.main_earner([a, b], chosen="Person B") is b
    assert inc.main_earner([a, b], chosen="Nobody") is a
    assert inc.main_earner([allowance]) is None

    period = inc.household_period(data.TODAY, a)
    assert (period.start, period.next_payday, period.from_salary) == (
        date(2026, 12, 18),
        date(2027, 1, 25),
        True,
    )
    fallback = inc.household_period(data.TODAY, None, 25)
    assert (fallback.start, fallback.next_payday, fallback.from_salary) == (
        date(2026, 11, 25),
        date(2026, 12, 25),
        False,
    )
    upcoming = inc.upcoming([a, b, allowance], data.TODAY, date(2027, 1, 24))
    assert [(i.person, i.kind) for i in upcoming] == [
        ("Person B", "salary"),
        ("Person A", "allowance"),
    ]
    assert a.as_dict()["next_date"] == "2027-01-25"
