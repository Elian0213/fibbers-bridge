"""When a payment was made, next to the day the bank booked it (made-up payments)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import sqlite3
import time
from typing import Any

import pytest

from custom_components.fibbers_bridge.bank.store import MIGRATIONS, TransactionStore, migrate
from custom_components.fibbers_bridge.finance.classify import normalize, read_batch

from .household_data import raw

BOOKED = "2030-12-23"  # a Monday


def _made(text: str, booked: str = BOOKED, **fields: Any) -> tuple[str | None, str | None]:
    tx = normalize({**raw(-12.5, booked, "Example Shop", text=text), **fields})
    assert tx is not None and tx["d"] == booked
    return tx.get("made"), tx.get("t")


@pytest.mark.parametrize(
    "text",
    [
        "21-12-2030 14:32 Apple Pay",
        "Pasvolgnr: 001 21-12-2030 14:32 Transactie: AB12C3 Term: CT1234",
        "Datum/Tijd: 21-12-2030 14:32:05",
        "Naam: Example Shop Datum: 21-12-2030 Tijd: 14:32",
        "Datum: 21-12-2030, Tijd: 14:32:05 Valutadatum: 23-12-2030",
        "Kenmerk: 21-12-2030 14:32 0050001234567890",
        "Betaald op 21/12/2030 14.32",
        f"{'Example text ' * 20}Datum/Tijd: 21-12-2030 14:32:05",  # past what is stored
        "Omschrijving: rit 22-12-2030 09:00 Datum/Tijd: 21-12-2030 14:32:05",  # the labelled one
        "Afspraak 02-01-2031 10:00, 21-12-2030 14:32",
    ],
)
def test_the_date_and_time_in_the_description(text: str) -> None:
    assert _made(text) == ("2030-12-21", "14:32")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Betaalautomaat 12:01 pasnr. 001",
        "Factuur 20-12-2030 periode 12",  # an unrelated date, no time with it
        "Valutadatum: 22-12-2030 Tijd: 14:32",
        "15-12-2030 14:32 Example",  # more than a week
        "24-12-2030 14:32 Example",  # after it was booked
        "31-02-2030 14:32 Example",
        "20-12-2030 25:61 Example",
        "Actie 20-12-2030 12.50 EUR",
        "Incassant ID: NL00ZZZ123456780000 Machtiging ID: EX-1 Kenmerk: 21-12-2030 14:32",  # a direct debit
    ],
)
def test_no_date_that_can_be_trusted_is_the_booking_date_without_a_time(text: str) -> None:
    assert _made(text) == (None, None)


def test_a_week_is_the_most() -> None:
    assert _made("16-12-2030 14:32 Example") == ("2030-12-16", "14:32")
    assert _made("23-12-2030 08:41 Example") == ("2030-12-23", "08:41")


def test_the_31st_booked_on_the_1st() -> None:
    assert _made("31-12-2030 23:50 Example", "2031-01-01") == ("2030-12-31", "23:50")


def test_a_date_of_the_bank_goes_first_unless_it_is_the_booking_date_again() -> None:
    text = "21-12-2030 14:32 Apple Pay"
    assert _made(text, transaction_date="2030-12-20") == (
        "2030-12-20",
        None,
    )  # not the time of the 21st
    assert _made(text, transaction_date="2030-12-21") == ("2030-12-21", "14:32")
    assert _made(text, transaction_date=BOOKED) == ("2030-12-21", "14:32")
    assert _made(text, transaction_date="2030-12-20T08:15:00") == ("2030-12-20", "08:15")
    assert _made(text, transaction_datetime="2030-12-23T00:00:00") == ("2030-12-21", "14:32")
    assert _made("", transaction_datetime="2030-12-23T08:15:00") == ("2030-12-23", "08:15")
    assert _made("", booking_datetime="2030-12-23T03:00:00", value_date="2030-12-22") == (
        None,
        None,
    )
    assert _made("", transaction_date="2030-12-24") == (None, None)


def test_the_key_doesnt_change_with_the_date() -> None:
    """Without a reference of the bank it's a hash of what was there before."""
    payment = raw(-12.5, BOOKED, "Example Shop", text="21-12-2030 14:32 Apple Pay")
    del payment["entry_reference"]
    (key,) = read_batch([payment])[0]
    assert key == "h:c36674058b8de8defe8c2518"


# --- the payments that were stored already -------------------------------------------


