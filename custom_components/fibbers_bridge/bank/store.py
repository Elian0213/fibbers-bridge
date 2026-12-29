"""The transaction database: one SQLite file shared by every bank entry.

`<config>/fibbers_bridge.db` keeps the booked transactions of every linked
account, keyed by (account, transaction key), the day budget as it stood on each
day, the plan of each pay period and what the household chose or answered. A sync writes only what it read, so history grows without rewriting a
file, and the history, week and month views are queries on it, never bank reads.

Everything runs on one dedicated thread with one connection, so no two calls
touch it at once. The schema version is `PRAGMA user_version`; each entry of
`MIGRATIONS` brings it one version further, in one transaction.

No Home Assistant imports; unit-tested directly.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
import sqlite3
from typing import Any, TypeVar

from ..finance.dates import find_made

FILENAME = "fibbers_bridge.db"


def _read_dates_again(conn: sqlite3.Connection) -> None:
    """Give the payments stored with only their booking date the day they were made. The
    time was kept without its date, so it goes when that date isn't the payment's."""
    if "made" not in {column[1] for column in conn.execute("PRAGMA table_info(transactions)")}:
        conn.execute("ALTER TABLE transactions ADD COLUMN made TEXT")
    found = []
    for row_id, booked, text in conn.execute(
        "SELECT rowid, date, text FROM transactions"
    ).fetchall():
        day, time = find_made(text, booked) or (None, None)
        found.append((day and day.isoformat(), time, row_id))
    conn.executemany("UPDATE transactions SET made = ?, time = ? WHERE rowid = ?", found)


Step = str | Callable[[sqlite3.Connection], None]

MIGRATIONS: tuple[tuple[Step, ...], ...] = (
    (
        """CREATE TABLE transactions (
            account TEXT NOT NULL,
            key TEXT NOT NULL,
            date TEXT NOT NULL,
            amount REAL NOT NULL,
            shop TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL DEFAULT '',
            iban TEXT,
            mcc TEXT,
            time TEXT,
            PRIMARY KEY (account, key)
        )""",
        "CREATE INDEX transactions_date ON transactions (date)",
        "CREATE INDEX transactions_account_date ON transactions (account, date)",
        "CREATE TABLE budget_history (date TEXT PRIMARY KEY, budget REAL NOT NULL)",
    ),
    ("CREATE TABLE category_overrides (key TEXT PRIMARY KEY, category TEXT NOT NULL)",),
    ("CREATE TABLE savings_choice (period_start TEXT PRIMARY KEY, target REAL NOT NULL)",),
    ("CREATE TABLE not_own (id TEXT PRIMARY KEY)",),
    ("CREATE TABLE budget_basis (basis TEXT PRIMARY KEY)",),
    # Without a basis the budgets of this period are worked out again.
    (_read_dates_again, "DELETE FROM budget_basis"),
    # The plan per day of each pay period; `settled` once it's over and doesn't change any more.
    (
        "CREATE TABLE IF NOT EXISTS period_plans (start TEXT PRIMARY KEY, per_day REAL NOT NULL, settled INTEGER NOT NULL)",
    ),
    ("CREATE TABLE IF NOT EXISTS savings_payday (payday TEXT PRIMARY KEY, amount REAL NOT NULL)",),
)

# {transaction key: compact transaction}, the shape logic.classify.normalize gives.
Rows = dict[str, dict[str, Any]]

_T = TypeVar("_T")

_COLUMNS = "key, date, amount, shop, text, iban, mcc, time, made"


def _row(account: str, key: str, tx: dict[str, Any]) -> tuple[Any, ...]:
    mcc = tx.get("mcc")
    return (
        account,
        key,
        tx["d"],
        tx["a"],
        tx.get("shop") or "",
        tx.get("text") or "",
        tx.get("iban"),
        None if mcc is None else str(mcc),
        tx.get("t"),
        tx.get("made"),
    )


def _tx(row: sqlite3.Row) -> dict[str, Any]:
    tx = {
        "d": row["date"],
        "a": row["amount"],
        "shop": row["shop"],
        "text": row["text"],
        "iban": row["iban"],
        "mcc": row["mcc"],
    }
    if row["time"]:
        tx["t"] = row["time"]
    if row["made"]:
        tx["made"] = row["made"]
    return tx


def migrate(conn: sqlite3.Connection) -> None:
    """Bring the schema to the newest version, one transaction per step."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    for number, steps in enumerate(MIGRATIONS[version:], start=version + 1):
        with conn:
            conn.execute("BEGIN IMMEDIATE")  # sqlite3 doesn't start one for a change of the tables
            for step in steps:
                if isinstance(step, str):
                    conn.execute(step)
                else:
                    step(conn)
            conn.execute(f"PRAGMA user_version = {number}")


