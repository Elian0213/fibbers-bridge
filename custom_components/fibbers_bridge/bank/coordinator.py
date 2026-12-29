"""Enable Banking coordinator: sync a bank's accounts and derive the finance sensors.

One coordinator per bank entry. It reads the bank at the planned times of `reads.py`
(PSD2 lets banks refuse more than 4 unattended reads a day), keeps transactions in
the database every bank entry shares (store.py) and its read stamps and balances in
a private `.storage` file, so a restart doesn't spend that budget again, and
re-derives the sensors without a bank read at midnight and when payday changes.

Errors keep the last good data on screen, with `last_error` set.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import logging
import re
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from ..const import (
    BANK_DOCS_URL,
    BANK_HISTORY_DAYS,
    BANK_READS_PER_DAY,
    BANK_STORAGE_VERSION,
    CONF_ACCOUNTS,
    CONF_APPLICATION_ID,
    CONF_PRIVATE_KEY,
    CONF_SESSION_ID,
    CONF_VALID_UNTIL,
    DEFAULT_ALLOWANCE_DAY,
    DEFAULT_DECEMBER_DAY,
    DEFAULT_DECEMBER_WEEKDAY,
    DEFAULT_INCOME_AMOUNT,
    DEFAULT_PAYDAY_DAY,
    DEFAULT_PAYDAY_ENTITY,
    DEFAULT_PAYDAY_SHIFT,
    DEFAULT_UPDATE_HOURS,
    DOMAIN,
    ISSUE_CONSENT_EXPIRING,
    ISSUE_KEY_REJECTED,
    MIN_REFRESH_GAP_S,
    NO_SAVINGS_ACCOUNT,
    OPT_ACCOUNT_ROLES,
    OPT_ALLOWANCE_DAY,
    OPT_ALLOWANCE_MATCH,
    OPT_ALLOWANCE_PERSON,
    OPT_DECEMBER_DAY,
    OPT_DECEMBER_WEEKDAY,
    OPT_INCOME_AMOUNT,
    OPT_INCOME_MATCH,
    OPT_INCOME_MIN_GAP_DAYS,
    OPT_PAYDAY_DAY,
    OPT_PAYDAY_ENTITY,
    OPT_PAYDAY_SHIFT,
    OPT_PERSON_NAME,
    OPT_UPDATE_HOURS,
    REAUTH_BEFORE_DAYS,
)
from ..finance import (
    classify,
    income,
    merchants,
    payday,
    query,
    reads,
    transactions as txview,
    unbooked,
)
from ..finance.dates import made_on
from ..finance.household import Member, account_key, account_label, account_tail
from ..finance.kinds import DEFAULT_CURRENCY
from ..finance.rules import matches_any, split
from ..household.config import HouseholdConfig
from ..household.data import FinanceData, account_names, counting_bank
from .api import (
    MAX_TRANSACTION_PAGES,
    EnableBankingAuthError,
    EnableBankingClient,
    EnableBankingError,
    EnableBankingKeyRejected,
    EnableBankingRateLimited,
    load_private_key,
)
from .store import Rows

TIMER_SLACK = timedelta(minutes=1)

_LOGGER = logging.getLogger(__name__)


def issue_id(kind: str, entry: ConfigEntry) -> str:
    return f"{kind}_{entry.entry_id}"


async def async_remove_bank(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop the stored read stamps and close the session (revokes the consent
    where the bank allows)."""
    if (coordinator := getattr(entry, "runtime_data", None)) is not None:
        coordinator.closed = True
    await Store(hass, BANK_STORAGE_VERSION, f"{DOMAIN}.bank.{entry.entry_id}").async_remove()
    for kind in (ISSUE_CONSENT_EXPIRING, ISSUE_KEY_REJECTED):
        ir.async_delete_issue(hass, DOMAIN, issue_id(kind, entry))
    if not (session_id := entry.data.get(CONF_SESSION_ID)):
        return
    try:
        key = await hass.async_add_executor_job(load_private_key, entry.data[CONF_PRIVATE_KEY])
        client = EnableBankingClient(
            async_get_clientsession(hass), entry.data[CONF_APPLICATION_ID], key
        )
        await client.delete_session(session_id)
    except Exception as err:  # noqa: BLE001 - best effort; the session expires anyway
        _LOGGER.info("Could not close the Enable Banking session (it ends on its own): %s", err)


@dataclass(slots=True)
class BankData:
    """Everything the sensors show, derived from the cache."""

    period_start: date  # the household's period (this entry's own before that is known)
    period_end: date
    balances: dict[str, tuple[float, str]]
    extra_income_total: float
    currency: str
    last_sync: datetime | None
    complete_until: date | None  # the last day every current account has all payments of
    done_on: date | None  # today, once the day budget doesn't wait for this bank any more
    new_payments: int | None  # how many the last read brought
    unbooked: dict[str, unbooked.Open | None]  # per account; None when it isn't known
    emptied: frozenset[str]  # the last read said 0, which `balances` has once a second one says so
    read_at: dict[str, datetime]  # per account, the last good read
    last_error: str | None
    valid_until: datetime | None
    needs_approval: bool  # someone has to approve at the bank again
    period: payday.Period | None = None
    employer: str | None = None
    periods_seen: int = 0  # salary periods in the history
    recent: dict[str, list[dict[str, Any]]] = field(
        default_factory=dict
    )  # per account, newest first


