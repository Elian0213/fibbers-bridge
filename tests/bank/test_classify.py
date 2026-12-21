"""Pure bank logic: pay periods, rules, normalising, classifying, totals."""

from __future__ import annotations

from datetime import date

import pytest

from custom_components.fibbers_bridge.bank.logic import classify as bl


def raw(
    amount: float,
    day: str = "2026-12-10",
    *,
    out: bool = True,
    name: str = "Albert Heijn 1234",
    text: str = "",
    iban: str | None = None,
    tid: str | None = None,
    ref: str | None = None,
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
    if ref:
        tx["entry_reference"] = ref
    if mcc:
        tx["merchant_category_code"] = mcc
    return tx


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
    # First line wins: "uber eats" (bezorgd) is listed before "uber" (vervoer).
    assert bl.categorize({"shop": "Uber Eats NL"}, rules, cats) == "bezorgd"
    assert bl.categorize({"shop": "Uber BV"}, rules, cats) == "vervoer"


def test_ampersand_star_and_prefix_keywords() -> None:
    rules, cats = bl.parse_rules(bl.DEFAULT_RULES)
    assert bl.categorize({"shop": "H & M Centrum"}, rules, cats) == "kleding"
    assert bl.categorize({"shop": "H &M 0042"}, rules, cats) == "kleding"
    assert bl.categorize({"shop": "Jack & Jones 0042"}, rules, cats) == "kleding"
    # A "*" glues terminal prefixes on: BCK*MCDONALDS is still McDonald's.
    assert bl.categorize({"shop": "BCK*MCDONALDS 0815"}, rules, cats) == "eten_buiten"
    assert bl.categorize({"shop": "McDonalds Centrum"}, rules, cats) == "eten_buiten"
    # "ns*" catches station kiosks written as one word.
    assert bl.categorize({"shop": "NSDorpstad"}, rules, cats) == "vervoer"
    assert bl.categorize({"shop": "Hornbach Bouwmarkt"}, rules, cats) == "winkelen"
    rules2, cats2 = bl.parse_rules("winkelen: *, ab*")
    assert bl.categorize({"shop": "Abcdef"}, rules2, cats2) == "winkelen"
    assert bl.categorize({"shop": "Xyz"}, rules2, cats2) == "overig"


@pytest.mark.parametrize(
    ("shop", "category"),
    [
        ("Dienst Uitvoering Onderwijs", "vaste_lasten"),
        ("Het CAK", "vaste_lasten"),
        ("Infomedics", "vaste_lasten"),
        ("Kaufland 0042", "boodschappen"),
        ("Catering De Hoek", "eten_buiten"),
        ("Bouwmarkt Dorp", "winkelen"),
        ("Intratuin Dorp", "winkelen"),
        ("Rituals 0099", "winkelen"),
        # A glued store number or a plural still matches.
        ("JUMBO1234", "boodschappen"),
        ("Example Restaurants", "eten_buiten"),
        ("Thuisbezorgd.nl", "bezorgd"),
        ("Kruidvat 1234", "drogist_apotheek"),
        ("Apotheek Example", "drogist_apotheek"),
        ("OVpay Example", "vervoer"),
        ("Alex via Tikkie", "betaalverzoek"),
        ("Debetrente", "bankkosten"),
        ("Kosten betaalrekening", "bankkosten"),
    ],
)
def test_default_rules_new_keywords(shop: str, category: str) -> None:
    rules, cats = bl.parse_rules(bl.DEFAULT_RULES)
    assert bl.categorize({"shop": shop}, rules, cats) == category


def test_mcc_fallback_then_overig() -> None:
    rules, cats = bl.parse_rules(bl.DEFAULT_RULES)
    assert bl.categorize({"shop": "Small Corner Shop", "mcc": "5411"}, rules, cats) == "boodschappen"
    assert bl.categorize({"shop": "Unknown 12345"}, rules, cats) == "overig"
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


def test_normalize_keeps_the_time() -> None:
    card = bl.normalize(raw(4.5, text="Pasvolgnr: 001 10-12-2026 08:41 Transactie: X1"))
    assert card["t"] == "08:41"
    assert "t" not in bl.normalize(raw(4.5, text="Factuur 123"))


def test_signed_amount_without_indicator() -> None:
    """No credit/debit indicator: the bank's own sign, not money in."""
    out = raw(12.5)
    del out["credit_debit_indicator"]
    out["transaction_amount"]["amount"] = "-12.50"
    assert bl.normalize(out)["a"] == -12.5
    incoming = raw(7, out=False)
    del incoming["credit_debit_indicator"]
    assert bl.normalize(incoming)["a"] == 7
    # With an indicator, a signed amount still goes the indicated way.
    signed = raw(5)
    signed["transaction_amount"]["amount"] = "-5.00"
    assert bl.normalize(signed)["a"] == -5


def _rows(raws):
    return bl.read_batch(raws)[0]


def test_keys_dedupe_by_entry_reference_and_keep_identical_twins() -> None:
    first = _rows([raw(10, ref="a"), raw(10, ref="a")])
    assert len(first) == 1
    # transaction_id may change between reads (Enable Banking docs): not a key.
    again = _rows([raw(10, ref="a", tid="t1"), raw(10, ref="a", tid="t2")])
    assert list(again) == list(first) == ["id:a"]
    assert list(_rows([raw(4, name="Lidl", tid="t1")])) == list(_rows([raw(4, name="Lidl", tid="t2")]))
    # Two identical coffees without bank ids on the same day: both are real.
    twins = _rows([raw(3.2, name="Koffiebar"), raw(3.2, name="Koffiebar")])
    assert len(twins) == 2
    # Re-reading the same window gives the same keys, so nothing is added twice.
    assert twins.keys() == _rows([raw(3.2, name="Koffiebar"), raw(3.2, name="Koffiebar")]).keys()


# --- classify / totals ------------------------------------------------------------------


def _classified(raws, own=frozenset()):
    rules, cats = bl.parse_rules(bl.DEFAULT_RULES)
    txs = _rows(raws)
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
            raw(40, name="Jumbo Utrecht", ref="1"),
            raw(500, name="Me", iban="NL01OWN0000000001", ref="2"),
            raw(2500, out=False, name="Werkgever BV", text="Salaris december", ref="3"),
            raw(19.99, out=False, name="Zalando SE", text="Retour", ref="4"),
            raw(50, out=False, name="Oma", text="Verjaardag", ref="5"),
            raw(19.99, name="Zalando SE", ref="6"),
            raw(12, out=False, name="Alex", text="Zalando", ref="7"),
        ],
        own={"NL01OWN0000000001"},
    )
    kinds = {i.key: (i.kind, i.category) for i in items}
    assert kinds == {
        "id:1": ("spend", "boodschappen"),
        "id:2": ("own", None),
        "id:3": ("salary", None),
        # Zalando was paid: its money back is a refund. Alex wasn't: a reimbursement.
        "id:4": ("refund", "kleding"),
        "id:5": ("extra_income", None),
        "id:6": ("spend", "kleding"),
        "id:7": ("reimbursement", "kleding"),
    }


