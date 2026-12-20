"""Pure bank logic: pay periods, rules, normalising, classifying, totals."""

from __future__ import annotations

from datetime import date

import pytest

from custom_components.fibbers_bridge import banklogic as bl


def raw(
    amount: float,
    day: str = "2026-12-10",
    *,
    out: bool = True,
    name: str = "Albert Heijn 1234",
    text: str = "",
    iban: str | None = None,
    tid: str | None = None,
    status: str = "BOOK",
    mcc: str | None = None,
) -> dict:
    party = {"name": name}
    tx = {
        "transaction_amount": {"currency": "EUR", "amount": f"{amount:.2f}"},
        "credit_debit_indicator": "DBIT" if out else "CRDT",
        "status": status,
        "booking_date": day,
        "remittance_information": [text] if text else [],
        "creditor" if out else "debtor": party,
    }
    if iban:
        tx["creditor_account" if out else "debtor_account"] = {"iban": iban}
    if tid:
        tx["transaction_id"] = tid
    if mcc:
        tx["merchant_category_code"] = mcc
    return tx


# --- pay period ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("today", "payday", "start", "end"),
    [
        (date(2026, 12, 20), 25, date(2026, 11, 25), date(2026, 12, 25)),
        (date(2026, 12, 25), 25, date(2026, 12, 25), date(2027, 1, 25)),
        (date(2026, 1, 3), 25, date(2025, 12, 25), date(2026, 1, 25)),
        # A payday past the month's end falls on its last day (as in Fibbers' period.ts).
        (date(2027, 2, 28), 31, date(2027, 2, 28), date(2027, 3, 31)),
        (date(2027, 2, 27), 31, date(2027, 1, 31), date(2027, 2, 28)),
        (date(2026, 6, 1), 1, date(2026, 6, 1), date(2026, 7, 1)),
    ],
)
def test_pay_period(today, payday, start, end) -> None:
    assert bl.pay_period(today, payday) == (start, end)


# --- rules -----------------------------------------------------------------------


def test_default_rules_parse_and_cover_every_fibbers_category() -> None:
    rules, categories = bl.parse_rules(bl.DEFAULT_RULES)
    assert categories == list(bl.CATEGORIES)
    assert len(rules) > 100


def test_rules_errors_and_comments() -> None:
    rules, categories = bl.parse_rules("# my rules\nHuisdieren: dierenarts, pets place\n\n")
    assert categories == ["huisdieren", "overig"]
    assert [r.keyword for r in rules] == ["dierenarts", "pets place"]
    with pytest.raises(bl.RulesError, match="line 2"):
        bl.parse_rules("boodschappen: lidl\nthis line has no colon")


def test_keywords_match_whole_words_only() -> None:
    rules, cats = bl.parse_rules(bl.DEFAULT_RULES)
    assert bl.categorize({"shop": "NS GROEP IZ NS REIZIGERS"}, rules, cats) == "vervoer"
    # "ns" must not match inside "Hornbach", which is a DIY store.
    assert bl.categorize({"shop": "Hornbach Bouwmarkt"}, rules, cats) == "winkelen"
    assert bl.categorize({"shop": "H&M 0123"}, rules, cats) == "kleding"
    assert bl.categorize({"shop": "bol.com b.v."}, rules, cats) == "winkelen"
    # First line wins: "uber eats" (eten_buiten) is listed before "uber" (vervoer).
    assert bl.categorize({"shop": "Uber Eats NL"}, rules, cats) == "eten_buiten"
    assert bl.categorize({"shop": "Uber BV"}, rules, cats) == "vervoer"


def test_mcc_fallback_then_overig() -> None:
    rules, cats = bl.parse_rules(bl.DEFAULT_RULES)
    assert bl.categorize({"shop": "Small Corner Shop", "mcc": "5411"}, rules, cats) == "boodschappen"
    assert bl.categorize({"shop": "Tikkie 12345"}, rules, cats) == "overig"
    # An MCC category the user removed from their rules falls back to overig.
    rules2, cats2 = bl.parse_rules("vaste_lasten: kpn")
    assert bl.categorize({"shop": "x", "mcc": "5411"}, rules2, cats2) == "overig"


# --- normalise / merge -------------------------------------------------------------


def test_normalize_direction_and_pending() -> None:
    tx = bl.normalize(raw(12.5, text="Betaalautomaat 12:01 pasnr. 001"))
    assert tx["a"] == -12.5 and tx["d"] == "2026-12-10" and tx["shop"] == "Albert Heijn 1234"
    income = bl.normalize(raw(100, out=False, name="Werkgever BV", iban="nl00 bank 0123 4567 89"))
    assert income["a"] == 100 and income["iban"] == "NL00BANK0123456789"
    assert bl.normalize(raw(5, status="PDNG")) is None
    # No counterparty: fall back to the description for the shop name.
    nameless = raw(3, name="", text="CCV*BAKKER BART")
    assert bl.normalize(nameless)["shop"] == "CCV*BAKKER BART"


