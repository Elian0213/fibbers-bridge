"""Income per person: matching, the next payday and amount, the household period."""

from __future__ import annotations

from datetime import date

from custom_components.fibbers_bridge.finance import income as inc
from custom_components.fibbers_bridge.finance.payday import PaydayRule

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
    paid = inc.expected(RULE_A, txs("uid-a"), data.TODAY)
    assert (len(paid.starts), paid.last_amount) == (4, 3000)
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


def _salary(day: str, shop: str) -> dict:
    return {"d": day, "a": 2000.0, "shop": shop, "text": "Salary"}


def test_a_payment_two_rules_match_belongs_to_one() -> None:
    first, second = inc.IncomeRule("Person A", ("salary",)), inc.IncomeRule("Person B", ("salary",))
    joint = {
        "joint:1": _salary("2026-11-25", "Employer B"),
        "joint:2": _salary("2026-12-24", "Employer B"),
    }
    own = {"a:1": _salary("2026-11-20", "Employer A")}
    # Equal keywords: the person without a salary of their own, else the first.
    assert inc.assign([(first, {**own, **joint}), (second, joint)]) == [own, joint]
    assert inc.assign([(first, joint), (second, joint)]) == [joint, {}]
    # The longest keyword wins, whoever comes first and whatever they have.
    named = inc.IncomeRule("Person B", ("salary", "employer b"))
    other = {"b:1": _salary("2026-12-01", "Employer C")}
    assert inc.assign([(first, joint), (named, {**other, **joint})]) == [{}, {**other, **joint}]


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


def _paid(day: str, amount: float, text: str, shop: str = "Belastingdienst") -> dict:
    return {"d": day, "a": amount, "shop": shop, "text": text}


ZORG = [
    _paid(d, 123.0, "Zorgtoeslag 2026 Toeslagen")
    for d in ("2026-09-18", "2026-10-20", "2026-11-19", "2026-12-18")
]


def test_monthly_belastingdienst_payments_are_allowances() -> None:
    found = inc.detect_allowances([("Joint", tx) for tx in ZORG], data.TODAY, holiday)
    assert len(found) == 1
    zorg = found[0]
    assert (zorg.person, zorg.kind, zorg.name) == ("Joint", "allowance", "zorgtoeslag")
    assert (zorg.last_date, zorg.last_amount, zorg.amount) == (date(2026, 12, 18), 123, 123)
    # The median day is the 18th or 19th; 18 January 2027 is a Monday.
    assert zorg.next_date == date(2027, 1, 18) and not zorg.late
    assert zorg.as_dict() == {
        "person": "Joint",
        "kind": "allowance",
        "last_date": "2026-12-18",
        "last_amount": 123.0,
        "next_date": "2027-01-18",
        "amount": 123.0,
        "expected": True,
        "late": False,
        "name": "zorgtoeslag",
    }
    late = inc.detect_allowances([("Joint", tx) for tx in ZORG], date(2027, 1, 22), holiday)
    assert late[0].late


def test_one_offs_stopped_and_other_money_are_not_allowances() -> None:
    refund = [("Joint", _paid("2026-06-02", 870.0, "Teruggaaf inkomstenbelasting 2025"))]
    stopped = [
        ("Joint", _paid(d, 300.0, "Huurtoeslag"))
        for d in ("2026-07-20", "2026-08-20", "2026-09-18")
    ]
    stranger = [
        ("Joint", _paid(d, 50.0, "Gift", shop="Grandma")) for d in ("2026-11-20", "2026-12-18")
    ]
    out = [("Joint", _paid("2026-11-20", -40.0, "Aanslag"))]
    assert inc.detect_allowances(refund + stopped + stranger + out, data.TODAY) == []


def test_each_owner_and_kind_is_its_own_allowance() -> None:
    huur = [_paid(d, 310.0, "Huurtoeslag 2026") for d in ("2026-11-19", "2026-12-18")]
    received = [("Joint", tx) for tx in ZORG + huur] + [("Person B", tx) for tx in ZORG[-2:]]
    found = inc.detect_allowances(received, data.TODAY, holiday)
    assert [(i.person, i.name, i.amount) for i in found] == [
        ("Joint", "huurtoeslag", 310),
        ("Joint", "zorgtoeslag", 123),
        ("Person B", "zorgtoeslag", 123),
    ]


