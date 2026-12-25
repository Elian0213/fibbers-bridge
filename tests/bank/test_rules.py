"""Categories and their keywords, amount rules, the MCC fallback."""

from __future__ import annotations

import pytest

from custom_components.fibbers_bridge.finance.rules import (
    DEFAULT_CATEGORIES,
    DEFAULT_ICONS,
    AmountRule,
    Category,
    Rules,
    default_rules,
    matches_any,
    slug,
    split,
)

DEFAULTS = default_rules()


def _rules(*categories: tuple[str, tuple[str, ...]], amount_rules=()) -> Rules:
    return Rules.build(
        (
            Category(key, key.title(), keywords=words, order=n)
            for n, (key, words) in enumerate(categories)
        ),
        amount_rules,
    )


def _tx(shop: str, amount: float = -10.0, **extra) -> dict:
    return {"shop": shop, "text": "", "a": amount, **extra}


def test_default_categories_have_icons_and_end_with_overig() -> None:
    assert DEFAULTS.keys == list(DEFAULT_CATEGORIES)
    assert DEFAULTS.keys[-1] == "overig"
    assert set(DEFAULT_ICONS) == set(DEFAULT_CATEGORIES)
    assert DEFAULTS.category("boodschappen").icon == "mdi:cart-outline"
    assert DEFAULTS.category("nope") is None


def test_overig_is_always_there() -> None:
    rules = _rules(("hobby", ("example shop",)))
    assert rules.keys == ["hobby", "overig"]
    assert rules.categorize(_tx("Unknown 12345")) == "overig"


def test_order_then_key() -> None:
    rules = Rules.build(
        [Category("b", "B", order=1), Category("a", "A", order=1), Category("c", "C", order=0)]
    )
    assert rules.keys == ["c", "a", "b", "overig"]


def test_keywords_match_whole_words_only() -> None:
    assert DEFAULTS.categorize(_tx("NS GROEP IZ NS REIZIGERS")) == "vervoer"
    # "ns" must not match inside "Hornbach", which is a DIY store.
    assert DEFAULTS.categorize(_tx("Hornbach Bouwmarkt")) == "winkelen"
    assert DEFAULTS.categorize(_tx("bol.com b.v.")) == "winkelen"
    assert DEFAULTS.categorize({"shop": "", "text": "Betaling aan Lidl 0042"}) == "boodschappen"


def test_the_longest_keyword_wins_whatever_the_order() -> None:
    assert DEFAULTS.categorize(_tx("Uber Eats NL")) == "bezorgd"
    assert DEFAULTS.categorize(_tx("Uber BV")) == "vervoer"
    short_first = _rules(("vervoer", ("uber",)), ("bezorgd", ("uber eats",)))
    long_first = _rules(("bezorgd", ("uber eats",)), ("vervoer", ("uber",)))
    for rules in (short_first, long_first):
        assert rules.categorize(_tx("Uber Eats NL")) == "bezorgd"
        assert rules.categorize(_tx("Uber BV")) == "vervoer"


def test_a_star_matches_the_start_of_a_word() -> None:
    assert DEFAULTS.categorize(_tx("JUMBO1234")) == "boodschappen"
    assert DEFAULTS.categorize(_tx("NSDorpstad")) == "vervoer"
    assert DEFAULTS.categorize(_tx("Example Restaurants")) == "eten_buiten"
    rules = _rules(("hobby", ("ab*",)), ("winkelen", ("*",)))
    assert rules.categorize(_tx("Abcdef")) == "hobby"
    assert rules.categorize(_tx("Xab")) == "overig"  # not inside a word; a bare `*` matches nothing


def test_terminal_prefixes_read_as_a_space() -> None:
    assert DEFAULTS.categorize(_tx("BCK*MCDONALDS 0815")) == "eten_buiten"
    assert DEFAULTS.categorize(_tx("McDonalds Centrum")) == "eten_buiten"


def test_ampersand_with_or_without_spaces() -> None:
    for shop in ("H&M 0123", "H & M Centrum", "H &M 0042", "Jack & Jones 0042", "Jack&Jones"):
        assert DEFAULTS.categorize(_tx(shop)) == "kleding", shop


