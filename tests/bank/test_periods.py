"""The history per pay period (made-up numbers)."""

from __future__ import annotations

from datetime import date

from custom_components.fibbers_bridge.bank.logic import periods as p
from custom_components.fibbers_bridge.bank.logic.classify import Classified


def item(day: str, amount: float, kind: str = "spend", category: str | None = "boodschappen",
         shop: str = "Shop") -> Classified:
    return Classified(f"k{day}{amount}{shop}", {"d": day, "a": amount, "shop": shop}, kind, category)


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
