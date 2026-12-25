"""A shop the bank only gives as its payment provider (made-up shops)."""

from __future__ import annotations

from datetime import date

import pytest

from custom_components.fibbers_bridge.finance.classify import (
    Classified,
    category_totals,
    counterparty,
)
from custom_components.fibbers_bridge.finance.merchants import clean_name, merchant, shop_name
from custom_components.fibbers_bridge.finance.questions import shops
from custom_components.fibbers_bridge.finance.rules import Category, Rules
from custom_components.fibbers_bridge.finance.transactions import Names, to_item

CARD = "Pasvolgnr: 001 21-12-2030 14:32 Transactie: AB12C3 Term: CT1234"


@pytest.mark.parametrize(
    ("shop", "text", "name"),
    [
        (
            "C&M",
            "Naam: Example Bakery Omschrijving: 1234 IBAN: NL00TEST0000000009",
            "Example Bakery",
        ),
        ("C&M", "C&M*Example Bakery SOMETOWN  NLD Pasvolgnr: 001", "Example Bakery Sometown"),
        ("C&M", f"{CARD} Example Bakery, SOMETOWN", "Example Bakery"),
        ("C & M *", f"Example Bakery {CARD}", "Example Bakery"),
        ("C&M 1234", "Example Bakery  SOMETOWN", "Example Bakery"),
        ("CCV", f"{CARD} Example Bakery", "Example Bakery"),
        ("C&M", "NL00TEST0000000009 Example Bakery", "Example Bakery"),
        # No name in it: what it starts with, not the prefix.
        ("C&M", "Order 1234 for the garden, thanks", "Order"),
        ("C&M", f"{CARD} Apple Pay", "Apple Pay"),
        # Nothing to go by.
        ("C&M", "", "C&M"),
        ("C&M", CARD, "C&M"),
    ],
)
def test_the_name_behind_a_prefix_alone(shop: str, text: str, name: str) -> None:
    tx = {"d": "2030-12-21", "a": -10.0, "shop": shop, "text": text, "iban": None}
    assert (
        to_item("a", Classified("k", tx, "spend", "overig"), Names(), "EUR")["counterparty"] == name
    )


SHOPS = [
    "C&M Example Bakery", "C&M*Example Bakery", "c&m example", "CCV*Example Bakery", "BCK*Example", "SumUp *Example Shop",
    "Example Shop", "Example C&M", "CMC Example", "Stripe Example", "", "1234", "Alex via Tikkie", "Tikkie",
]  # fmt: skip


@pytest.mark.parametrize("shop", SHOPS)
def test_a_name_with_more_than_the_prefix_stays_as_it_is(shop: str) -> None:
    tx = {
        "d": "2030-12-21",
        "a": -10.0,
        "shop": shop,
        "text": f"Naam: Something Else {CARD}",
        "iban": None,
    }
    assert shop_name(tx) == shop
    assert counterparty(tx) == clean_name(shop).lower()


def test_rules_still_see_what_the_bank_wrote() -> None:
    rules = Rules.build(
        [
            Category("a", "A", keywords=("c&m",)),
            Category("b", "B", keywords=("c&m example bakery",)),
        ]
    )
    text = "Naam: Example Bakery"
    assert rules.categorize({"shop": "C&M", "text": text, "a": -1.0}) == "a"
    assert rules.categorize({"shop": "C&M Example Bakery", "text": text, "a": -1.0}) == "b"


def test_two_shops_behind_one_prefix_are_two_shops() -> None:
    items = [
        Classified(
            str(n),
            {"d": "2030-12-21", "a": -30.0, "shop": "C&M", "text": f"Naam: {name}", "iban": None},
            "spend",
            "overig",
        )
        for n, name in enumerate(("Example Bakery", "Example Garden"))
    ]
    assert {question.name for question in shops(items, date(2030, 12, 1))} == {
        "Example Bakery",
        "Example Garden",
    }
    rows = category_totals(items, ["overig"], date(2030, 12, 1), date(2031, 1, 1))["overig"][
        "transactions"
    ]
    assert [row["shop"] for row in rows] == ["Example Bakery", "Example Garden"]


def test_the_name_is_cleaned_like_any_other() -> None:
    assert (
        merchant(shop_name({"shop": "C&M", "text": "Naam: EXAMPLE BAKERY B.V. Kenmerk: 1234"}))
        == "Example Bakery"
    )