@dataclass(slots=True)
class _View:
    """What the last derivation worked from; the household and bank_transactions read it."""

    today: date
    pairs: list[tuple[str, classify.Classified]]  # (account key, classified)
    period: payday.Period


def payday_rule(options: Mapping[str, Any]) -> payday.PaydayRule:
    return payday.PaydayRule(
        day=int(options.get(OPT_PAYDAY_DAY, DEFAULT_PAYDAY_DAY)),
        shift=options.get(OPT_PAYDAY_SHIFT, DEFAULT_PAYDAY_SHIFT),
        december_day=int(options.get(OPT_DECEMBER_DAY, DEFAULT_DECEMBER_DAY)),
        december_weekday=options.get(OPT_DECEMBER_WEEKDAY, DEFAULT_DECEMBER_WEEKDAY),
    )


def income_rules(
    options: Mapping[str, Any], person: str, salary: list[str], rule: payday.PaydayRule, amount: str
) -> tuple[income.IncomeRule, ...]:
    """This entry's salary, and its allowance when one is set."""
    gap = int(options.get(OPT_INCOME_MIN_GAP_DAYS) or payday.MIN_PERIOD_DAYS)
    rules = [income.IncomeRule(person, tuple(salary), rule, "salary", gap, amount)]
    if allowance := split(options.get(OPT_ALLOWANCE_MATCH, "")):
        rules.append(
            income.IncomeRule(
                str(options.get(OPT_ALLOWANCE_PERSON) or person),
                tuple(allowance),
                payday.PaydayRule(
                    day=int(options.get(OPT_ALLOWANCE_DAY, DEFAULT_ALLOWANCE_DAY)), shift="none"
                ),
                "allowance",
                gap,
                amount,
            )
        )
    return tuple(rules)


