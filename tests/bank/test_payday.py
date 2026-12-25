"""Pay periods from the salary date and the predicted next payday."""

from __future__ import annotations

from datetime import date

import pytest

from custom_components.fibbers_bridge.finance import payday as pd

# Dutch public holidays that can move a 25th, 2026–2028: Easter Monday, Ascension
# Day, Whit Monday and Christmas. Kept literal so the pure tests need no library.
NL_HOLIDAYS = frozenset(
    {
        date(2026, 4, 6),
        date(2026, 5, 14),
        date(2026, 5, 25),
        date(2027, 3, 29),
        date(2027, 5, 6),
        date(2027, 5, 17),
        date(2028, 4, 17),
        date(2028, 5, 25),
        date(2028, 6, 5),
        *(date(y, 12, d) for y in (2026, 2027, 2028) for d in (25, 26)),
    }
)
# The 25th, the working day before, and December the Friday on or before the 19th.
NL_RULE = pd.PaydayRule(day=25, shift="previous", december_day=19, december_weekday="friday")

# (year, month) → predicted payday under NL_RULE.
EXPECTED = {
    2026: (23, 25, 25, 24, 22, 25, 24, 25, 25, 23, 25, 18),
    2027: (25, 25, 25, 23, 25, 25, 23, 25, 24, 25, 25, 17),
    2028: (25, 25, 24, 25, 24, 23, 25, 25, 25, 25, 24, 15),
}
MONTHS = [(y, m) for y in EXPECTED for m in range(1, 13)]


def nl(day: date) -> bool:
    return day in NL_HOLIDAYS


@pytest.mark.parametrize(
    ("today", "payday", "start", "end"),
    [
        (date(2026, 12, 20), 25, date(2026, 11, 25), date(2026, 12, 25)),
        (date(2026, 12, 25), 25, date(2026, 12, 25), date(2027, 1, 25)),
        (date(2026, 1, 3), 25, date(2025, 12, 25), date(2026, 1, 25)),
        # A payday past the month's end falls on its last day.
        (date(2027, 2, 28), 31, date(2027, 2, 28), date(2027, 3, 31)),
        (date(2027, 2, 27), 31, date(2027, 1, 31), date(2027, 2, 28)),
        (date(2026, 6, 1), 1, date(2026, 6, 1), date(2026, 7, 1)),
    ],
)
def test_day_number_period(today, payday, start, end) -> None:
    assert pd.pay_period(today, payday) == (start, end)


@pytest.mark.parametrize(("year", "month"), MONTHS)
def test_predicted_payday_every_month(year: int, month: int) -> None:
    payday = pd.predicted_payday(year, month, NL_RULE, nl)
    assert payday == date(year, month, EXPECTED[year][month - 1])
    assert pd.is_working_day(payday, nl)


def test_the_holidays_package_gives_the_same_paydays() -> None:
    holidays = pytest.importorskip("holidays")
    calendar = holidays.country_holidays("NL")
    got = {(y, m): pd.predicted_payday(y, m, NL_RULE, calendar.__contains__) for y, m in MONTHS}
    assert got == {(y, m): date(y, m, EXPECTED[y][m - 1]) for y, m in MONTHS}


def test_holidays_move_a_payday_back() -> None:
    # 25 May 2026 is Whit Monday, 25 May 2028 Ascension Day.
    assert pd.predicted_payday(2026, 5, NL_RULE, nl) == date(2026, 5, 22)
    assert pd.predicted_payday(2028, 5, NL_RULE, nl) == date(2028, 5, 24)
    # Without holidays only the weekend counts.
    assert pd.predicted_payday(2026, 5, NL_RULE) == date(2026, 5, 25)


def test_default_rule_has_no_december_exception() -> None:
    # 25 Dec 2026 is a Friday and a holiday: the Thursday before.
    assert pd.predicted_payday(2026, 12, pd.DEFAULT_RULE, nl) == date(2026, 12, 24)
    assert pd.predicted_payday(2026, 11, pd.DEFAULT_RULE, nl) == date(2026, 11, 25)


@pytest.mark.parametrize(
    ("rule", "month", "expected"),
    [
        # 25 Apr 2027 is a Sunday.
        (pd.PaydayRule(shift="previous"), 4, date(2027, 4, 23)),
        (pd.PaydayRule(shift="next"), 4, date(2027, 4, 26)),
        (pd.PaydayRule(shift="none"), 4, date(2027, 4, 25)),
        # Sat 27 Mar 2027, then Sunday and Easter Monday: `next` skips all three.
        (pd.PaydayRule(day=27, shift="next"), 3, date(2027, 3, 30)),
        # Day 31 in a 30-day month is its last day.
        (pd.PaydayRule(day=31), 6, date(2027, 6, 30)),
        (pd.PaydayRule(day=31, shift="none"), 2, date(2027, 2, 28)),
        # Sun 30 May 2027 → Fri 28.
        (pd.PaydayRule(day=30), 5, date(2027, 5, 28)),
    ],
)
def test_shifts(rule: pd.PaydayRule, month: int, expected: date) -> None:
    assert pd.predicted_payday(2027, month, rule, nl) == expected