def test_only_the_regular_salary_opens_a_period() -> None:
    """A bonus three weeks after payday, an advance and holiday pay stay income
    inside the period; the salary a few days after a bonus still starts it."""
    paid = [
        (date(2026, 9, 25), 3000.0),
        (date(2026, 10, 9), 150.0),  # an advance
        (date(2026, 10, 23), 3000.0),
        (date(2026, 11, 13), 2500.0),  # a bonus, 21 days later
        (date(2026, 11, 25), 3000.0),
        (date(2026, 12, 18), 3000.0),  # December, paid early
    ]
    txs = [
        {"d": day.isoformat(), "a": amount, "shop": "Employer A", "text": "Salary"}
        for day, amount in paid
    ]
    found = inc.expected(RULE_A, txs, date(2026, 12, 20), holiday)
    assert found is not None
    assert list(found.starts) == [
        date(2026, 9, 25),
        date(2026, 10, 23),
        date(2026, 11, 25),
        date(2026, 12, 18),
    ]


def test_a_bonus_doesnt_split_the_household_period() -> None:
    txs = [
        {"d": "2026-11-25", "a": 3000.0, "shop": "Employer A", "text": "Salary"},
        {"d": "2026-12-15", "a": 2900.0, "shop": "Employer A", "text": "Salary bonus"},
        {"d": "2026-12-18", "a": 3000.0, "shop": "Employer A", "text": "Salary"},
    ]
    found = inc.expected(RULE_A, txs, date(2026, 12, 20), holiday)
    assert found is not None
    assert found.starts == (date(2026, 11, 25), date(2026, 12, 18))
    assert inc.household_period(date(2026, 12, 20), found).start == date(2026, 12, 18)


RAISED = [*ZORG[:3], _paid("2026-12-18", 150.0, "Zorgtoeslag januari 2027 Toeslagen")]


def _zorgtoeslag(paid: list[dict], **amounts: str) -> inc.Income:
    found = inc.detect_allowances([("Joint", tx) for tx in paid], data.TODAY, holiday, amounts)
    assert [i.name for i in found] == ["zorgtoeslag"]
    return found[0]


def test_an_allowance_follows_its_last_payment_or_the_median() -> None:
    assert _zorgtoeslag(RAISED).amount == 150
    assert _zorgtoeslag(RAISED, Joint="last").amount == 150
    assert _zorgtoeslag(RAISED, Joint="median").amount == 123


def test_a_back_payment_isnt_the_new_monthly_amount() -> None:
    # Instead of December's payment: the old amount stays, December counts as paid.
    instead = _zorgtoeslag([*ZORG[:3], _paid("2026-12-18", 500.0, "Zorgtoeslag nabetaling 2025")])
    assert (instead.amount, instead.last_amount) == (123, 500)
    assert instead.next_date == date(2027, 1, 18) and not instead.late
    # Next to it, some days apart or on the same day.
    for day in ("2026-12-11", "2026-12-18"):
        extra = _zorgtoeslag(
            [*RAISED, _paid(day, 500.0, "Zorgtoeslag definitieve berekening 2025")]
        )
        assert (extra.last_date, extra.amount) == (date(2026, 12, 18), 150)
    only = [_paid(d, 500.0, "Nabetaling toeslagen") for d in ("2026-11-19", "2026-12-18")]
    assert inc.detect_allowances([("Joint", tx) for tx in only], data.TODAY) == []


def test_a_back_payment_on_a_configured_allowance() -> None:
    paid = [
        {"d": d, "a": a, "shop": "Allowance office", "text": text}
        for d, a, text in (
            ("2026-10-15", 300, "Allowance"),
            ("2026-11-16", 300, "Allowance"),
            ("2026-12-15", 900, "Allowance, nabetaling"),
        )
    ]
    found = inc.expected(ALLOWANCE, paid, data.TODAY)
    assert (found.last_date, found.last_amount, found.amount) == (date(2026, 12, 15), 900, 300)
    assert found.next_date == date(2027, 1, 15)


