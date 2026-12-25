"""The bank query engine (made-up transactions)."""

from __future__ import annotations

from datetime import date

import pytest

from custom_components.fibbers_bridge.finance import query as q
from custom_components.fibbers_bridge.finance.classify import Classified
from custom_components.fibbers_bridge.finance.merchants import parse_brands

TODAY = date(2026, 12, 20)  # a Sunday
PERIODS = [
    (date(2026, 10, 23), date(2026, 11, 24)),
    (date(2026, 11, 25), date(2026, 12, 17)),
    (date(2026, 12, 18), TODAY),
]
ACCOUNTS = {
    "acc-a": q.Account("acc-a", "Betaalrekening ···4567", uid="uid-a", iban="NL00BANK0000004567"),
    "acc-b": q.Account("acc-b", "Gezamenlijk ···9876", uid="uid-b", iban="NL00BANK0000009876"),
}
RULES = q.QueryRules(today=TODAY, accounts=ACCOUNTS)


def tx(
    day: str,
    amount: float,
    shop: str,
    kind: str = "spend",
    category: str | None = "boodschappen",
    account: str = "acc-a",
    text: str = "",
) -> tuple[str, Classified]:
    key = f"{account}:{day}:{shop}:{amount}"
    return account, Classified(
        key, {"d": day, "a": amount, "shop": shop, "text": text}, kind, category
    )


TXS = [
    tx("2026-10-23", 3_000, "Werkgever BV", "salary", None),
    tx("2026-11-02", -40, "Jumbo 12"),
    tx("2026-11-20", -25.5, "Albert Heijn 1234"),
    tx("2026-11-25", 3_100, "Werkgever BV", "salary", None),
    tx("2026-12-01", -500, "J. Voorbeeld", "savings", None, text="Naar spaarrekening"),
    tx("2026-12-14", -12.5, "BCK*Albert Heijn 1234", account="acc-b"),
    tx("2026-12-18", 3_200, "Werkgever BV", "salary", None),
    tx("2026-12-18", -50, "Albert Heijn 1234"),
    tx("2026-12-19", -30, "Lidl 0042"),
    tx("2026-12-19", -600, "Verhuurder", category="wonen", text="Huur januari"),
    tx("2026-12-19", 10, "Lidl 0042", "refund"),
    tx("2026-12-20", -100, "Jumbo 77", account="acc-b"),
    tx("2026-12-20", -15, "Pizzeria Roma", category="eten_buiten"),
    tx("2026-12-20", 40, "Marktplaats", "extra_income", None),
    tx("2026-12-20", -200, "Eigen rekening", "own", None),
]


def run(**spec) -> dict:
    return q.run(TXS, spec, PERIODS, RULES)


def keys(result: dict) -> list:
    return [tuple(row["key"].values()) for row in result["rows"]]


def test_default_is_this_periods_spending_with_refunds_subtracted() -> None:
    result = run()
    assert result["range"] == {"start": "2026-12-18", "end": "2026-12-20"}
    assert result["total"] == 50 + 30 + 600 - 10 + 100 + 15
    assert result["count"] == 6
    assert result["rows"] == [{"key": {}, "total": 785, "count": 6}]


def test_nothing_found() -> None:
    result = run(range={"start": "2025-01-01", "end": "2025-01-31"})
    assert (result["total"], result["count"], result["rows"]) == (0, 0, [])


@pytest.mark.parametrize(
    ("spec", "start", "end"),
    [
        ({"period": 0}, "2026-12-18", "2026-12-20"),
        ({"period": -1}, "2026-11-25", "2026-12-17"),
        ({"period": -2}, "2026-10-23", "2026-11-24"),
        ({"days": 7}, "2026-12-14", "2026-12-20"),
        ({"days": 1}, "2026-12-20", "2026-12-20"),
        ({"months": 1}, "2026-12-01", "2026-12-20"),
        ({"months": 13}, "2025-12-01", "2026-12-20"),
        ({"start": "2026-12-01"}, "2026-12-01", "2026-12-20"),
        ({"start": date(2026, 11, 1), "end": date(2026, 11, 30)}, "2026-11-01", "2026-11-30"),
    ],
)
def test_ranges(spec: dict, start: str, end: str) -> None:
    assert run(range=spec)["range"] == {"start": start, "end": end}


def test_range_errors() -> None:
    with pytest.raises(q.QueryError, match="3 period"):
        run(range={"period": -3})
    with pytest.raises(q.QueryError):
        run(range={"period": 1})
    with pytest.raises(q.QueryError, match="before it starts"):
        run(range={"start": "2026-12-10", "end": "2026-12-01"})
    with pytest.raises(q.QueryError):
        q.run(TXS, {}, [], RULES)


def test_range_bounds_are_inclusive() -> None:
    result = run(range={"start": "2026-12-14", "end": "2026-12-18"})
    assert result["total"] == 12.5 + 50 and result["count"] == 2