def test_december_rules() -> None:
    # 19 Dec 2027 is a Sunday.
    assert pd.predicted_payday(2027, 12, pd.PaydayRule(december_day=19), nl) == date(2027, 12, 17)
    assert pd.predicted_payday(2027, 12, pd.PaydayRule(december_day=19, shift="next"), nl) == date(
        2027, 12, 20
    )
    friday = pd.PaydayRule(december_day=21, december_weekday="friday")
    assert pd.predicted_payday(2027, 12, friday, nl) == date(2027, 12, 17)
    # Friday without a December day: the Friday on or before the usual day.
    assert pd.predicted_payday(2028, 12, pd.PaydayRule(december_weekday="friday"), nl) == date(
        2028, 12, 22
    )
    # Other months ignore the December settings.
    assert pd.predicted_payday(2027, 11, friday, nl) == date(2027, 11, 25)


def test_month_past_december_wraps() -> None:
    assert pd.predicted_payday(2026, 13, NL_RULE, nl) == date(2027, 1, 25)


def test_salary_in_december_runs_to_late_january() -> None:
    period = pd.current_period(
        date(2026, 12, 20), [date(2026, 11, 25), date(2026, 12, 18)], rule=NL_RULE, is_holiday=nl
    )
    assert period.start == date(2026, 12, 18)
    assert period.next_payday == date(2027, 1, 25)
    assert period.next_payday.weekday() == 0  # a Monday
    assert period.days() == 38
    assert period.day(date(2026, 12, 20)) == 3
    assert period.days_left(date(2026, 12, 20)) == 36
    assert not period.late and not period.override and period.from_salary


def test_next_payday_follows_the_rule() -> None:
    late_month = pd.PaydayRule(day=28, shift="next")
    period = pd.current_period(date(2027, 3, 1), [date(2027, 2, 26)], rule=late_month)
    assert period.next_payday == date(2027, 3, 29)  # Sun 28 → Mon 29 without holidays
    period = pd.current_period(
        date(2027, 3, 1), [date(2027, 2, 26)], rule=late_month, is_holiday=nl
    )
    assert period.next_payday == date(2027, 3, 30)  # and past Easter Monday


def test_holiday_pay_within_12_days_starts_no_period() -> None:
    salaries = [date(2027, 4, 23), date(2027, 5, 3), date(2027, 5, 25)]
    assert pd.salary_starts(salaries) == [date(2027, 4, 23), date(2027, 5, 25)]
    period = pd.current_period(date(2027, 5, 10), salaries[:2], rule=NL_RULE, is_holiday=nl)
    assert period.start == date(2027, 4, 23)
    assert period.next_payday == date(2027, 5, 25)


def test_override_wins_when_plausible() -> None:
    salaries = [date(2027, 1, 25)]
    today = date(2027, 2, 10)
    period = pd.current_period(today, salaries, override=date(2027, 2, 20))
    assert period.next_payday == date(2027, 2, 20) and period.override
    # Too close to the last salary, or already past: ignored.
    assert pd.current_period(today, salaries, override=date(2027, 2, 1)).override is False
    assert pd.current_period(today, salaries, override=date(2027, 2, 9)).override is False


def test_late_salary_keeps_the_period_open() -> None:
    period = pd.current_period(date(2027, 2, 26), [date(2027, 1, 25)])
    assert period.start == date(2027, 1, 25)
    assert period.next_payday == date(2027, 2, 25)
    assert period.late
    assert period.days_left(date(2027, 2, 26)) == 1


def test_fallback_to_day_number_without_salary() -> None:
    period = pd.current_period(date(2026, 12, 20), [], fallback_day=25)
    assert (period.start, period.next_payday) == (date(2026, 11, 25), date(2026, 12, 25))
    assert not period.from_salary
    # A salary in the future (clock skew) doesn't count either.
    assert not pd.current_period(date(2026, 12, 20), [date(2026, 12, 24)]).from_salary


def test_period_bounds_and_paydays_through() -> None:
    starts = [date(2026, 10, 23), date(2026, 11, 25), date(2026, 12, 18)]
    assert pd.period_bounds(starts, date(2026, 12, 20), keep=2) == [
        (date(2026, 11, 25), date(2026, 12, 17)),
        (date(2026, 12, 18), date(2026, 12, 20)),
    ]
    # A payday on the last day counts.
    assert pd.paydays_through(date(2027, 1, 25), date(2027, 5, 25), NL_RULE, nl) == [
        date(2027, 1, 25),
        date(2027, 2, 25),
        date(2027, 3, 25),
        date(2027, 4, 23),
        date(2027, 5, 25),
    ]
    assert pd.paydays_through(date(2027, 1, 25), date(2027, 1, 24)) == []


def test_day_number_bounds() -> None:
    assert pd.day_number_bounds(date(2026, 12, 20), 25, keep=3) == [
        (date(2026, 9, 25), date(2026, 10, 24)),
        (date(2026, 10, 25), date(2026, 11, 24)),
        (date(2026, 11, 25), date(2026, 12, 20)),
    ]
