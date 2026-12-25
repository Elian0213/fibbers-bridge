"""Pure bank logic: normalising, classifying, totals."""

from __future__ import annotations

from datetime import date

from custom_components.fibbers_bridge.finance import classify as bl
from custom_components.fibbers_bridge.finance.merchants import savings_key
from custom_components.fibbers_bridge.finance.rules import Category, Rules, default_rules, split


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
    assert list(_rows([raw(4, name="Lidl", tid="t1")])) == list(
        _rows([raw(4, name="Lidl", tid="t2")])
    )
    # Two identical coffees without bank ids on the same day: both are real.
    twins = _rows([raw(3.2, name="Koffiebar"), raw(3.2, name="Koffiebar")])
    assert len(twins) == 2
    # Re-reading the same window gives the same keys, so nothing is added twice.
    assert twins.keys() == _rows([raw(3.2, name="Koffiebar"), raw(3.2, name="Koffiebar")]).keys()


# --- classify / totals ------------------------------------------------------------------


def _classified(raws, own=frozenset()):
    rules = default_rules()
    cats = rules.keys
    txs = _rows(raws)
    return bl.classify(
        txs,
        rules=rules,
        own_ibans=set(own),
        salary_keywords=list(split(bl.DEFAULT_SALARY_KEYWORDS)),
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
    rules = default_rules()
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
        {
            "date": "2026-12-10",
            "amount": 40.0,
            "shop": "Jumbo",
            "kind": "expense",
            "account": "Joint",
        }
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
    assert bl.pick_balance(balances)[:2] == (12.5, "EUR")
    assert bl.pick_balance(balances[:1])[:2] == (1012.5, "EUR")
    assert bl.pick_balance([]) is None


def test_a_cancelled_booking_is_reported() -> None:
    rows, cancelled = bl.read_batch([raw(5, ref="r2"), raw(20, ref="r1", status="CNCL")])
    assert (list(rows), cancelled) == (["id:r2"], {"id:r1"})


def test_fetch_window() -> None:
    today = date(2026, 12, 20)
    assert bl.fetch_window(today, None, 400) == (date(2025, 11, 15), True)
    assert bl.fetch_window(today, date(2026, 12, 19), 400) == (date(2026, 12, 12), False)


def test_an_override_wins_and_sets_the_kind() -> None:
    spend = bl.Classified("k", {"d": "2026-12-01", "a": -10.0, "shop": "Example Shop"}, "own", None)
    assert bl.override(spend, "hobby") == bl.Classified(
        spend.key, spend.tx, "spend", "hobby", "override"
    )
    back = bl.Classified("k", {"d": "2026-12-01", "a": 10.0, "shop": "Alex"}, "extra_income", None)
    assert (bl.override(back, "hobby").kind, bl.override(back, "hobby").category) == (
        "refund",
        "hobby",
    )


def test_money_back_is_a_refund_only_from_who_was_paid() -> None:
    """A shop's refund is taken off the category; a friend paying their share of
    a dinner is a reimbursement that keeps the category for reporting."""
    rules = Rules.build(
        [
            Category("eten_buiten", "Eating out", keywords=("restaurant",)),
            Category("hobby", "Hobby", keywords=("example shop",)),
        ]
    )
    cats = rules.keys
    txs = {
        "dinner": {
            "d": "2026-12-01",
            "a": -60.0,
            "shop": "Restaurant Example",
            "text": "",
            "iban": None,
        },
        "share": {
            "d": "2026-12-02",
            "a": 30.0,
            "shop": "Alex",
            "text": "restaurant",
            "iban": "NL00TEST0000000005",
        },
        "buy": {"d": "2026-11-20", "a": -25.0, "shop": "Example Shop", "text": "", "iban": None},
        "return": {
            "d": "2026-12-03",
            "a": 25.0,
            "shop": "Example Shop 0042",
            "text": "",
            "iban": None,
        },
        "chargeback": {
            "d": "2026-12-04",
            "a": 60.0,
            "shop": "Payments Ltd",
            "text": "restaurant",
            "iban": None,
        },
        "old": {"d": "2026-12-05", "a": 5.0, "shop": "Other", "text": "example shop", "iban": None},
    }
    classified = bl.classify(txs, rules=rules, own_ibans=set(), salary_keywords=[])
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
    rules = Rules.build([Category("winkelen", "Shopping", keywords=("example wallet",))])
    txs = {
        "top-up": {
            "d": "2026-12-01",
            "a": -50.0,
            "shop": "Example Wallet",
            "text": "Top up",
            "iban": None,
        },
        "back": {"d": "2026-12-02", "a": 10.0, "shop": "Example Wallet", "text": "", "iban": None},
        "shop": {"d": "2026-12-02", "a": -10.0, "shop": "Example Shop", "text": "", "iban": None},
    }
    found = {
        c.key: c.kind
        for c in bl.classify(
            txs, rules=rules, own_ibans=set(), salary_keywords=[], own_names=["example wallet"]
        )
    }
    assert found == {"top-up": "own", "back": "own", "shop": "spend"}
