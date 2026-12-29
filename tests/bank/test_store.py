"""The shared transaction database: schema, upserts, cancellations, budgets."""

from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest

from custom_components.fibbers_bridge.bank import store as bank_store
from custom_components.fibbers_bridge.bank.store import MIGRATIONS, TransactionStore, migrate
from custom_components.fibbers_bridge.finance import classify as bl


def tx(amount: float, day: str = "2026-12-01", shop: str = "Supermarket", **extra) -> dict:
    return {"d": day, "a": amount, "shop": shop, "text": "", "iban": None, "mcc": None, **extra}


@pytest.fixture
async def store(tmp_path: Path):
    db = TransactionStore(str(tmp_path / "fibbers_bridge.db"))
    await db.async_open()
    yield db
    await db.async_close()


def test_migrations_bring_a_new_file_to_the_last_version(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "db")
    migrate(conn)
    migrate(conn)  # nothing left to do the second time
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    indexes = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"transactions_date", "transactions_account_date"} <= indexes
    conn.close()


async def test_rows_round_trip_and_dedupe(store: TransactionStore) -> None:
    first = {"id:a": tx(-10, t="14:32", mcc=5411), "h:b": tx(-3.2)}
    assert await store.async_apply("acc-1", first) == set()
    # The same keys again (a re-read) replace, never add.
    await store.async_apply("acc-1", {"id:a": tx(-10, t="14:32", mcc=5411)})
    loaded = await store.async_load(["acc-1", "acc-2"])
    assert loaded["acc-2"] == {}
    assert loaded["acc-1"]["id:a"] == {**tx(-10, mcc="5411"), "t": "14:32"}
    assert set(loaded["acc-1"]) == {"id:a", "h:b"}


async def test_the_same_key_on_two_accounts_is_two_rows(store: TransactionStore) -> None:
    await store.async_apply("acc-1", {"id:a": tx(-10)})
    await store.async_apply("acc-2", {"id:a": tx(10)})
    loaded = await store.async_load(["acc-1", "acc-2"])
    assert loaded["acc-1"]["id:a"]["a"] == -10 and loaded["acc-2"]["id:a"]["a"] == 10


async def test_cancelled_bookings_are_deleted_and_reported(store: TransactionStore) -> None:
    await store.async_apply("acc-1", {"id:a": tx(-10), "id:b": tx(-5)})
    rows, cancelled = bl.read_batch(
        [
            {
                "entry_reference": "a",
                "status": "CNCL",
                "transaction_amount": {"amount": "10"},
                "booking_date": "2026-12-01",
            }
        ]
    )
    gone = await store.async_apply("acc-1", rows, cancelled | {"id:never-stored"})
    assert gone == {"id:a"}
    assert set((await store.async_load(["acc-1"]))["acc-1"]) == {"id:b"}


async def test_forget_drops_only_those_accounts(store: TransactionStore) -> None:
    await store.async_apply("acc-1", {"id:a": tx(-10)})
    await store.async_apply("acc-2", {"id:a": tx(-10)})
    await store.async_forget(["acc-1"])
    loaded = await store.async_load(["acc-1", "acc-2"])
    assert loaded == {"acc-1": {}, "acc-2": {"id:a": tx(-10)}}


async def test_budget_history(store: TransactionStore) -> None:
    await store.async_set_budget("2026-12-01", 40.0)
    await store.async_set_budget("2026-12-01", 35.5)
    await store.async_set_budget("2026-12-02", 30.0)
    assert await store.async_budgets() == {"2026-12-01": 35.5, "2026-12-02": 30.0}


async def test_reopening_keeps_the_data(tmp_path: Path) -> None:
    path = str(tmp_path / "fibbers_bridge.db")
    db = TransactionStore(path)
    await db.async_open()
    await db.async_apply("acc-1", {"id:a": tx(-10)})
    await db.async_close()
    again = TransactionStore(path)
    await again.async_open()
    assert (await again.async_load(["acc-1"]))["acc-1"] == {"id:a": tx(-10)}
    await again.async_close()


async def test_overrides_are_set_and_cleared(store: TransactionStore) -> None:
    await store.async_set_override("acc:k1", "hobby")
    await store.async_set_override("acc:k2", "boodschappen")
    await store.async_set_override("acc:k1", "uitjes")
    assert await store.async_overrides() == {"acc:k1": "uitjes", "acc:k2": "boodschappen"}
    await store.async_set_override("acc:k2", None)
    assert await store.async_overrides() == {"acc:k1": "uitjes"}


async def test_one_savings_choice_is_kept(store: TransactionStore) -> None:
    assert await store.async_savings_choice() is None
    await store.async_set_savings_choice(("2026-11-25", 100.0))
    await store.async_set_savings_choice(("2026-12-18", 0.0))
    assert await store.async_savings_choice() == ("2026-12-18", 0.0)
    await store.async_set_savings_choice(None)
    assert await store.async_savings_choice() is None


async def test_an_amount_per_payday(store: TransactionStore) -> None:
    await store.async_set_payday_amount("2027-01-25", 900.0)
    await store.async_set_payday_amount("2027-02-25", 0.0)
    assert await store.async_payday_amounts() == {"2027-01-25": 900.0, "2027-02-25": 0.0}
    # On another day than the one it was kept for, and cleared.
    await store.async_set_payday_amount("2027-01-22", 800.0, instead_of="2027-01-25")
    await store.async_set_payday_amount("2027-02-25", None)
    assert await store.async_payday_amounts() == {"2027-01-22": 800.0}


async def test_the_version_before_still_opens_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """0.17.0 knew seven steps: it leaves the newer table alone, and what it holds is still there."""
    path = str(tmp_path / "fibbers_bridge.db")
    db = TransactionStore(path)
    await db.async_open()
    await db.async_set_payday_amount("2027-01-25", 900.0)
    await db.async_set_savings_choice(("2026-12-18", 100.0))
    await db.async_close()
    with monkeypatch.context() as older:
        older.setattr(bank_store, "MIGRATIONS", bank_store.MIGRATIONS[:7])
        old = TransactionStore(path)
        await old.async_open()
        assert await old.async_savings_choice() == ("2026-12-18", 100.0)
        await old.async_set_budget("2026-12-20", 40.0)
        await old.async_close()
    again = TransactionStore(path)
    await again.async_open()
    assert await again.async_payday_amounts() == {"2027-01-25": 900.0}
    assert await again.async_budgets() == {"2026-12-20": 40.0}
    await again.async_close()