class TransactionStore:
    """The database behind one dedicated thread. Open it before use."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fibbers_bridge_db")
        self._conn: sqlite3.Connection | None = None

    async def _run(self, func: Callable[..., _T], *args: Any) -> _T:
        return await asyncio.get_running_loop().run_in_executor(self._executor, func, *args)

    @property
    def _db(self) -> sqlite3.Connection:
        assert self._conn is not None, "the store isn't open"
        return self._conn

    # --- lifecycle -------------------------------------------------------------------

    async def async_open(self) -> None:
        await self._run(self._open)

    def _open(self) -> None:
        conn = sqlite3.connect(self.path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        migrate(conn)
        self._conn = conn

    async def async_close(self) -> None:
        """Close the connection and end the thread."""
        await self._run(self._close)
        await asyncio.get_running_loop().run_in_executor(None, self._executor.shutdown)

    def _close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    # --- transactions ------------------------------------------------------------------

    async def async_load(self, accounts: Iterable[str]) -> dict[str, Rows]:
        """Every stored transaction of `accounts`, per account."""
        return await self._run(self._load, list(accounts))

    def _load(self, accounts: list[str]) -> dict[str, Rows]:
        out: dict[str, Rows] = {account: {} for account in accounts}
        marks = ",".join("?" * len(accounts))
        for row in self._db.execute(
            f"SELECT account, {_COLUMNS} FROM transactions WHERE account IN ({marks})", accounts
        ):
            out[row["account"]][row["key"]] = _tx(row)
        return out

    async def async_apply(
        self, account: str, rows: Rows, cancelled: Iterable[str] = ()
    ) -> set[str]:
        """Add or update `rows` and drop the `cancelled` keys; returns those that were stored."""
        return await self._run(self._apply, account, rows, set(cancelled))

    def _apply(self, account: str, rows: Rows, cancelled: set[str]) -> set[str]:
        db = self._db
        with db:
            db.executemany(
                f"INSERT OR REPLACE INTO transactions (account, {_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [_row(account, key, tx) for key, tx in rows.items()],
            )
            gone = {
                key
                for key in cancelled
                if db.execute(
                    "DELETE FROM transactions WHERE account = ? AND key = ?", (account, key)
                ).rowcount
            }
        return gone

    async def async_forget(self, accounts: Iterable[str]) -> None:
        """Delete every transaction of `accounts`."""
        await self._run(self._forget, list(accounts))

    def _forget(self, accounts: list[str]) -> None:
        with self._db:
            self._db.executemany(
                "DELETE FROM transactions WHERE account = ?", [(a,) for a in accounts]
            )

    # --- categories set by hand ---------------------------------------------------------

    async def async_overrides(self) -> dict[str, str]:
        """{namespaced transaction key: category}."""
        return await self._run(self._overrides)

    def _overrides(self) -> dict[str, str]:
        return dict(self._db.execute("SELECT key, category FROM category_overrides").fetchall())

    async def async_set_override(self, key: str, category: str | None) -> None:
        """Set one transaction's category, or clear it with None."""
        await self._run(self._set_override, key, category)

    def _set_override(self, key: str, category: str | None) -> None:
        with self._db:
            if category is None:
                self._db.execute("DELETE FROM category_overrides WHERE key = ?", (key,))
            else:
                self._db.execute(
                    "INSERT OR REPLACE INTO category_overrides (key, category) VALUES (?, ?)",
                    (key, category),
                )

    # --- the amount chosen to save this period -----------------------------------------

    async def async_savings_choice(self) -> tuple[str, float] | None:
        """(first day of the period it is for, net amount to have saved in it)."""
        return await self._run(self._savings_choice)

    def _savings_choice(self) -> tuple[str, float] | None:
        row = self._db.execute("SELECT period_start, target FROM savings_choice").fetchone()
        return None if row is None else (row["period_start"], row["target"])

    async def async_set_savings_choice(self, choice: tuple[str, float] | None) -> None:
        """Replace it, or clear it with None."""
        await self._run(self._set_savings_choice, choice)

    def _set_savings_choice(self, choice: tuple[str, float] | None) -> None:
        with self._db:
            self._db.execute("DELETE FROM savings_choice")
            if choice is not None:
                self._db.execute(
                    "INSERT INTO savings_choice (period_start, target) VALUES (?, ?)", choice
                )

    # --- the amounts chosen for the paydays to come --------------------------------------

    async def async_payday_amounts(self) -> dict[str, float]:
        """{ISO date of the payday: what to save on it}."""
        return await self._run(self._payday_amounts)

    def _payday_amounts(self) -> dict[str, float]:
        return dict(self._db.execute("SELECT payday, amount FROM savings_payday").fetchall())

    async def async_set_payday_amount(
        self, payday: str, amount: float | None, instead_of: str | None = None
    ) -> None:
        """Set or clear it; `instead_of` is the day it was kept for when the payday moved."""
        await self._run(self._set_payday_amount, payday, amount, instead_of)

    def _set_payday_amount(self, payday: str, amount: float | None, instead_of: str | None) -> None:
        with self._db:
            self._db.execute(
                "DELETE FROM savings_payday WHERE payday IN (?, ?)", (payday, instead_of)
            )
            if amount is not None:
                self._db.execute(
                    "INSERT INTO savings_payday (payday, amount) VALUES (?, ?)", (payday, amount)
                )

    # --- questions answered with no ----------------------------------------------------

    async def async_declined(self) -> set[str]:
        """Their ids. The table is named after the first kind there was."""
        return await self._run(self._declined)

    def _declined(self) -> set[str]:
        return {row["id"] for row in self._db.execute("SELECT id FROM not_own")}

    async def async_decline(self, question: str) -> None:
        await self._run(self._decline, question)

    def _decline(self, question: str) -> None:
        with self._db:
            self._db.execute("INSERT OR REPLACE INTO not_own (id) VALUES (?)", (question,))

    # --- the day budget as it was ------------------------------------------------------

    async def async_budgets(self) -> dict[str, float]:
        """{ISO date: the day budget that applied that day}."""
        return await self._run(self._budgets)

    def _budgets(self) -> dict[str, float]:
        return dict(self._db.execute("SELECT date, budget FROM budget_history").fetchall())

    async def async_set_budget(self, day: str, budget: float) -> None:
        await self._run(self._set_budget, day, budget)

    def _set_budget(self, day: str, budget: float) -> None:
        with self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO budget_history (date, budget) VALUES (?, ?)", (day, budget)
            )

    async def async_plans(self) -> dict[str, tuple[float, bool]]:
        """{ISO date a pay period started: its plan per day, and whether that is final}."""
        return await self._run(self._plans)

    def _plans(self) -> dict[str, tuple[float, bool]]:
        rows = self._db.execute("SELECT start, per_day, settled FROM period_plans").fetchall()
        return {row["start"]: (row["per_day"], bool(row["settled"])) for row in rows}

    async def async_set_plan(self, start: str, per_day: float, settled: bool) -> None:
        await self._run(self._set_plan, start, per_day, settled)

    def _set_plan(self, start: str, per_day: float, settled: bool) -> None:
        with self._db:
            self._db.execute(
                "INSERT INTO period_plans (start, per_day, settled) VALUES (?, ?, ?) ON CONFLICT (start) "
                "DO UPDATE SET per_day = excluded.per_day, settled = excluded.settled WHERE NOT settled",
                (start, per_day, settled),
            )

    async def async_budget_basis(self) -> str | None:
        """The fingerprint of the settings the kept budgets were worked out with."""
        return await self._run(self._budget_basis)

    def _budget_basis(self) -> str | None:
        row = self._db.execute("SELECT basis FROM budget_basis").fetchone()
        return None if row is None else row["basis"]

    async def async_set_budget_basis(self, basis: str, drop_from: str | None = None) -> None:
        """Replace it, and forget the budgets from `drop_from` on, in one go."""
        await self._run(self._set_budget_basis, basis, drop_from)

    def _set_budget_basis(self, basis: str, drop_from: str | None) -> None:
        with self._db:
            self._db.execute("DELETE FROM budget_basis")
            self._db.execute("INSERT INTO budget_basis (basis) VALUES (?)", (basis,))
            if drop_from is not None:
                self._db.execute("DELETE FROM budget_history WHERE date >= ?", (drop_from,))