class BankCoordinator(DataUpdateCoordinator[BankData]):
    """Syncs one Enable Banking session and derives the finance sensors."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: BankConfigEntry, data: FinanceData) -> None:
        hours = int(entry.options.get(OPT_UPDATE_HOURS, DEFAULT_UPDATE_HOURS))
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} bank {entry.title}",
            update_interval=timedelta(hours=DEFAULT_UPDATE_HOURS),  # until _schedule_next
            always_update=False,
        )
        self._hours = None if hours == DEFAULT_UPDATE_HOURS else hours  # None: the planned times
        self._spread = reads.spread(entry.entry_id)
        self._store: Store[dict[str, Any]] = Store(
            hass, BANK_STORAGE_VERSION, f"{DOMAIN}.bank.{entry.entry_id}", private=True
        )
        self._cache: dict[str, Any] = {}  # read stamps, balances, extra income
        self._finance = data
        self._db = data.db
        self._transactions: dict[str, Rows] = {}  # per account, as in the database
        self._client: EnableBankingClient | None = None
        self._force_next = False
        self._sync_lock = asyncio.Lock()
        self._reauth_started = False
        self.closed = False  # set when the entry is removed: don't write its store again
        self.done_at_start: date | None = None  # `done_on` of what was stored, before any read
        self._cancelled: set[str] = set()
        self._new = 0  # payments this read brought
        self.last_error: str | None = None
        self._unsubs: list[CALLBACK_TYPE] = []

        options = entry.options
        self.options_snapshot = dict(options)
        self.salary_keywords = list(
            split(options.get(OPT_INCOME_MATCH, classify.DEFAULT_SALARY_KEYWORDS))
        )
        self.person = str(options.get(OPT_PERSON_NAME) or entry.title)
        self.accounts: list[dict[str, Any]] = list(entry.data.get(CONF_ACCOUNTS) or [])
        # Not a set: everything is added up in this order, the same at every start.
        self._account_keys = dict.fromkeys(map(account_key, self.accounts)).keys()
        self.payday_rule = payday_rule(options)
        self.income_amount = str(options.get(OPT_INCOME_AMOUNT, DEFAULT_INCOME_AMOUNT))
        self.income_rules = income_rules(
            options, self.person, self.salary_keywords, self.payday_rule, self.income_amount
        )
        self.member = Member(
            entry_id=entry.entry_id,
            person=self.person,
            accounts=tuple(self.accounts),
            roles=dict(options.get(OPT_ACCOUNT_ROLES) or {}),
            income_keywords=tuple(k for rule in self.income_rules for k in rule.keywords),
        )
        self._by_key = {account_key(a): a for a in self.accounts}
        self.query_accounts = {
            key: query.Account(
                key,
                account_label(a),
                uid=str(a.get("uid") or ""),
                iban=(a.get("account_id") or {}).get("iban") or "",
            )
            for key, a in self._by_key.items()
        }
        self._view: _View | None = None
        self._sorted = {savings: classify.Sorted() for savings in (False, True)}
        self._shown = {key: txview.Shown() for key in self._account_keys}
        self.keys_by_id: dict[str, str] = {}  # transaction item id → namespaced key
        self._outcome: tuple[str, str | None] = ("error", None)  # the last read: status, message
        self._account_rows: dict[str, list[dict[str, Any]]] = {}  # per account, newest first

    # --- the household's settings ---------------------------------------------------

    @property
    def _settings(self) -> HouseholdConfig:
        return self._finance.config or HouseholdConfig()

    @property
    def brands(self) -> merchants.Brands:
        return self._settings.brands

    @property
    def savings_pattern(self) -> re.Pattern[str]:
        return self._settings.savings_pattern

    # --- lifecycle ---------------------------------------------------------------

    async def async_setup(self) -> None:
        """Load the cache and the key; wire the network-free re-derivations."""
        self._cache = await self._store.async_load() or {}
        self._cache.setdefault("accounts", {})
        self._cache.setdefault(
            "extra_income", {"since": dt_util.now().date().isoformat(), "total": 0.0, "seen": {}}
        )
        self.done_at_start = self._done_on()
        self._transactions = await self._db.async_load(self._account_keys)
        key = await self.hass.async_add_executor_job(
            load_private_key, self.config_entry.data[CONF_PRIVATE_KEY]
        )
        self._client = EnableBankingClient(
            async_get_clientsession(self.hass), self.config_entry.data[CONF_APPLICATION_ID], key
        )
        ir.async_delete_issue(self.hass, DOMAIN, issue_id(ISSUE_KEY_REJECTED, self.config_entry))
        self._unsubs.append(
            async_track_time_change(self.hass, self.rederive, hour=0, minute=0, second=10)
        )
        payday_entity = self.config_entry.options.get(OPT_PAYDAY_ENTITY, DEFAULT_PAYDAY_ENTITY)
        if payday_entity:
            self._unsubs.append(
                async_track_state_change_event(self.hass, [payday_entity], self._payday_changed)
            )

    @callback
    def async_shutdown_listeners(self) -> None:
        while self._unsubs:
            self._unsubs.pop()()

    async def async_force_refresh(self) -> dict[str, Any]:
        """Read the bank now (the bank_refresh service), at most once an hour, and
        say what happened: `read`, `skipped_hourly_limit`, `refused` (the bank or
        Enable Banking said no: rate limit, consent, key) or `error`."""
        result: dict[str, Any] = {
            "entry_id": self.config_entry.entry_id,
            "title": self.config_entry.title,
        }
        if (last := self._last_read()) is not None:
            wait = timedelta(seconds=MIN_REFRESH_GAP_S) - (dt_util.utcnow() - last)
            if wait > timedelta(0):
                minutes = max(1, round(wait.total_seconds() / 60))
                return {
                    **result,
                    "status": "skipped_hourly_limit",
                    "message": f"{self.config_entry.title} was read less than an hour ago and banks "
                    f"allow about 4 reads a day. Try again in {minutes} min.",
                    "retry_in_min": minutes,
                    "reads_today": self.reads_today(),
                }
        if self._full():
            return {
                **result,
                "status": "refused",
                "message": f"{self.config_entry.title} had its {BANK_READS_PER_DAY} reads today, "
                "and banks refuse more. Try again tomorrow.",
                "reads_today": self.reads_today(),
            }
        self._force_next = True
        self._outcome = ("error", None)
        await self.async_refresh()
        status, message = self._outcome
        return {**result, "status": status, "message": message, "reads_today": self.reads_today()}

    def reads_today(self) -> dict[str, int]:
        """{account key: reads of it today}; banks allow about 4 a day per account."""
        known = self._cache.get("reads") or {}
        if known.get("date") != dt_util.now().date().isoformat():
            return {key: 0 for key in self._account_keys}
        return {key: int(known.get("counts", {}).get(key, 0)) for key in self._account_keys}

    def _full(self) -> bool:
        """Whether today had all the reads banks allow."""
        return max(self.reads_today().values(), default=0) >= BANK_READS_PER_DAY

    def _count_read(self, key: str, today: date) -> None:
        known = self._cache.setdefault("reads", {})
        if known.get("date") != today.isoformat():
            known.clear()
            known.update({"date": today.isoformat(), "counts": {}})
        known["counts"][key] = known["counts"].get(key, 0) + 1

    @callback
    def _payday_changed(self, event: Event[EventStateChangedData]) -> None:
        # Attribute-only updates (a busy sensor) don't move the period.
        old, new = event.data["old_state"], event.data["new_state"]
        if (old and old.state, old and old.attributes.get("day")) != (
            new and new.state,
            new and new.attributes.get("day"),
        ):
            self.rederive()

    def stored(self, account: str) -> Rows:
        """One account's transactions as stored."""
        return self._transactions.get(account) or {}

    def is_holiday(self, day: date) -> bool:
        return self._finance.holiday(day) is not None

    @property
    def view(self) -> _View | None:
        """What the last derivation worked from; None before the first."""
        return self._view

    @callback
    def rederive(self, *_: Any) -> None:
        """Derive again from what's stored, without reading the bank. Not
        async_set_updated_data: that would reset the sync timer."""
        if self.data is not None:
            self.data = self._derive()
            self.async_update_listeners()

    # --- sync ----------------------------------------------------------------------

    def _stamp(self, key: str) -> datetime | None:
        raw = self._cache.get(key)
        return dt_util.parse_datetime(raw) if isinstance(raw, str) else None

    def _last_sync(self) -> datetime | None:
        return self._stamp("last_sync")

    def _read_at(self, key: str) -> datetime | None:
        """The last good read of an account, in local time; a day without a time is its midnight.
        0.10.1 kept the day in `last_ok` and the time in `last_ok_at`."""
        entry = self._cache.get("accounts", {}).get(key, {})
        last, at = entry.get("last_ok") or "", entry.get("last_ok_at") or ""
        moment = dt_util.parse_datetime(at if at[:10] == last else last)
        return dt_util.as_local(moment) if moment else None

    def _current(self) -> set[str]:
        """The accounts that are read and spent from: nobody spends from a savings account."""
        savings = self._finance.home.keys("savings") | {self._goal_account}
        keys = {account_key(a) for a in self.accounts if a.get("uid")}
        return keys - savings or keys

    def _complete_until(self) -> date | None:
        """The last day all its current accounts have every payment of. One that keeps failing
        holds it back, unlike `last_sync`."""
        booked = self._stamp("booked_at")
        found = [self._read_at(key) for key in self._current()]
        read = [moment for moment in found if moment]
        if not read or len(read) < len(found):
            return None
        days = {
            lot.day for key in self._current() if (one := self._unbooked(key)) for lot in one.lots
        }
        return min(
            reads.complete_until(
                moment,
                booked and dt_util.as_local(booked),
                waiting=moment.date() - timedelta(days=1) in days,
            )
            for moment in read
        )

    def _done_on(self) -> date | None:
        """Today, once every current account was read after `BOOKED_BY`, or no read of today is
        still to come that can: the login is over, or today's last one was."""
        now = dt_util.now()
        read = [self._read_at(key) for key in self._current()]
        noon = datetime.combine(now.date(), reads.BOOKED_BY, now.tzinfo)
        planned = self._next_read()
        done = (
            (bool(read) and all(moment and moment >= noon for moment in read))
            or self._login_over()
            or (planned is not None and dt_util.as_local(planned).date() > now.date())
        )
        return now.date() if done else None

    def _login_over(self) -> bool:
        """Whether the bank refused this login, until a new one, or its consent has ended."""
        ended = self.valid_until is not None and self.valid_until <= dt_util.utcnow()
        return ended or self._refused()

    def _refused(self) -> bool:
        until = self.config_entry.data.get(CONF_VALID_UNTIL)
        return "refused" in self._cache and self._cache["refused"] == until

    def _ends_soon(self) -> bool:
        until = self.valid_until
        return until is not None and until - dt_util.utcnow() <= timedelta(days=REAUTH_BEFORE_DAYS)

    def _needs_approval(self) -> bool:
        """Not when the key was refused: approving again doesn't help then. A refusal kept
        without a reason waits for the next read."""
        return self._ends_soon() or (self._refused() and self._cache.get("refused_key") is False)

    def _unbooked(self, key: str) -> unbooked.Open | None:
        entry = self._cache.get("accounts", {}).get(key, {})
        return unbooked.still_open(
            entry.get("unbooked"), entry.get("pending_out", ()), dt_util.now().date()
        )

    def _note_booked(self, started: datetime) -> None:
        """Write down the first read of a day that has a payment booked that day and made before
        it: the bank has done its booking. Transfers of the night are made on the day itself."""
        today = started.date().isoformat()
        if (known := self._stamp("booked_at")) and dt_util.as_local(known).date() == started.date():
            return
        for key in self._current():
            read = self._read_at(key)
            if read is None or read < started:
                continue
            if any(tx["d"] == today and made_on(tx) < today for tx in self.stored(key).values()):
                self._cache["booked_at"] = started.isoformat()
                return

    def _last_read(self) -> datetime | None:
        """The last time the bank was asked, answered or not."""
        return max(
            (t for t in (self._stamp("last_sync"), self._stamp("last_attempt")) if t),
            default=None,
        )

    def _next_read(self) -> datetime | None:
        """When to read again, also across restarts; None: now, it was never asked. An hour
        after a try while nothing was ever read."""
        if (last := self._last_read()) is None:
            return None
        if self._last_sync() is None and not self._full():
            return last + reads.READ_GAP
        # A day that is over can't be full.
        return reads.next_read(
            dt_util.as_local(last), self._spread, hours=self._hours, full=self._full()
        )

    def _due(self) -> bool:
        planned = self._next_read()
        # A little slack: the timer can be a second early.
        return self._force_next or planned is None or dt_util.utcnow() >= planned - TIMER_SLACK

    def _schedule_next(self) -> None:
        planned = self._next_read()
        wait = reads.READ_GAP if planned is None else planned - dt_util.utcnow()
        self.update_interval = max(wait, TIMER_SLACK)

    async def _async_update_data(self) -> BankData:
        self._check_consent()
        if self._due():
            self._force_next = False
            await self._async_read_bank()
        self._schedule_next()
        return self._derive()

    async def _async_read_bank(self) -> None:
        has_data = bool(self._cache.get("last_sync"))
        try:
            async with self._sync_lock:
                warning = await self._sync()
        except EnableBankingAuthError as err:
            self.last_error = f"The bank no longer accepts this connection: {err}"
            self._outcome = ("refused", self.last_error)
            if not has_data:
                raise ConfigEntryAuthFailed(self.last_error) from err
            _LOGGER.warning("%s; showing the last data until you re-authorise", self.last_error)
            self._start_reauth()
        except EnableBankingKeyRejected as err:
            self.last_error = f"Enable Banking refuses the application key: {err}"
            self._outcome = ("refused", self.last_error)
            self._create_issue(ISSUE_KEY_REJECTED)
            if not has_data:
                raise ConfigEntryError(self.last_error) from err
            _LOGGER.error("%s", self.last_error)
        except EnableBankingRateLimited as err:
            self.last_error = f"Bank rate limit reached, showing the last data: {err}"
            self._outcome = ("refused", self.last_error)
            _LOGGER.warning("%s", self.last_error)
        except EnableBankingError as err:
            self.last_error = str(err)
            self._outcome = ("error", self.last_error)
            _LOGGER.warning("Bank sync failed, showing the last data: %s", err)
        else:
            self.last_error = warning
            self._outcome = ("read", warning)

    async def _sync(self) -> str | None:
        """Read every account; returns a warning for a partial read."""
        assert self._client is not None
        # Saved before the first request: a reload mid-read must not read again.
        self._cache["last_attempt"] = dt_util.utcnow().isoformat()
        await self._store.async_save(self._cache)
        started = dt_util.now()
        today = started.date()
        stored = self._cache["accounts"]
        # Accounts that left the session (a re-auth with fewer accounts) are dropped,
        # so they can't keep counting.
        for gone in set(stored) - self._account_keys:
            stored.pop(gone)
        syncable = [a for a in self.accounts if a.get("uid")]
        failures: list[EnableBankingError] = []
        incomplete = 0
        self._new = 0
        self._cancelled = set()
        try:
            for account in syncable:
                try:
                    complete = await self._sync_account(
                        stored, account["uid"], account_key(account), today
                    )
                except (EnableBankingAuthError, EnableBankingKeyRejected) as err:
                    self._cache["refused"] = self.config_entry.data.get(CONF_VALID_UNTIL)
                    self._cache["refused_key"] = isinstance(err, EnableBankingKeyRejected)
                    raise  # every further call fails the same way
                except EnableBankingRateLimited:
                    raise  # every further call spends the budget
                except EnableBankingError as err:
                    # One closed or failing account shouldn't keep the others stale.
                    failures.append(err)
                else:
                    incomplete += not complete
            if len(failures) < len(syncable):
                self._count_extra_income()
                self._note_booked(started)
                self._cache["last_sync"] = dt_util.utcnow().isoformat()
                self._cache["new_payments"] = self._new
                self._cache.pop("refused", None)
                self._cache.pop("refused_key", None)
        finally:
            if not self.closed:
                await self._store.async_save(self._cache)
        if failures:
            raise failures[0]
        if incomplete:
            return (
                f"Stopped after {MAX_TRANSACTION_PAGES} pages of transactions on "
                f"{incomplete} account(s); older history may be missing"
            )
        return None

    async def _sync_account(self, stored: dict[str, Any], uid: str, key: str, today: date) -> bool:
        assert self._client is not None
        entry = stored.setdefault(key, {})
        # Per account: one that failed for a while catches up from its own last
        # good read, and one added at a re-auth starts with full history.
        last_ok = read.date() if entry.get("synced") and (read := self._read_at(key)) else None
        read_at = dt_util.now()
        date_from, longest = classify.fetch_window(today, last_ok, BANK_HISTORY_DAYS)
        self._count_read(key, today)
        balances = await self._client.get_balances(uid)
        raws, complete = await self._client.get_transactions(
            uid, date_from=date_from, date_to=today, longest=longest
        )
        picked = classify.pick_balance(balances)
        # For a few minutes a bank said 0 for accounts that aren't empty: believe it the second time.
        zero = picked is not None and picked[0] == 0 and bool(entry.get("balance"))
        if picked is not None and (not zero or entry.get("zero")):
            entry["balance"], entry["currency"], _ = picked
        entry["zero"] = zero
        entry["pending"] = classify.pending(raws)
        entry["pending_out"] = classify.pending_out(raws)
        rows, cancelled = classify.read_batch(raws)
        gone = await self._db.async_apply(key, rows, cancelled)
        # Another bank that links this account can have deleted it from the database first.
        gone |= cancelled
        stored = self._transactions.setdefault(key, {})
        self._new += len(rows.keys() - stored.keys())
        stored.update(rows)
        for tx_key in gone:
            stored.pop(tx_key, None)
        self._cancelled |= {f"{key}:{k}" for k in gone}
        amount, _, kind = picked or (None, None, None)
        entry["unbooked"] = unbooked.after_read(
            entry.get("unbooked"), stored, amount, kind, read_at, whole=complete
        )
        entry["synced"] = True
        entry["last_ok"] = read_at.isoformat()
        entry.pop("last_ok_at", None)
        return complete

    def _count_extra_income(self) -> None:
        """Add newly seen extra income to the running total; take back cancelled ones.
        On an account another bank counts, it's seen for 0: the total stays what it
        was, and nothing old is added should this bank take the account over."""
        extra = self._cache["extra_income"]
        seen: dict[str, list[Any]] = extra.setdefault("seen", {})
        total = float(extra.get("total", 0))
        for key in self._cancelled & seen.keys():
            total -= seen.pop(key)[1]
        counted = {
            a
            for a in self._account_keys
            if counting_bank(self.hass, a) == self.config_entry.entry_id
        }
        for account, item in self._classified():
            key = item.key
            if item.kind == "extra_income" and item.tx["d"] >= extra["since"] and key not in seen:
                amount = item.tx["a"] if account in counted else 0.0
                seen[key] = [item.tx["d"], amount]
                total += amount
        extra["total"] = round(total, 2)
        cutoff = (dt_util.now().date() - timedelta(days=BANK_HISTORY_DAYS)).isoformat()
        extra["seen"] = {k: v for k, v in seen.items() if v[0] >= cutoff}

    # --- consent -------------------------------------------------------------------

    def _check_consent(self) -> None:
        """A week before the consent ends: a Repairs entry and a re-auth flow."""
        valid_until = self.valid_until
        if valid_until is None:
            return
        if not self._ends_soon():
            ir.async_delete_issue(
                self.hass, DOMAIN, issue_id(ISSUE_CONSENT_EXPIRING, self.config_entry)
            )
            return
        self._create_issue(
            ISSUE_CONSENT_EXPIRING, date=dt_util.as_local(valid_until).date().isoformat()
        )
        if not self._reauth_started:
            _LOGGER.info("Bank access ends %s; asking to re-authorise", valid_until.date())
        self._start_reauth()

    def _start_reauth(self) -> None:
        if not self._reauth_started:
            self._reauth_started = True
            self.config_entry.async_start_reauth(self.hass)

    def _create_issue(self, kind: str, **placeholders: str) -> None:
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id(kind, self.config_entry),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING
            if kind == ISSUE_CONSENT_EXPIRING
            else ir.IssueSeverity.ERROR,
            translation_key=kind,
            translation_placeholders={"bank": self.config_entry.title, **placeholders},
            learn_more_url=BANK_DOCS_URL,
        )

    @property
    def valid_until(self) -> datetime | None:
        raw = self.config_entry.data.get(CONF_VALID_UNTIL)
        return dt_util.parse_datetime(raw) if isinstance(raw, str) else None

    # --- derive ----------------------------------------------------------------------

    def payday_day(self) -> int:
        """The payday's day number while no salary is known: the helper's, else the option."""
        options = self.config_entry.options
        fallback = int(options.get(OPT_PAYDAY_DAY, DEFAULT_PAYDAY_DAY))
        entity_id = options.get(OPT_PAYDAY_ENTITY, DEFAULT_PAYDAY_ENTITY)
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state in ("unknown", "unavailable", ""):
            return fallback
        if isinstance(day := state.attributes.get("day"), int):
            return day
        # A timestamp sensor: take the day in local time, not UTC.
        if (moment := dt_util.parse_datetime(state.state)) is not None and moment.tzinfo:
            return dt_util.as_local(moment).day
        if (parsed := dt_util.parse_date(state.state[:10])) is not None:
            return parsed.day
        try:
            day = int(float(state.state))
        except ValueError, OverflowError:
            return fallback
        return day if 1 <= day <= 31 else fallback

    def _override(self) -> date | None:
        """A full date in the payday entity: the override for the salary-based period."""
        entity_id = self.config_entry.options.get(OPT_PAYDAY_ENTITY, DEFAULT_PAYDAY_ENTITY)
        if not entity_id or not entity_id.startswith(("input_datetime.", "sensor.")):
            return None
        if (state := self.hass.states.get(entity_id)) is None:
            return None
        if (moment := dt_util.parse_datetime(state.state)) is not None and moment.tzinfo:
            return dt_util.as_local(moment).date()
        return dt_util.parse_date(state.state[:10])

    def _checking_items(self, *, savings: bool = False) -> list[tuple[str, str, dict[str, Any]]]:
        """(account key, namespaced key, transaction) outside the savings accounts,
        or with `savings` only in them."""
        keys = self._finance.home.keys("savings") | {self._goal_account}
        return [
            (acc_key, f"{acc_key}:{tx_key}", tx)
            for acc_key, rows in self._transactions.items()
            if (acc_key in keys) == savings and acc_key in self._account_keys
            for tx_key, tx in rows.items()
        ]

    @property
    def _goal_account(self) -> str | None:
        return self._settings.savings_account

    def savings_accounts(self) -> dict[str, tuple[str, str]]:
        """Own savings accounts the transfers name: {option value: (name, number)}."""
        txs = [tx for _, _, tx in self._checking_items()]
        return merchants.savings_accounts(txs, self.savings_pattern)

    def savings_numbers(self) -> dict[str, str]:
        """{id: account number} of the unlinked savings accounts the transfers name."""
        return merchants.savings_numbers(
            [tx for _, _, tx in self._checking_items()], self.savings_pattern
        )

    def savings_choices(self) -> dict[str, str]:
        """{option value: label}: no account, the linked accounts, unlinked savings accounts."""
        txs = [tx for _, _, tx in self._checking_items()]
        return {
            NO_SAVINGS_ACCOUNT: "—",
            **{key: account_label(a) for key, a in self._by_key.items()},
            **merchants.savings_candidates(txs, self.savings_pattern),
        }

    def accounts_view(self) -> dict[str, Any]:
        """Accounts with balances, and which one holds the goal; no full IBANs."""
        cache = self._cache.get("accounts", {})
        home = self._finance.home
        accounts = [
            {
                "key": key,
                "name": account.get("product") or "Account",
                "number": account_tail(account),
                "type": account.get("cash_account_type"),
                "balance": (cache.get(key) or {}).get("balance"),
                "currency": (cache.get(key) or {}).get("currency", account.get("currency")),
                "linked": True,
                "savings_goal": key == self._goal_account,
                "role": known.role if (known := home.account(key)) else self.member.role(account),
                "person": known.person if known else None,
            }
            for key, account in self._by_key.items()
        ]
        accounts.extend(
            {
                "key": key,
                "name": name,
                "number": number,
                "type": "SVGS",
                "balance": None,
                "currency": None,
                "linked": False,
                "savings_goal": key == self._goal_account,
                "role": "savings",
                "person": None,
            }
            for key, (name, number) in self.savings_accounts().items()
        )
        last_sync = self._last_sync()
        return {
            "entry_id": self.config_entry.entry_id,
            "bank": self.config_entry.title,
            "accounts": accounts,
            "last_sync": last_sync.isoformat() if last_sync else None,
        }

    def _classified(self, *, savings: bool = False) -> list[tuple[str, classify.Classified]]:
        """(account key, classified) for every non-savings transaction, or with
        `savings` for the linked savings accounts' own."""
        items = self._checking_items(savings=savings)
        account_of = {key: acc_key for acc_key, key, _ in items}
        home = self._finance.home
        classified = classify.classify(
            {key: tx for _, key, tx in items},
            rules=self._settings.rules,
            own_ibans=home.own_ibans,
            salary_keywords=list(home.income_keywords or self.salary_keywords),
            savings_ibans=home.savings_ibans,
            savings_keys=home.savings_keys,
            savings_pattern=self.savings_pattern,
            own_names=self._settings.own_names,
            own_people=self._settings.own_people,
            known=self._sorted[savings],
        )
        overrides = self._finance.overrides
        if overrides and not savings:
            classified = [
                classify.override(item, overrides[item.key]) if item.key in overrides else item
                for item in classified
            ]
        return [(account_of[item.key], income.when_booked(item)) for item in classified]

    def _own_income(
        self, classified: Iterable[classify.Classified], today: date
    ) -> tuple[income.Income | None, str | None]:
        """This entry's own salary, and who paid the last one. Regular income is anyone's salary
        or allowance; this entry's period is its own salary."""
        salaries = sorted(
            (
                i.tx
                for i in classified
                if i.kind == "salary" and matches_any(i.tx, self.salary_keywords)
            ),
            key=lambda tx: tx["d"],
        )
        own = income.expected(self.income_rules[0], salaries, today, self.is_holiday)
        if own is None or not own.starts:
            return own, None
        # Holiday pay and an expense claim are salary by their keyword, but start no period.
        paid = [tx for tx in salaries if tx["d"] == own.starts[-1].isoformat()]
        last = max(paid, key=lambda tx: tx["a"], default=None)
        return own, merchants.clean_name(last["shop"]) if last else None

    def _balances(self) -> dict[str, tuple[float, str]]:
        return {
            key: (entry["balance"], entry.get("currency", DEFAULT_CURRENCY))
            for key, entry in self._cache.get("accounts", {}).items()
            if key in self._account_keys and isinstance(entry.get("balance"), (int, float))
        }

    def _show(
        self,
        pairs: Iterable[tuple[str, classify.Classified]],
        balances: Mapping[str, tuple[float, str]],
        currency: str,
    ) -> None:
        """Every account's payments as the cards show them."""
        names = account_names(self.hass)
        by_account: dict[str, list[tuple[str, classify.Classified]]] = {
            k: [] for k in self._account_keys
        }
        for acc_key, item in pairs:
            by_account[acc_key].append((acc_key, item))
        self._account_rows, self.keys_by_id = {}, {}
        for key, items in by_account.items():
            rows = self._shown[key].rows(items, names, balances.get(key, (0.0, currency))[1])
            self.keys_by_id.update((row["id"], item.key) for row, (_, item) in zip(rows, items))
            self._account_rows[key] = txview.newest_first(rows)

    def _derive(self) -> BankData:
        today = dt_util.now().date()
        pairs = self._classified()
        own, employer = self._own_income((item for _, item in pairs), today)
        salary_days = list(own.starts) if own else []
        period = payday.current_period(
            today,
            salary_days,
            override=self._override(),
            fallback_day=self.payday_day(),
            rule=own.payday if own else self.payday_rule,
            is_holiday=self.is_holiday,
        )
        self._view = _View(today=today, pairs=pairs, period=period)

        # The household's period when it's known, else this entry's own; a late
        # salary keeps it open past the predicted payday.
        shared = self._finance.period or period
        balances = self._balances()
        currency = next((c for _, c in balances.values()), DEFAULT_CURRENCY)
        self._show([*pairs, *self._classified(savings=True)], balances, currency)
        accounts = self._cache.get("accounts", {})
        return BankData(
            period_start=shared.start,
            period_end=shared.last_day(today) + timedelta(days=1),
            balances=balances,
            extra_income_total=float(self._cache["extra_income"].get("total", 0.0)),
            currency=currency,
            last_sync=self._last_sync(),
            complete_until=self._complete_until(),
            done_on=self._done_on(),
            new_payments=self._cache.get("new_payments"),
            unbooked={key: self._unbooked(key) for key in self._by_key},
            emptied=frozenset(key for key in self._by_key if accounts.get(key, {}).get("zero")),
            read_at={key: moment for key in self._by_key if (moment := self._read_at(key))},
            last_error=self.last_error,
            valid_until=self.valid_until,
            needs_approval=self._needs_approval(),
            period=period,
            employer=employer,
            periods_seen=len(payday.salary_starts(salary_days)) if period.from_salary else 0,
            recent={key: txview.recent(rows) for key, rows in self._account_rows.items()},
        )

    def pending(self) -> dict[str, Any]:
        """The payments the last read had that weren't booked, over every account."""
        accounts = self._cache.get("accounts", {})
        found = [
            known for key in self._account_keys if (known := accounts.get(key, {}).get("pending"))
        ]
        return {
            "count": sum(one["count"] for one in found),
            "fields": sorted({name for one in found for name in one["fields"]}),
        }

    def balance_kinds(self) -> list[dict[str, Any]]:
        """Per account the type of balance the bank gives, and whether what isn't booked is known."""
        states = [
            self._cache.get("accounts", {}).get(key, {}).get("unbooked") for key in self._by_key
        ]
        return [
            {
                "type": state["kind"],
                "unbooked_known": state["last"] is not None,
                "reads": len(state["reads"]),
            }
            for state in states
            if state
        ]

    # --- for the services and websocket commands ---------------------------------------

    def account_transactions(self, account: str) -> list[dict[str, Any]]:
        """One account's transactions as the cards show them, newest first."""
        return self._account_rows.get(account, [])

    def transactions(
        self, start: date | None, end: date, *, account: str | None = None
    ) -> list[dict[str, Any]]:
        """Every account's transactions in [start, end] as the cards show them."""
        lo, hi = (start.isoformat() if start else ""), end.isoformat()
        return [
            row
            for key, rows in self._account_rows.items()
            if not account
            or (self.query_accounts.get(key) or query.Account(key, key)).matches(account)
            for row in rows
            if lo <= row["date"] <= hi
        ]


type BankConfigEntry = ConfigEntry[BankCoordinator]