def test_merge_dedupes_by_bank_id_and_keeps_identical_twins() -> None:
    first = bl.merge({}, [raw(10, tid="a"), raw(10, tid="a")])
    assert len(first) == 1
    # Two identical coffees without bank ids on the same day: both are real.
    twins = bl.merge({}, [raw(3.2, name="Koffiebar"), raw(3.2, name="Koffiebar")])
    assert len(twins) == 2
    # Re-fetching the same window doesn't add them again.
    again = bl.merge(twins, [raw(3.2, name="Koffiebar"), raw(3.2, name="Koffiebar")])
    assert len(again) == 2


def test_prune() -> None:
    merged = bl.merge({}, [raw(1, "2025-01-01", tid="old"), raw(1, "2026-12-01", tid="new")])
    assert list(bl.prune(merged, date(2026, 1, 1))) == ["id:new"]


# --- classify / totals ------------------------------------------------------------------


def _classified(raws, own=frozenset()):
    rules, cats = bl.parse_rules(bl.DEFAULT_RULES)
    txs = bl.merge({}, raws)
    return bl.classify(
        txs,
        rules=rules,
        categories=cats,
        own_ibans=set(own),
        salary_keywords=bl.parse_keywords(bl.DEFAULT_SALARY_KEYWORDS),
    ), cats


def test_classify_kinds() -> None:
    items, _ = _classified(
        [
            raw(40, name="Jumbo Utrecht", tid="1"),
            raw(500, name="Me", iban="NL01OWN0000000001", tid="2"),
            raw(2500, out=False, name="Werkgever BV", text="Salaris december", tid="3"),
            raw(19.99, out=False, name="Zalando SE", text="Retour", tid="4"),
            raw(50, out=False, name="Oma", text="Verjaardag", tid="5"),
        ],
        own={"NL01OWN0000000001"},
    )
    kinds = {i.key: (i.kind, i.category) for i in items}
    assert kinds == {
        "id:1": ("spend", "boodschappen"),
        "id:2": ("own", None),
        "id:3": ("salary", None),
        "id:4": ("refund", "kleding"),
        "id:5": ("extra_income", None),
    }


def test_category_totals_in_period_with_refunds() -> None:
    items, cats = _classified(
        [
            raw(40, "2026-12-10", name="Jumbo", tid="1"),
            raw(20, "2026-11-24", name="Jumbo", tid="old"),  # previous period
            raw(60, "2026-12-01", name="Zalando", tid="2"),
            raw(19.99, "2026-12-05", out=False, name="Zalando", tid="3"),
        ]
    )
    totals = bl.category_totals(items, cats, date(2026, 11, 25), date(2026, 12, 25))
    assert totals["boodschappen"]["total"] == 40
    assert totals["boodschappen"]["transactions"] == [
        {"date": "2026-12-10", "amount": 40.0, "shop": "Jumbo"}
    ]
    assert totals["kleding"]["total"] == 40.01
    assert totals["vervoer"] == {"total": 0.0, "transactions": []}


def test_savings_summary() -> None:
    txs = bl.merge(
        {},
        [
            raw(600, "2026-11-26", out=False, name="Me", tid="1"),
            raw(100, "2026-12-03", name="Me", tid="2"),
            raw(50, "2026-12-20", name="Me", tid="3"),
            raw(20, "2026-12-20", out=False, name="Me", tid="4"),
        ],
    )
    summary = bl.savings_summary(txs, date(2026, 12, 20))
    assert summary["last_withdrawal"] == "2026-12-20"
    assert summary["today_in"] == 20 and summary["today_out"] == 50
    assert len(summary["months"]) == 12
    assert summary["months"][0]["month"] == "2026-01"
    assert summary["months"][-2:] == [
        {"month": "2026-11", "in": 600.0, "out": 0.0},
        {"month": "2026-12", "in": 20.0, "out": 150.0},
    ]


def test_pick_balance_prefers_available() -> None:
    balances = [
        {"balance_type": "CLBD", "balance_amount": {"amount": "10.00", "currency": "EUR"}},
        {"balance_type": "ITAV", "balance_amount": {"amount": "12.50", "currency": "EUR"}},
    ]
    assert bl.pick_balance(balances) == (12.5, "EUR")
    assert bl.pick_balance([]) is None


def test_fetch_window() -> None:
    today = date(2026, 12, 20)
    assert bl.fetch_window(today, None, 400) == (date(2025, 11, 15), True)
    assert bl.fetch_window(today, date(2026, 12, 19), 400) == (date(2026, 12, 12), False)