def test_transfers_to_the_goal_savings_account_are_savings() -> None:
    from custom_components.fibbers_bridge.bank.logic.merchants import savings_key

    rules, cats = bl.parse_rules(bl.DEFAULT_RULES)
    txs = _rows(
        [
            raw(600, name="J. Voorbeeld", text="Naar Oranje Spaarrekening A1234567", ref="1"),
            raw(150, out=False, name="Oranje Spaarrekening A1234567", ref="2"),
            raw(80, name="J. Voorbeeld", text="Naar Oranje Spaarrekening Z7654321", ref="3"),
            raw(90, name="Spaarpot", iban="NL00BANK0000000002", ref="4"),
        ]
    )
    items = bl.classify(
        txs,
        rules=rules,
        categories=cats,
        own_ibans=set(),
        salary_keywords=[],
        savings_ibans=frozenset({"NL00BANK0000000002"}),
        savings_keys=frozenset({savings_key("A1234567")}),
    )
    kinds = {i.key: i.kind for i in items}
    # Never spending or extra income; the other own savings account is "own".
    assert kinds == {"id:1": "savings", "id:2": "savings", "id:3": "own", "id:4": "savings"}


def test_category_totals_in_period_with_refunds() -> None:
    items, cats = _classified(
        [
            raw(40, "2026-12-10", name="Jumbo", ref="1"),
            raw(20, "2026-11-24", name="Jumbo", ref="old"),  # previous period
            raw(60, "2026-12-01", name="Zalando", ref="2"),
            raw(19.99, "2026-12-05", out=False, name="Zalando", ref="3"),
        ]
    )
    named = {item.key: "Joint" for item in items}
    totals = bl.category_totals(items, cats, date(2026, 11, 25), date(2026, 12, 25), named)
    assert totals["boodschappen"]["total"] == 40
    assert totals["boodschappen"]["transactions"] == [
        {"date": "2026-12-10", "amount": 40.0, "shop": "Jumbo", "kind": "expense", "account": "Joint"}
    ]
    unnamed = bl.category_totals(items, cats, date(2026, 11, 25), date(2026, 12, 25))
    assert unnamed["boodschappen"]["transactions"][0]["account"] is None
    assert totals["kleding"]["total"] == 40.01
    assert totals["vervoer"] == {"total": 0.0, "transactions": []}


