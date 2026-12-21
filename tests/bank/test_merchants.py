"""Counterparty names, store brands, times and unlinked savings accounts (made-up data)."""

from __future__ import annotations

import pytest

from custom_components.fibbers_bridge.bank.logic import merchants as m


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("BCK*Bakkerij De Korrel", "Bakkerij De Korrel"),
        ("CCV*Snackbar Hoek", "Snackbar Hoek"),
        ("SumUp *Koffiekar", "Koffiekar"),
        ("Zettle_Bloemenstal", "Bloemenstal"),
        ("Tankstation Weg fil 3615", "Tankstation Weg"),
        ("5061 Nettorama", "Nettorama"),
        ("Cardshop**0000*", "Cardshop"),
        ("J. de Vries via Tikkie", "J. De Vries (betaalverzoek)"),
        ("Sportclub via bunq", "Sportclub (betaalverzoek)"),
        ("Voorbeeld Diensten B.V.", "Voorbeeld Diensten"),
        ("", "?"),
        (None, "?"),
    ],
)
def test_clean_name(raw, clean) -> None:
    assert m.clean_name(raw) == clean


@pytest.mark.parametrize(
    ("raw", "brand"),
    [
        ("ALBERT HEIJN 1234 DORP", "Albert Heijn"),
        ("AH to go 5678", "Albert Heijn"),
        ("Jumbo Stad", "Jumbo"),
        ("PLUS Jansen", "Plus"),
        ("Plusminus Webshop", "Plusminus Webshop"),
        ("Coop Dorp", "Coop"),
        ("Kaufland 0042", "Kaufland"),
        ("BCK*Bakkerij De Korrel", "Bakkerij De Korrel"),
    ],
)
def test_store_brand(raw, brand) -> None:
    assert m.store_brand(raw) == brand


def test_parse_time() -> None:
    text = "Pasvolgnr: 001 20-12-2026 14:32 Transactie: AB12C3 Term: XY0001"
    assert m.parse_time(text) == "14:32"
    assert m.parse_time("Betaald op 01/02/2027 09.05") == "09:05"
    assert m.parse_time("Factuur 20-12-2026 periode 12") is None
    assert m.parse_time("Kenmerk 20-12-2026 25:61") is None
    # A datetime field from the bank wins over the description.
    assert m.parse_time(text, {"transaction_date": "2026-12-20T08:15:00"}) == "08:15"
    assert m.parse_time(None, {"booking_date": "2026-12-20"}) is None


def test_savings_candidates() -> None:
    txs = [
        {"shop": "Oranje Spaarrekening A1234567", "text": ""},
        {"shop": "J. Voorbeeld", "text": "Naar Oranje Spaarrekening A1234567"},
        {"shop": "J. Voorbeeld", "text": "Van Oranje Spaarrekening Z7654321 terugboeking"},
        {"shop": "Albert Heijn", "text": ""},
    ]
    found = m.savings_candidates(txs)
    assert list(found.values()) == [
        "Oranje Spaarrekening A ···· 4567",
        "Oranje Spaarrekening Z ···· 4321",
    ]
    key = m.savings_key("A1234567")
    assert key in found and key.startswith("cp:") and "1234567" not in key
    assert m.savings_number(txs[1]) == "A1234567"
    assert m.savings_number(txs[3]) is None


def test_custom_brands() -> None:
    brands = m.parse_brands("# own list\nbuurtwinkel: Buurtwinkel\n\nmarkt kraam: Markt  # stall\n")
    assert [b for _, b in brands] == ["Buurtwinkel", "Markt"]
    assert m.store_brand("BUURTWINKEL 12 DORP", brands) == "Buurtwinkel"
    assert m.store_brand("Markt   Kraam 7", brands) == "Markt"
    # Whole words: not inside another word, and the defaults are gone.
    assert m.store_brand("Superbuurtwinkels", brands) == "Superbuurtwinkels"
    assert m.store_brand("Jumbo Stad", brands) == "Jumbo Stad"
    assert m.parse_brands("") == ()


@pytest.mark.parametrize("text", ["jumbo", "jumbo:", ": Jumbo", "jumbo Jumbo"])
def test_bad_brand_lines(text: str) -> None:
    with pytest.raises(m.BrandsError, match="line 1"):
        m.parse_brands(text)


def test_custom_savings_pattern() -> None:
    pattern = m.compile_savings_pattern(r"spaardepot\s+(\d{6,})")
    txs = [
        {"shop": "J. Voorbeeld", "text": "Naar SpaarDepot 99887766"},
        {"shop": "Oranje Spaarrekening A1234567", "text": ""},
    ]
    assert m.savings_number(txs[0], pattern) == "99887766"
    assert m.savings_number(txs[1], pattern) is None  # the default pattern isn't used
    assert m.savings_accounts(txs, pattern) == {
        m.savings_key("99887766"): ("Spaardepot", "···· 7766")
    }
    assert list(m.savings_candidates(txs, pattern).values()) == ["Spaardepot ···· 7766"]


def test_savings_pattern_validation() -> None:
    import re

    with pytest.raises(re.error):
        m.compile_savings_pattern("spaar(")
    with pytest.raises(ValueError, match="capture group"):
        m.compile_savings_pattern(r"spaar\d+")


@pytest.mark.parametrize(
    ("raw", "name"),
    [
        ("SumUp *Example Shop      SOMETOWN NL", "Example Shop"),
        ("BCK*Example Shop fil 3615", "Example Shop"),
        ("PAYPAL *EXAMPLESHOP", "Exampleshop"),
        ("Example Shop B.V.", "Example Shop"),
        ("Example Shop,Sometown", "Example Shop"),
        ("Example Shop NLD", "Example Shop"),
        ("Example Shop 18-12-2026", "Example Shop"),
        ("0042 Example Shop", "Example Shop"),
        ("Pay.nl Example Shop", "Example Shop"),
        ("", ""),
    ],
)
def test_merchant(raw, name) -> None:
    assert m.merchant(raw) == name


def test_payment_request() -> None:
    assert m.payment_request("Alex via Tikkie", "hobby") == ("Alex", "hobby")
    assert m.payment_request("Tikkie", "Tikkie ID 000012345678, hobby, Alex, NL..1234") == ("Alex", "hobby")
    assert m.payment_request("Example Shop", "hobby") is None
    assert m.title("A" * 50) == "A" * 39 + "…"
    assert m.title("Example Shop") == "Example Shop"


def test_the_default_pattern_finds_any_own_savings_account() -> None:
    txs = [
        {"shop": "Person A", "text": "Naar Oranje Spaarrekening X11112222"},
        {"shop": "Spaarrekening 33334444", "text": ""},
        {"shop": "Person A", "text": "To savings account Z55556666"},
        {"shop": "Example Shop", "text": "Spaarrekening 2026"},  # too short for a number
    ]
    numbers = m.savings_numbers(txs)
    assert sorted(numbers.values()) == ["33334444", "X11112222", "Z55556666"]
    assert all(key.startswith("cp:") for key in numbers)