OLD = ("account", "key", "date", "amount", "shop", "text", "time")
STORED = [
    ("a", "id:1", "2031-01-01", -10.0, "Example Shop", "31-12-2030 23:50 Apple Pay", "23:50"),
    ("a", "id:2", "2030-12-23", -20.0, "Example Shop", "Datum: 21-12-2030 Tijd: 14:32", None),
    ("a", "id:3", "2030-12-23", -30.0, "Example Shop", "01-12-2030 09:00 Example", "09:00"),
    ("b", "id:1", "2030-12-23", 40.05, "Someone", "Example text", None),
]


def _database(path: Path, rows: list[tuple[Any, ...]]) -> sqlite3.Connection:
    """As the version before left it."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    for step in MIGRATIONS[:5]:
        for sql in step:
            conn.execute(sql)
    conn.executemany(
        f"INSERT INTO transactions ({', '.join(OLD)}) VALUES ({', '.join('?' * len(OLD))})", rows
    )
    conn.execute("INSERT INTO budget_basis VALUES ('kept with the booking dates')")
    conn.execute("PRAGMA user_version = 5")
    conn.commit()
    return conn


def _all(conn: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in conn.execute(
            "SELECT account, key, date, amount, made, time FROM transactions ORDER BY account, key"
        )
    ]


def test_the_stored_descriptions_are_read_again(tmp_path: Path) -> None:
    conn = _database(tmp_path / "db", STORED)
    count, total = conn.execute("SELECT COUNT(*), SUM(amount) FROM transactions").fetchone()
    migrate(conn)
    after = [
        ("a", "id:1", "2031-01-01", -10.0, "2030-12-31", "23:50"),
        ("a", "id:2", "2030-12-23", -20.0, "2030-12-21", "14:32"),
        ("a", "id:3", "2030-12-23", -30.0, None, None),  # the time of a date that isn't it
        ("b", "id:1", "2030-12-23", 40.05, None, None),
    ]
    assert _all(conn) == after
    assert tuple(conn.execute("SELECT COUNT(*), SUM(amount) FROM transactions").fetchone()) == (
        count,
        total,
    )
    # The budgets kept with the other dates are worked out once more.
    assert conn.execute("SELECT COUNT(*) FROM budget_basis").fetchone()[0] == 0
    migrate(conn)
    assert _all(conn) == after
    conn.execute("PRAGMA user_version = 5")  # and when it has to do the step again
    migrate(conn)
    assert _all(conn) == after
    conn.close()


def test_a_migration_that_fails_changes_nothing(tmp_path: Path, monkeypatch) -> None:
    conn = _database(tmp_path / "db", STORED)

    def broken(_: sqlite3.Connection) -> None:
        raise RuntimeError("halfway")

    steps: tuple[str | Callable[[sqlite3.Connection], None], ...] = (*MIGRATIONS[5], broken)
    monkeypatch.setattr(
        "custom_components.fibbers_bridge.bank.store.MIGRATIONS", (*MIGRATIONS[:5], steps)
    )
    with pytest.raises(RuntimeError):
        migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
    assert "made" not in {row[1] for row in conn.execute("PRAGMA table_info(transactions)")}
    assert conn.execute("SELECT COUNT(*) FROM budget_basis").fetchone()[0] == 1
    conn.close()


def test_five_thousand_payments_are_read_again_quickly(tmp_path: Path) -> None:
    rows = [
        ("a", f"id:{n}", BOOKED, -n / 100, "Example Shop", STORED[n % 4][5], None)
        for n in range(5000)
    ]
    conn = _database(tmp_path / "db", rows)
    before = tuple(conn.execute("SELECT COUNT(*), SUM(amount) FROM transactions").fetchone())
    started = time.perf_counter()
    migrate(conn)
    assert time.perf_counter() - started < 5
    assert (
        tuple(conn.execute("SELECT COUNT(*), SUM(amount) FROM transactions").fetchone()) == before
    )
    conn.close()


async def test_reading_the_week_again_adds_a_date_not_a_payment(tmp_path: Path) -> None:
    """The date was past the 200 characters that are stored, so the migration missed it."""
    payment = raw(-12.5, BOOKED, "Example Shop", text=f"{'Example text ' * 20}21-12-2030 14:32")
    del payment["entry_reference"]
    rows, _ = read_batch([payment])
    (key,) = rows
    conn = _database(
        tmp_path / "db", [("a", key, BOOKED, -12.5, "Example Shop", rows[key]["text"], None)]
    )
    conn.close()
    store = TransactionStore(str(tmp_path / "db"))
    await store.async_open()
    assert "made" not in (await store.async_load(["a"]))["a"][key]
    await store.async_apply("a", rows)
    stored = (await store.async_load(["a"]))["a"]
    assert list(stored) == [key]
    assert (stored[key]["d"], stored[key]["made"], stored[key]["t"]) == (
        BOOKED,
        "2030-12-21",
        "14:32",
    )
    await store.async_close()