def test_kinds_and_signs() -> None:
    income = run(range={"period": 0}, kinds=["salary", "extra_income"], group_by=["kind"])
    assert keys(income) == [("salary",), ("extra_income",)]
    assert [r["total"] for r in income["rows"]] == [3_200, 40]
    moves = run(range={"days": 30}, kinds=["own", "savings"], group_by=["kind"])
    # Own transfers and savings keep the booked sign: money out is negative.
    assert {r["key"]["kind"]: r["total"] for r in moves["rows"]} == {"own": -200, "savings": -500}
    refunds = run(kinds=["refund"])
    assert refunds["total"] == -10


def test_category_filters() -> None:
    assert run(categories=["wonen"])["total"] == 600
    assert run(exclude_categories=["wonen", "eten_buiten"])["total"] == 50 + 30 - 10 + 100


def test_accounts_by_key_uid_and_iban_tail() -> None:
    for wanted in ("acc-b", "uid-b", "9876", "nl00 bank 0000 0098 76"):
        assert run(accounts=[wanted])["total"] == 100, wanted
    assert run(accounts=["987"])["count"] == 0  # under 4 characters is no IBAN tail
    assert run(accounts=["acc-a", "acc-b"])["count"] == 6


def test_search_is_case_insensitive_over_name_and_description() -> None:
    assert run(search="LIDL")["total"] == 20
    assert run(search="huur")["total"] == 600
    assert run(search="  ")["count"] == 6


def test_group_by_time() -> None:
    days = run(group_by=["day"], order="key")
    assert days["rows"] == [
        {"key": {"day": "2026-12-18"}, "total": 50, "count": 1},
        {"key": {"day": "2026-12-19"}, "total": 620, "count": 3},
        {"key": {"day": "2026-12-20"}, "total": 115, "count": 2},
    ]
    weeks = run(range={"days": 31}, group_by=["week"], order="key")
    assert keys(weeks) == [("2026-11-16",), ("2026-12-14",)]
    months = run(range={"months": 3}, group_by=["month"], order="key")
    assert [(r["key"]["month"], r["total"]) for r in months["rows"]] == [
        ("2026-11", 65.5),
        ("2026-12", 797.5),
    ]


def test_group_by_period() -> None:
    result = run(range={"start": "2026-10-01"}, group_by=["period"], order="key")
    assert [(r["key"]["period"], r["total"]) for r in result["rows"]] == [
        ("2026-10-23", 65.5),
        ("2026-11-25", 12.5),
        ("2026-12-18", 785),
    ]
    # Before the first known period there is no period key.
    early = q.run(
        [tx("2026-09-01", -5, "Lidl")],
        {"range": {"start": "2026-09-01"}, "group_by": ["period"]},
        PERIODS,
        RULES,
    )
    assert early["rows"][0]["key"] == {"period": None}


def test_group_by_names_and_kinds() -> None:
    shops = run(range={"days": 7}, group_by=["shop"])
    assert keys(shops)[:3] == [("Verhuurder",), ("Jumbo",), ("Albert Heijn",)]
    stores = run(range={"days": 7}, categories=["boodschappen"], group_by=["store"])
    assert [(r["key"]["store"], r["total"], r["count"]) for r in stores["rows"]] == [
        ("Jumbo", 100, 1),
        ("Albert Heijn", 62.5, 2),
        ("Lidl", 20, 2),
    ]
    accounts = run(group_by=["account"])
    assert keys(accounts) == [("Betaalrekening ···4567",), ("Gezamenlijk ···9876",)]
    categories = run(group_by=["category"])
    assert keys(categories) == [("wonen",), ("boodschappen",), ("eten_buiten",)]
    kinds = run(group_by=["kind"])
    assert {r["key"]["kind"]: r["total"] for r in kinds["rows"]} == {"spend": 795, "refund": -10}


def test_two_dimensions() -> None:
    result = run(range={"days": 7}, group_by=["day", "category"], order="key")
    assert result["rows"][0] == {
        "key": {"day": "2026-12-14", "category": "boodschappen"},
        "total": 12.5,
        "count": 1,
    }
    assert ("2026-12-19", "wonen") in keys(result)


def test_custom_brands() -> None:
    rules = q.QueryRules(today=TODAY, brands=parse_brands("lidl: Discounter"))
    result = q.run(TXS, {"group_by": ["store"], "search": "lidl"}, PERIODS, rules)
    assert keys(result) == [("Discounter",)]


def test_unknown_account_is_its_key() -> None:
    rules = q.QueryRules(today=TODAY)
    result = q.run(TXS, {"group_by": ["account"], "accounts": ["acc-b"]}, PERIODS, rules)
    assert keys(result) == [("acc-b",)]