def test_pick_balance_prefers_booked() -> None:
    """Available can include the overdraft limit; booked is what's in the account."""
    balances = [
        {"balance_type": "ITAV", "balance_amount": {"amount": "1012.50", "currency": "EUR"}},
        {"balance_type": "CLBD", "balance_amount": {"amount": "10.00", "currency": "EUR"}},
        {"balance_type": "ITBD", "balance_amount": {"amount": "12.50", "currency": "EUR"}},
    ]
    assert bl.pick_balance(balances) == (12.5, "EUR")
    assert bl.pick_balance(balances[:1]) == (1012.5, "EUR")
    assert bl.pick_balance([]) is None


def test_a_cancelled_booking_is_reported() -> None:
    rows, cancelled = bl.read_batch([raw(5, ref="r2"), raw(20, ref="r1", status="CNCL")])
    assert (list(rows), cancelled) == (["id:r2"], {"id:r1"})


def test_fetch_window() -> None:
    today = date(2026, 12, 20)
    assert bl.fetch_window(today, None, 400) == (date(2025, 11, 15), True)
    assert bl.fetch_window(today, date(2026, 12, 19), 400) == (date(2026, 12, 12), False)


def test_merge_rules_adds_what_the_other_has() -> None:
    base = "boodschappen: lidl\nhobby: example shop  # mine\n"
    other = "boodschappen: lidl, jumbo\nhuisdieren: dierenarts\n"
    merged = bl.merge_rules(base, other)
    rules, categories = bl.parse_rules(merged)
    assert categories == ["boodschappen", "hobby", "huisdieren", "overig"]
    assert [(r.category, r.keyword) for r in rules] == [
        ("boodschappen", "lidl"),
        ("boodschappen", "jumbo"),
        ("hobby", "example shop"),
        ("huisdieren", "dierenarts"),
    ]
    assert "# mine" in merged
    assert bl.merge_rules(merged, other) == merged


def test_categories_have_labels_icons_and_order() -> None:
    from custom_components.fibbers_bridge.bank.logic import categories as cat

    looks = cat.parse("hobby = Hobby, mdi:palette\nboodschappen = Food\nvervoer = mdi:bus\n")
    found = cat.describe(["boodschappen", "hobby", "vervoer", "overig"], "nl", looks)
    assert found == [
        {"key": "boodschappen", "label": "Food", "icon": "mdi:cart-outline", "order": 0, "builtin": True},
        {"key": "hobby", "label": "Hobby", "icon": "mdi:palette", "order": 1, "builtin": False},
        {"key": "vervoer", "label": "Vervoer", "icon": "mdi:bus", "order": 2, "builtin": True},
        {"key": "overig", "label": "Overig", "icon": "mdi:dots-horizontal-circle-outline", "order": 3, "builtin": True},
    ]
    assert cat.label("eten_buiten", "en-GB") == "Eating out"
    assert cat.label("my_own_thing", "nl") == "My own thing"
    assert cat.language("nl-BE") == "nl" and cat.language("fr") == "en" and cat.language(None) == "en"
    for bad in ("hobby Hobby", "= Hobby", "hobby = Hobby, palette"):
        with pytest.raises(cat.CategoriesError, match="line 1"):
            cat.parse(bad)


def _tx(shop: str, amount: float) -> dict:
    return {"shop": shop, "text": "", "a": amount}


def test_rules_with_amounts_and_groups() -> None:
    rules, categories = bl.parse_rules(
        "hobby: example shop @12.50|13.00, [fuel] @40-80\n"
        "vervoer: [fuel], example shop\n"
        "[fuel]: example station\n"
    )
    assert categories == ["hobby", "vervoer", "overig"]
    # Rules with amounts come first, whatever their line.
    assert [r.keyword for r in rules] == ["example shop @12.50|13.00", "[fuel] @40-80", "[fuel]", "example shop"]
    assert bl.categorize(_tx("Example Shop", -12.5), rules, categories) == "hobby"
    assert bl.categorize(_tx("Example Shop", -10.0), rules, categories) == "vervoer"
    assert bl.categorize(_tx("Shell Example", -55.0), rules, categories) == "hobby"
    assert bl.categorize(_tx("Shell Example", -20.0), rules, categories) == "vervoer"
    # A group extended by a line of the rules.
    assert bl.categorize(_tx("Example Station", -45.0), rules, categories) == "hobby"
    # Only keywords: as before.
    plain, cats = bl.parse_rules("boodschappen: lidl")
    assert bl.categorize(_tx("Lidl 0042", -10.0), plain, cats) == "boodschappen"


