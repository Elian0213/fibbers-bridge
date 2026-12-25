"""The history per pay period (made-up numbers)."""

from __future__ import annotations

from datetime import date, timedelta
import random

from custom_components.fibbers_bridge.finance import periods as p
from custom_components.fibbers_bridge.finance.classify import Classified


def item(
    day: str,
    amount: float,
    kind: str = "spend",
    category: str | None = "boodschappen",
    shop: str = "Shop",
) -> Classified:
    return Classified(
        f"k{day}{amount}{shop}", {"d": day, "a": amount, "shop": shop}, kind, category
    )


def test_periods_table_splits_fixed_and_variable() -> None:
    classified = [
        item("2026-10-23", 3_000, "salary", None),
        item("2026-10-24", -900, category="wonen"),
        item("2026-10-30", -310),
        item("2026-11-02", -90, category="eten_buiten"),
        item("2026-11-03", 20, "refund"),
        item("2026-11-25", 3_100, "salary", None),
        item("2026-11-26", -45, category="sparen"),
        item("2026-11-27", -200),
        item("2026-11-28", -500, "savings", None),
        item("2026-12-18", 3_200, "salary", None),
        item("2026-12-19", -60, category="winkelen"),
    ]
    bounds = [
        (date(2026, 10, 23), date(2026, 11, 24)),
        (date(2026, 11, 25), date(2026, 12, 17)),
        (date(2026, 12, 18), date(2026, 12, 20)),
    ]
    flows = [(date(2026, 11, 28), 500.0)]
    rows = p.periods_table(classified, bounds, lambda i: i.category == "wonen", flows)
    first = rows[0]
    assert first["days"] == 33 and first["income"] == 3_000 and first["fixed"] == 900
    assert first["variable"] == 310 + 90 - 20
    assert first["categories"] == {"wonen": 900, "boodschappen": 290, "eten_buiten": 90}
    # The old `sparen` rule category is never spending.
    assert rows[1]["variable"] == 200 and "sparen" not in rows[1]["categories"]
    assert rows[1]["savings_net"] == 500
    assert rows[2] == {
        "start": "2026-12-18",
        "end": "2026-12-20",
        "days": 3,
        "income": 3_200,
        "fixed": 0,
        "variable": 60,
        "per_day": 20,
        "savings_net": 0,
        "categories": {"winkelen": 60},
    }


def test_the_running_period_compares_with_as_many_days_of_the_previous() -> None:
    """Three days in: against the previous period's first three days, not its
    whole 23."""
    classified = [
        item("2026-11-25", -40),
        item("2026-11-27", -30, category="hobby"),
        item("2026-11-28", -100),  # day 4 of the previous period
        item("2026-12-18", -10),
        item("2026-12-20", -15, category="hobby"),
    ]
    bounds = [(date(2026, 11, 25), date(2026, 12, 17)), (date(2026, 12, 18), date(2026, 12, 20))]
    rows = p.periods_table(classified, bounds, lambda i: False, [])
    assert rows[0]["to_date"] == {
        "days": 3,
        "end": "2026-11-27",
        "fixed": 0,
        "variable": 70,
        "total": 70,
        "categories": {"boodschappen": 40, "hobby": 30},
    }
    assert "to_date" not in rows[1]
    found = p.comparison(classified, bounds, lambda i: False)
    assert found is not None and found["days"] == 3
    assert found["current"]["variable"] == 25
    assert found["previous_to_date"]["variable"] == 70
    assert found["previous_full"]["variable"] == 170
    assert found["difference"] == {
        "variable": -45,
        "total": -45,
        "categories": {"boodschappen": -30, "hobby": -15},
    }
    assert p.comparison(classified, bounds[-1:], lambda i: False) is None


# Four periods of 30 days; the fifth is running.
FULL = [
    (date(2026, 8, 1) + timedelta(days=30 * n), date(2026, 8, 30) + timedelta(days=30 * n))
    for n in range(4)
]


def _daily(amount: float) -> list[tuple[date, float]]:
    return [(date(2026, 8, 1) + timedelta(days=n), amount) for n in range(120)]


def test_usual_leaves_out_payments_larger_than_a_week() -> None:
    since = date(2026, 8, 1)
    assert p.usual_per_day(_daily(50), FULL, since) == 50
    # 1,200 and 900 more make a week 472.50: both are one-offs, a refund of one too.
    large = [(date(2026, 9, 10), 1200.0), (date(2026, 10, 10), 900.0), (date(2026, 10, 20), -900.0)]
    assert p.usual_per_day(_daily(50) + large[:2], FULL, since) == 50
    assert p.usual_per_day(_daily(50) + large, FULL, since) == 50
    # A normal large shop stays in.
    assert p.usual_per_day([*_daily(50), (date(2026, 9, 10), 240.0)], FULL, since) == 52


def test_usual_needs_two_full_periods_and_looks_at_four() -> None:
    since = date(2026, 8, 1)
    assert p.usual_per_day(_daily(50), FULL[:1], since) is None
    # The history starts in the third period: only the fourth is full.
    assert p.usual_per_day(_daily(50), FULL, date(2026, 10, 2)) is None
    older = (date(2026, 7, 2), date(2026, 7, 31))
    assert p.usual_per_day([*_daily(50), (date(2026, 7, 5), 300.0)], [older, *FULL], older[0]) == 50


def test_what_a_day_spent_leaves_out_fixed_costs_and_a_one_off_is_not_usual() -> None:
    rows = [
        item("2026-12-01", -10.0),
        item("2026-12-01", -5.0, category="eenmalig"),
        item("2026-12-01", 2.0, kind="refund"),
        item("2026-12-02", -700.0, shop="Landlord"),
        item("2026-12-02", -50.0, kind="savings"),
    ]
    paid = [(date.fromisoformat(row.tx["d"]), row) for row in rows]
    spent, ordinary = p.spent_per_day(paid, {rows[3].key})
    assert spent == {date(2026, 12, 1): 13}
    assert ordinary == [(date(2026, 12, 1), 10), (date(2026, 12, 1), -2)]


def test_the_order_of_the_payments_changes_no_amount() -> None:
    """The banks can give them in another order after a start."""
    rnd = random.Random(1)
    whole = [(date(2031, 1, 1), date(2031, 2, 9))]
    for _ in range(40):
        cents = [rnd.randrange(1, 900) for _ in range(60)]
        cents.append((20 - sum(cents)) % 40)  # half a cent on each of the 40 days
        days = [(whole[0][0] + timedelta(days=n % 3)).isoformat() for n in range(61)]
        items = [item(d, -c / 100, shop=f"Shop {n}") for n, (d, c) in enumerate(zip(days, cents))]
        per_day, spent = set(), set()
        for _ in range(40):
            rnd.shuffle(items)
            per_day.add(p.periods_table(items, whole, lambda _: False, [])[0]["per_day"])
            found, _ = p.spent_per_day(((p.made_day(i.tx), i) for i in items), ())
            spent.add(tuple(sorted(found.items())))
        assert (len(per_day), len(spent)) == (1, 1)