def test_order_and_limit() -> None:
    by_total = run(range={"days": 7}, group_by=["shop"], limit=2)
    assert keys(by_total) == [("Verhuurder",), ("Jumbo",)]
    # The totals cover everything that matched, not just the rows returned.
    assert by_total["count"] == 7 and by_total["total"] == 797.5
    by_key = run(range={"days": 7}, group_by=["shop"], order="key", limit=2)
    assert keys(by_key) == [("Albert Heijn",), ("Jumbo",)]


def test_ties_keep_key_order() -> None:
    same = [tx("2026-12-20", -5, "Bakker B"), tx("2026-12-20", -5, "Bakker A")]
    result = q.run(same, {"group_by": ["shop"]}, PERIODS, RULES)
    assert keys(result) == [("Bakker A",), ("Bakker B",)]


@pytest.mark.parametrize("group_by", [["day", "shop", "kind"], ["day", "day"]])
def test_group_by_limits(group_by: list) -> None:
    with pytest.raises(q.QueryError, match="group_by"):
        run(group_by=group_by)


def test_month_basis_due_groups_fixed_costs_by_the_month_they_were_for() -> None:
    pairs = [
        (
            "a",
            Classified(
                "a:oct",
                {"d": "2026-09-30", "a": -10.0, "shop": "Example Shop"},
                "spend",
                "vaste_lasten",
            ),
        ),
        (
            "a",
            Classified(
                "a:nov",
                {"d": "2026-11-02", "a": -10.0, "shop": "Example Shop"},
                "spend",
                "vaste_lasten",
            ),
        ),
        (
            "a",
            Classified(
                "a:x", {"d": "2026-11-05", "a": -5.0, "shop": "Example Shop"}, "spend", "hobby"
            ),
        ),
    ]
    rules = q.QueryRules(date(2026, 12, 20), due_months={"a:oct": "2026-10", "a:nov": "2026-11"})
    spec = {"range": {"start": "2026-09-01"}, "group_by": ["month"], "order": "key"}
    paid = q.run(pairs, spec, [], rules)
    assert [(r["key"]["month"], r["total"]) for r in paid["rows"]] == [
        ("2026-09", 10),
        ("2026-11", 15),
    ]
    due = q.run(pairs, {**spec, "month_basis": "due"}, [], rules)
    assert [(r["key"]["month"], r["total"]) for r in due["rows"]] == [
        ("2026-10", 10),
        ("2026-11", 15),
    ]


def test_savings_saved_sign_and_filled_months() -> None:
    """Deposits into savings come out positive with `sign: saved`, and months
    without a transfer are there with 0."""
    pairs = [
        (
            "a",
            Classified("a:1", {"d": "2026-09-25", "a": -100.0, "shop": "Savings"}, "savings", None),
        ),
        (
            "a",
            Classified("a:2", {"d": "2026-11-25", "a": -150.0, "shop": "Savings"}, "savings", None),
        ),
        (
            "a",
            Classified("a:3", {"d": "2026-11-28", "a": 20.0, "shop": "Savings"}, "savings", None),
        ),
    ]
    rules = q.QueryRules(date(2026, 12, 20))
    spec = {
        "range": {"start": "2026-09-01"},
        "kinds": ["savings"],
        "group_by": ["month"],
        "order": "key",
    }
    flow = q.run(pairs, spec, [], rules)
    assert [(r["key"]["month"], r["total"]) for r in flow["rows"]] == [
        ("2026-09", -100),
        ("2026-11", -130),
    ]
    saved = q.run(pairs, {**spec, "sign": "saved", "fill": True}, [], rules)
    assert [(r["key"]["month"], r["total"], r["count"]) for r in saved["rows"]] == [
        ("2026-09", 100, 1),
        ("2026-10", 0, 0),
        ("2026-11", 130, 2),
        ("2026-12", 0, 0),
    ]
    assert saved["total"] == 230


def test_fill_with_a_second_dimension_and_periods() -> None:
    pairs = [
        (
            "a",
            Classified(
                "a:1", {"d": "2026-11-26", "a": -10.0, "shop": "Example Shop"}, "spend", "hobby"
            ),
        ),
    ]
    periods = [(date(2026, 10, 23), date(2026, 11, 24)), (date(2026, 11, 25), date(2026, 12, 20))]
    rules = q.QueryRules(date(2026, 12, 20))
    spec = {
        "range": {"start": "2026-10-23"},
        "group_by": ["period", "category"],
        "order": "key",
        "fill": True,
    }
    result = q.run(pairs, spec, periods, rules)
    assert [(r["key"]["period"], r["key"]["category"], r["total"]) for r in result["rows"]] == [
        ("2026-10-23", "hobby", 0),
        ("2026-11-25", "hobby", 10),
    ]
    empty = q.run([], {**spec, "group_by": ["week"]}, periods, rules)
    assert len(empty["rows"]) == 9 and all(r["total"] == 0 for r in empty["rows"])