@pytest.mark.parametrize(
    "text",
    ["hobby: shop @", "hobby: shop @ten", "hobby: shop @15-10", "hobby: [nope]", "hobby: @12"],
)
def test_bad_amount_rules(text: str) -> None:
    with pytest.raises(bl.RulesError, match="line 1"):
        bl.parse_rules(text)


def test_add_keyword_takes_amounts_and_groups() -> None:
    text = bl.add_keyword("hobby: club\n", "hobby", "Example Shop @10-15")
    assert text == "hobby: club, example shop @10-15\n"
    assert bl.add_keyword(text, "hobby", "[fuel]") == "hobby: club, example shop @10-15, [fuel]\n"
    with pytest.raises(bl.RulesError):
        bl.add_keyword(text, "hobby", "shop @x")


def test_rules_from_before_013_are_upgraded() -> None:
    assert bl.upgrade_rules(bl.RULES_V1) == bl.DEFAULT_RULES
    edited = "boodschappen: lidl\nhobby: example shop\n"
    upgraded = bl.upgrade_rules(edited)
    _, categories = bl.parse_rules(upgraded)
    assert categories == ["boodschappen", "hobby", *bl.NEW_IN_V2, "overig"]
    assert upgraded.startswith(edited)
    assert bl.upgrade_rules(upgraded) == upgraded


def test_defaults_name_no_local_shops() -> None:
    """City and regional companies left the defaults in 0.13."""
    text = bl.DEFAULT_RULES.lower()
    for local in ("waternet", "vitens", "evides", "dunea", "ymere", "eigen haard", "gvb", "kosten ing"):
        assert local not in text


def test_an_override_wins_and_sets_the_kind() -> None:
    spend = bl.Classified("k", {"d": "2026-12-01", "a": -10.0, "shop": "Example Shop"}, "own", None)
    assert bl.override(spend, "hobby") == bl.Classified(spend.key, spend.tx, "spend", "hobby", "override")
    back = bl.Classified("k", {"d": "2026-12-01", "a": 10.0, "shop": "Alex"}, "extra_income", None)
    assert (bl.override(back, "hobby").kind, bl.override(back, "hobby").category) == ("refund", "hobby")


def test_money_back_is_a_refund_only_from_who_was_paid() -> None:
    """A shop's refund is taken off the category; a friend paying their share of
    a dinner is a reimbursement that keeps the category for reporting."""
    rules, cats = bl.parse_rules("eten_buiten: restaurant\nhobby: example shop\n")
    txs = {
        "dinner": {"d": "2026-12-01", "a": -60.0, "shop": "Restaurant Example", "text": "", "iban": None},
        "share": {"d": "2026-12-02", "a": 30.0, "shop": "Alex", "text": "restaurant", "iban": "NL00TEST0000000005"},
        "buy": {"d": "2026-11-20", "a": -25.0, "shop": "Example Shop", "text": "", "iban": None},
        "return": {"d": "2026-12-03", "a": 25.0, "shop": "Example Shop 0042", "text": "", "iban": None},
        "chargeback": {"d": "2026-12-04", "a": 60.0, "shop": "Payments Ltd", "text": "restaurant", "iban": None},
        "old": {"d": "2026-12-05", "a": 5.0, "shop": "Other", "text": "example shop", "iban": None},
    }
    classified = bl.classify(txs, rules=rules, categories=cats, own_ibans=set(), salary_keywords=[])
    found = {c.key: (c.kind, c.category) for c in classified}
    assert found["share"] == ("reimbursement", "eten_buiten")
    assert found["return"] == ("refund", "hobby")
    # The same amount back within a week reverses the dinner.
    assert found["chargeback"] == ("refund", "eten_buiten")
    assert found["old"] == ("reimbursement", "hobby")
    totals = bl.category_totals(classified, cats, date(2026, 11, 1), date(2026, 12, 31))
    assert totals["eten_buiten"]["total"] == 0  # 60 out, 60 reversed; the share isn't subtracted
    assert totals["hobby"]["total"] == 0


def test_own_counterparties_by_name_are_own_transfers() -> None:
    rules, cats = bl.parse_rules("winkelen: example wallet\n")
    txs = {
        "top-up": {"d": "2026-12-01", "a": -50.0, "shop": "Example Wallet", "text": "Top up", "iban": None},
        "back": {"d": "2026-12-02", "a": 10.0, "shop": "Example Wallet", "text": "", "iban": None},
        "shop": {"d": "2026-12-02", "a": -10.0, "shop": "Example Shop", "text": "", "iban": None},
    }
    found = {
        c.key: c.kind
        for c in bl.classify(
            txs, rules=rules, categories=cats, own_ibans=set(), salary_keywords=[], own_names=["example wallet"]
        )
    }
    assert found == {"top-up": "own", "back": "own", "shop": "spend"}
