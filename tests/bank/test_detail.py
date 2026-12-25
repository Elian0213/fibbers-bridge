"""What the bank says about a payment, short: `detail` and `method`."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from custom_components.fibbers_bridge.finance.classify import Classified
from custom_components.fibbers_bridge.finance.transactions import Names, to_item

from .past_household import EXAMPLES

NAMES = Names(banks=("Example Bank",))


def item(
    text: str,
    shop: str | None = None,
    *,
    amount: float = -10.0,
    mcc: str | None = None,
    kind: str = "spend",
    names: Names = NAMES,
    day: str = "2031-03-02",
) -> dict[str, Any]:
    # Without a counterparty the start of the text is the shop, as when it's read.
    tx = {"d": day, "a": amount, "shop": shop or text[:60], "text": text, "iban": None, "mcc": mcc}
    return to_item(
        "a", Classified("k", tx, kind, "overig" if kind == "spend" else None), names, "EUR"
    )


def said(text: str, shop: str | None = None, **more: Any) -> tuple[str | None, str | None]:
    found = item(text, shop, **more)
    return found["method"], found["detail"]


@pytest.mark.parametrize(
    "case", EXAMPLES["detail"], ids=lambda case: f"{case.get('title') or case['description'][:22]}"
)
def test_the_examples(case: dict[str, Any]) -> None:
    text, shop = case["description"], case.get("shop") or case.get("title")
    if note := case.get("note"):
        text, shop = note, f"{shop} via bunq"
    found = item(text, shop, mcc=case.get("mcc"))
    assert (found["method"], found["detail"], found["note"]) == (
        case["method"],
        case["detail"],
        case.get("note"),
    )
    if "title" in case:
        assert found["title"] == case["title"]


def test_a_place_shows_when_nothing_says_it_is_a_card_payment() -> None:
    """On purpose: without a shop code nobody can tell a place from something worth reading."""
    assert said("Fresh Corner ELMSIDE", "Fresh Corner") == (None, "ELMSIDE")
    assert said("Fresh Corner ELMSIDE", "Fresh Corner", mcc="5411") == ("card", None)


@pytest.mark.parametrize(
    ("text", "method"),
    [
        ("Fresh Corner ELMSIDE BEL", "card"),
        ("Fresh Corner ELMSIDE 12** 14:32", "card"),
        ("Fresh Corner ELMSIDE Google Pay", "card"),
        ("Naam: Fresh Corner Omschrijving: Google Pay NLD", None),  # a name label: no card payment
        (
            "Naam: Streamly Omschrijving: Films March Machtiging ID: ST550123 Incassant ID: NL00ZZZ550123",
            "debit",
        ),
        ("SEPA Incasso algemeen doorlopend Naam: Streamly Omschrijving: Films March", "debit"),
        ("SEPA Overboeking Naam: Alex Omschrijving: Concert", "transfer"),
        ("Naam: Alex Omschrijving: transfer for the concert", None),  # somebody's own words
        ("", None),
    ],
)
def test_the_method_is_only_what_the_bank_says(text: str, method: str | None) -> None:
    assert said(text, "Fresh Corner")[0] == method


@pytest.mark.parametrize(
    ("text", "detail"),
    [
        ("Name: Alex Description: concert tickets IBAN: NL..0112", "concert tickets"),
        ("Naam: Alex Omschrijving: HN5550123 - concert tickets - 5550123", "concert tickets"),
        ("Naam: Alex Omschrijving: Alex", None),  # the title again
        ("Naam: Alex Omschrijving: 2031", None),
        ("Naam: Alex Omschrijving: 01-04-2031", "01-04-2031"),
        ("Naam: Alex Omschrijving: rent for the bbq", "rent for the bbq"),
        ("Naam: Alex Omschrijving: for the bbq", None),  # no word of four letters
        ("Naam: Alex Omschrijving: Naar Alex", None),  # only a small word left
        ("Naam: Alex Omschrijving: from Alex with", None),
        ("Naam: Alex Omschrijving: voor de boodschappen", "voor de boodschappen"),
        ("Naam: Alex Omschrijving: with thanks", "with thanks"),
        ("Naam: Alex Omschrijving: voor 3 maart", "voor 3 maart"),
        ("Naam: Alex", None),
        ("Naam: Alex IBAN: NL..0112", None),
        (
            "concert tickets 02-03-2031 14:32",
            "concert tickets",
        ),  # when it was made is in `date` and `time`
        ("concert tickets 02-03-2031", "concert tickets"),  # and so is the booking date
        ("Naam: Alex Omschrijving: concert - 1234567890 - tickets", "concert tickets"),
    ],
)
def test_what_is_left_of_the_text(text: str, detail: str | None) -> None:
    assert said(text, "Alex") == (None, detail)


def test_a_long_text_is_cut_at_a_word() -> None:
    found = said("Naam: Alex Omschrijving: " + "concert tickets " * 9, "Alex")[1]
    assert found is not None and len(found) <= 80
    assert (
        found
        == "concert tickets concert tickets concert tickets concert tickets concert tickets…"[
            : len(found) - 1
        ]
        + "…"
    )
    assert found[:-1].split()[-1] in ("concert", "tickets")
    assert len(said(f"{'concert ' * 12}", "Alex via bunq")[1] or "") <= 80  # a note too


@pytest.mark.parametrize(
    ("text", "detail"),
    [
        ("Naar Oranje spaarrekening B12345678 Afronding Valutadatum: 01-11-2031", "Afronding"),
        ("Van Oranje spaarrekening S12345678 Valutadatum: 01-11-2031", None),
        ("Naar Oranje spaarrekening S12345678 Valutadatum: 01-11-2031", None),
        ("Afronding Oranje spaarrekening B12345678", "Afronding"),  # only a small word goes with it
        ("Naam: Sam Omschrijving: To savings account S12345678 holiday", "holiday"),
    ],
)
def test_the_savings_account_is_on_the_row_already(text: str, detail: str | None) -> None:
    found = item(text, "Sam", kind="savings")
    assert (found["detail"], found["title"]) == (detail, f"Savings {'B' if 'B1' in text else 'S'}")


def test_the_household_names_its_savings_accounts_its_own_way() -> None:
    names = Names(pattern=re.compile(r"\bdeposit (\d{6})\b", re.IGNORECASE))
    assert (
        item("From Deposit 555012 round up", "Sam", kind="savings", names=names)["detail"]
        == "round up"
    )
    assert item("From Deposit 555012", "Sam", kind="savings", names=names)["detail"] is None


@pytest.mark.parametrize(
    ("text", "words"),
    [
        (
            "Naam: Alex via Tikkie Omschrijving: RSM01a18c0a9f2a64a9a6dea70bf06 Snack Fresh NL00TEST0000000009 "
            "IBAN: NL00TEST0000000009 Valutadatum: 30-11-2031",
            "Snack Fresh",
        ),
        (
            "Naam: Alex via Tikkie Omschrijving: 1234567890 0030001234567890 Concert NL00TEST0000000009 "
            "IBAN: NL00TEST0000000009",
            "Concert",
        ),
        ("Naam: Alex via Tikkie Omschrijving: 1234567890 IBAN: NL00TEST0000000009", None),
    ],
)
def test_a_payment_request_with_the_labels_of_the_bank(text: str, words: str | None) -> None:
    found = item(text, "Alex via Tikkie")
    assert (found["method"], found["detail"], found["note"], found["title"]) == (
        "request",
        words,
        words,
        "Alex",
    )


@pytest.mark.parametrize(
    ("text", "detail"),
    [
        (
            "Premie Haven Relatienummer 123456789 Periode 01-01-2031 - 01-02-2031",
            "Premie Haven Periode 01-01-2031 - 01-02-2031",
        ),
        ("Premie Polisnr. HV-5550123 maart", "Premie maart"),
        ("Premie - Factuurnummer: 2031555012 - maart", "Premie maart"),
        ("Klantnummer 5550123 premie maart", "premie maart"),
        ("Premie policy number 5550123", "Premie"),
        (
            "Factuurnummer 1042 premie",
            "Factuurnummer 1042 premie",
        ),  # a short number stays, so its label does
        ("Welkom als klant", "Welkom als klant"),
    ],
)
def test_a_label_goes_with_its_number(text: str, detail: str) -> None:
    assert said(text, "Haven Verzekering") == (None, detail)
    assert said(
        f"Naam: Haven Verzekering Omschrijving: {text} IBAN: NL..0114", "Haven Verzekering"
    ) == (None, detail)


@pytest.mark.parametrize(
    ("text", "detail"),
    [
        (
            "MAAND JAN. NR. VOORSCHOT ZORGTOESLAG 2031 (NAME ) MEER INFO OP WWW.TOESLAGEN.NL",
            "Voorschot zorgtoeslag jan. 2031",
        ),
        (
            "MAAND FEB. NR.5550123T12 VOORSCHOT HUURTOESLAG 2031 (S EXAMPLE ) MEER INFO OP WWW.TOESLAGEN.NL",
            "Voorschot huurtoeslag feb. 2031",
        ),
        (
            "Naam: Belastingdienst Omschrijving: MAAND MEI NR. 5550123456 VOORSCHOT KINDGEBONDEN BUDGET 2031 "
            "(S EXAMPLE) MEER INFO OP WWW.TOESLAGEN.NL IBAN: NL00TEST0000000115",
            "Voorschot kindgebonden budget mei 2031",
        ),
        (
            "Voorschot huur maand jan. 2031",
            "Voorschot huur maand jan. 2031",
        ),  # somebody's own words
    ],
)
def test_an_allowance_of_the_tax_office(text: str, detail: str) -> None:
    found = item(text, "Belastingdienst", amount=87.0, kind="extra_income")
    assert (found["detail"], found["income"]) == (detail, "allowance")


def test_a_period_that_starts_on_the_booking_date_stays_whole() -> None:
    text = "Premie Haven Periode 01-01-2031 - 01-02-2031"
    for day in ("2031-01-01", "2031-02-01"):
        assert said(text, "Haven Verzekering", day=day) == (None, text)
    assert said("Premie 01-01-2031", "Haven Verzekering", day="2031-01-01") == (None, "Premie")


@pytest.mark.parametrize(
    ("text", "shop", "detail"),
    [
        ("Shop", "Shop Payments Europe", None),
        ("payments van SHOP", "Shop Payments Europe", None),
        ("Shop maart", "Shop Payments Europe", "Shop maart"),
        ("Haven 01-01-2031", "Haven Verzekering", "Haven 01-01-2031"),
        ("Alex", "Alex Example via Tikkie", None),  # a request too
    ],
)
def test_words_from_the_title_say_nothing_new(text: str, shop: str, detail: str | None) -> None:
    assert item(f"Naam: {shop} Omschrijving: {text} IBAN: NL..0115", shop)["detail"] == detail


def test_a_payment_request() -> None:
    assert said("noodles, your half", "Alex via Tikkie") == ("request", "noodles, your half")
    assert said("bbq", "Alex via Tikkie") == ("request", "bbq")  # somebody typed it, so it stays
    assert said("", "Alex via Tikkie") == ("request", None)
    assert said("12345", "Alex via Tikkie") == ("request", None)


def test_no_number_gets_out() -> None:
    """Only the result: never the bank's own text, a card or an account number."""
    number, account = "123456******7890", "NL00TEST0000000112"
    for text in (
        f"Fresh Corner ELMSIDE NLD {number}",
        f"Naam: Alex Omschrijving: tickets {account} {number} IBAN: {account}",
    ):
        found = json.dumps(item(text, "Alex"))
        assert number not in found and "7890" not in found and account not in found
    assert said(f"Fresh Corner ELMSIDE {number}", "Fresh Corner")[0] == "card"


@pytest.mark.parametrize(
    ("text", "kind", "income"),
    [
        ("Salary February", "salary", "salary"),
        ("Care allowance", "salary", "allowance"),
        ("Belastingdienst zorgtoeslag", "extra_income", "allowance"),
        ("old bike lamp", "extra_income", "extra"),
        ("old bike lamp", "reimbursement", None),
        ("old bike lamp", "own", None),
    ],
)
def test_which_income(text: str, kind: str, income: str | None) -> None:
    names = Names(allowances=("care allowance",))
    assert item(text, "Somebody", amount=10.0, kind=kind, names=names)["income"] == income