# --- a payday nobody moves ------------------------------------------------------------

AUTO = PaydayRule(day=21, shift="auto")


def _paid_on(*days: str, shop: str = "Employer A") -> list[dict]:
    return [_salary(day, shop) for day in days]


def _next(rule: PaydayRule, paid: list[dict], today: date = date(2027, 1, 25)) -> date:
    """21 February 2027 is a Sunday."""
    found = inc.expected(inc.IncomeRule("Person A", ("salary",), rule), paid, today, holiday)
    assert found is not None
    return found.next_date


def test_a_salary_that_came_in_a_weekend_isnt_moved() -> None:
    assert _next(AUTO, _paid_on("2026-11-20", "2026-12-21", "2027-01-21")) == date(2027, 2, 19)
    assert _next(AUTO, _paid_on("2026-11-21", "2026-12-21", "2027-01-21")) == date(2027, 2, 21)


def test_nor_one_that_came_on_a_holiday() -> None:
    paid = _paid_on("2026-11-25", "2026-12-25", "2027-01-25")
    assert _next(PaydayRule(day=28, shift="auto"), paid) == date(2027, 2, 28)
    assert (
        inc.expected(
            inc.IncomeRule("Person A", ("salary",), AUTO), paid, date(2027, 1, 26)
        ).payday.shift
        == "previous"
    )


def test_only_the_last_six_of_the_same_employer_say_so() -> None:
    months = ("2026-08-21", "2026-09-21", "2026-10-21", "2026-11-20", "2026-12-21", "2027-01-21")
    assert _next(AUTO, _paid_on("2026-06-21", *months)) == date(2027, 2, 19)
    assert _next(
        AUTO, [*_paid_on("2026-11-21", shop="Employer B"), *_paid_on("2026-12-21", "2027-01-21")]
    ) == date(2027, 2, 19)


def test_a_payday_chosen_by_hand_wins() -> None:
    paid = _paid_on("2026-11-21", "2026-12-21", "2027-01-21")
    assert _next(PaydayRule(day=21, shift="previous"), paid) == date(2027, 2, 19)
    assert _next(PaydayRule(day=21, shift="next"), paid) == date(2027, 2, 22)


def test_a_bonus_in_a_weekend_says_nothing_about_payday() -> None:
    bonus = {**_salary("2027-01-23", "Employer A"), "a": 300.0}
    assert _next(AUTO, [*_paid_on("2026-11-20", "2026-12-21", "2027-01-21"), bonus]) == date(
        2027, 2, 19
    )


def test_every_income_knows_its_own_payments() -> None:
    salary = {
        f"a{n}": {"d": day, "a": 3000.0, "shop": "Employer A", "text": "Salary"}
        for n, day in enumerate(("2026-11-25", "2026-12-18"))
    }
    other = [("Joint", f"z{n}", tx) for n, tx in enumerate(ZORG)]
    stranger = ("Joint", "s", {"d": "2026-12-01", "a": 25.0, "shop": "Alex", "text": ""})
    found = inc.find([(RULE_A, salary), (RULE_B, {})], [*other, stranger], data.TODAY, holiday)
    assert {(i.person, i.kind): i.keys for i in found if i.keys} == {
        ("Person A", "salary"): {"a0", "a1"},
        ("Joint", "allowance"): {key for _, key, _ in other},
    }


def test_the_periods_go_by_the_salary_or_else_by_the_day_number() -> None:
    today = date(2026, 12, 20)
    days = ("2026-11-25", "2026-12-18")
    paid = [{"d": d, "a": 3000.0, "shop": "Employer A", "text": "Salary"} for d in days]
    main = inc.expected(RULE_A, paid, today, holiday)
    period = inc.household_period(today, main)
    assert inc.household_bounds(period, main, today, 25, 6) == [
        (date(2026, 11, 25), date(2026, 12, 17)),
        (date(2026, 12, 18), today),
    ]
    period = inc.household_period(today, None, 25)
    assert inc.household_bounds(period, None, today, 25, 2) == [
        (date(2026, 10, 25), date(2026, 11, 24)),
        (date(2026, 11, 25), today),
    ]