def test_amount_rules_go_first() -> None:
    fuel = AmountRule("hobby", ("example station",), low=40, high=80)
    exact = AmountRule("hobby", ("example shop",), amounts=(12.5, 13.0))
    rules = _rules(("vervoer", ("example station", "example shop")), amount_rules=(fuel, exact))
    assert rules.categorize(_tx("Example Shop", -12.5)) == "hobby"
    assert rules.categorize(_tx("Example Shop", 13.0)) == "hobby"  # either direction
    assert rules.categorize(_tx("Example Shop", -10.0)) == "vervoer"
    assert rules.categorize(_tx("Example Station", -40.0)) == "hobby"  # both ends included
    assert rules.categorize(_tx("Example Station", -80.0)) == "hobby"
    assert rules.categorize(_tx("Example Station", -80.01)) == "vervoer"
    # Neither amounts nor a whole range: never matches.
    assert not AmountRule("hobby", ("example shop",), low=10).matches("example shop", -12.0)


def test_mcc_fallback_then_overig() -> None:
    assert DEFAULTS.categorize(_tx("Small Corner Shop", mcc="5411")) == "boodschappen"
    assert DEFAULTS.categorize(_tx("Small Corner Shop", mcc="9999")) == "overig"
    # A keyword beats the MCC code.
    assert DEFAULTS.categorize(_tx("Kruidvat 1234", mcc="5411")) == "drogist_apotheek"
    # An MCC category the household doesn't have falls back to overig.
    assert _rules(("vaste_lasten", ("kpn",))).categorize(_tx("x", mcc="5411")) == "overig"


@pytest.mark.parametrize(
    ("shop", "category"),
    [
        ("Dienst Uitvoering Onderwijs", "vaste_lasten"),
        ("Het CAK", "vaste_lasten"),
        ("Kaufland 0042", "boodschappen"),
        ("Catering De Hoek", "eten_buiten"),
        ("Intratuin Dorp", "winkelen"),
        ("Thuisbezorgd.nl", "bezorgd"),
        ("Apotheek Example", "drogist_apotheek"),
        ("OVpay Example", "vervoer"),
        ("Alex via Tikkie", "betaalverzoek"),
        ("Kosten betaalrekening", "bankkosten"),
    ],
)
def test_default_keywords(shop: str, category: str) -> None:
    assert DEFAULTS.categorize(_tx(shop)) == category


def test_defaults_name_no_local_shops() -> None:
    words = {w for keywords in DEFAULT_CATEGORIES.values() for w in keywords}
    for local in (
        "waternet",
        "vitens",
        "evides",
        "dunea",
        "ymere",
        "eigen haard",
        "gvb",
        "kosten ing",
    ):
        assert local not in words


def test_matches_any() -> None:
    tx = {"shop": "Example Wallet", "text": "Top up"}
    assert matches_any(tx, ["example wallet"])
    assert matches_any(tx, ["top*"])
    assert not matches_any(tx, ["wall"])
    assert not matches_any(tx, [])


def test_split_and_slug() -> None:
    assert split("Salaris, loon\n Payroll ,,") == ("salaris", "loon", "payroll")
    assert split("") == ()
    assert slug(" Eten & Drinken ") == "eten_drinken"
    assert slug("Hobby") == "hobby"


@pytest.mark.parametrize(
    ("shop", "category"),
    [
        ("Ziggo Services BV", "vaste_lasten"),
        ("Ziggo Dome", "uitjes"),
        ("ZIGGODOME AMSTERDAM", "uitjes"),
        ("Disney Plus", "vaste_lasten"),
        ("Disneyland Paris", "uitjes"),
        ("Disney On Ice", "uitjes"),
        ("Disney Store 0042", "winkelen"),
        ("Gemeente Example", "vaste_lasten"),
        ("Gemeentemuseum", "uitjes"),
        ("Essent Retail Energie", "vaste_lasten"),
        ("Essentials Store", "overig"),
        ("ZARA 0042", "kleding"),
        ("Hotel Zaragoza", "overig"),
    ],
)
def test_a_brand_doesnt_claim_what_only_starts_like_it(shop: str, category: str) -> None:
    assert DEFAULTS.categorize(_tx(shop)) == category
