"""Enable Banking coordinator: sync a bank's accounts and derive the finance sensors.

One coordinator per bank entry. It reads the bank at most every `update_hours`
(PSD2 lets banks refuse more than 4 unattended reads a day), keeps transactions in
the database every bank entry shares (store.py) and its read stamps and balances in
a private `.storage` file, so a restart doesn't spend that budget again, and
re-derives the sensors without a bank read at midnight and when payday changes.

Errors keep the last good data on screen, with `last_error` set.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import asyncio
import copy
import hashlib
import logging
import re
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ServiceValidationError,
)
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from . import bankquery, banklogic, goal, merchants, payday
from .store import FILENAME, Rows, TransactionStore
from .const import (
    BANK_DOCS_URL,
    BANK_HISTORY_DAYS,
    BANK_MAX_PERIODS,
    BANK_STORAGE_VERSION,
    CONF_ACCOUNTS,
    CONF_KIND,
    CONF_APPLICATION_ID,
    CONF_PRIVATE_KEY,
    CONF_SESSION_ID,
    CONF_VALID_UNTIL,
    DEFAULT_BUDGET_PATTERN,
    DEFAULT_DECEMBER_DAY,
    DEFAULT_DECEMBER_WEEKDAY,
    DEFAULT_FIXED_CATEGORIES,
    DEFAULT_HOLIDAY_COUNTRY,
    DEFAULT_PAYDAY_DAY,
    DEFAULT_PAYDAY_ENTITY,
    DEFAULT_PAYDAY_SHIFT,
    DEFAULT_PLAN_ENTITY,
    DEFAULT_UPDATE_HOURS,
    DOMAIN,
    ISSUE_CONSENT_EXPIRING,
    ISSUE_KEY_REJECTED,
    KIND_BANK,
    MIN_REFRESH_GAP_S,
    NO_SAVINGS_ACCOUNT,
    OPT_BUDGET_PATTERN,
    OPT_DECEMBER_DAY,
    OPT_DECEMBER_WEEKDAY,
    OPT_FIXED_CATEGORIES,
    OPT_GOAL_AMOUNT,
    OPT_GOAL_DATE,
    OPT_HOLIDAY_COUNTRY,
    OPT_HOUSEHOLD_INCOME,
    OPT_OWN_IBANS,
    OPT_PAYDAY_DAY,
    OPT_PAYDAY_ENTITY,
    OPT_PAYDAY_SHIFT,
    OPT_PLAN_ENTITY,
    OPT_RULES,
    OPT_SALARY_KEYWORDS,
    OPT_SAVINGS_ACCOUNT,
    OPT_SAVINGS_BALANCE_ENTITY,
    OPT_SAVINGS_PATTERN,
    OPT_STORE_BRANDS,
    OPT_UPDATE_HOURS,
    REAUTH_BEFORE_DAYS,
)
from .enablebanking import (
    MAX_TRANSACTION_PAGES,
    EnableBankingAuthError,
    EnableBankingClient,
    EnableBankingError,
    EnableBankingKeyRejected,
    EnableBankingRateLimited,
    load_private_key,
)

_LOGGER = logging.getLogger(__name__)

# Wallets depend on helpers (plan, budgets, savings balance) we don't track one by one.
REDERIVE_EVERY = timedelta(minutes=5)

AVERAGE_PERIODS = 6  # complete periods the goal's averages look at
HOLIDAY_YEARS = (-2, 12)  # years around this one whose holidays are loaded


def account_key(account: dict[str, Any]) -> str:
    """Stable account id: `uid` changes with every session, the identification hash
    doesn't, so entities survive a re-authorisation. Never a readable IBAN."""
    if hashed := account.get("identification_hash"):
        return str(hashed)
    if number := account_iban(account):
        return f"iban:{hashlib.sha256(number.encode()).hexdigest()[:16]}"
    return str(account.get("uid"))


def account_iban(account: dict[str, Any]) -> str | None:
    return banklogic.iban((account.get("account_id") or {}).get("iban"))


def account_label(account: dict[str, Any]) -> str:
    """`Betaalrekening ···1234`: a name plus the last 4 of the IBAN, never the whole IBAN."""
    # Not `details` or `name`: some banks put the holder's name there.
    name = account.get("product") or "Account"
    return f"{name} {tail}" if (tail := account_tail(account)) else name


def issue_id(kind: str, entry: ConfigEntry) -> str:
    return f"{kind}_{entry.entry_id}"


# --- what the bank entries share --------------------------------------------------

BANKS = "banks"  # hass.data[DOMAIN] key


@dataclass(slots=True)
class Banks:
    """The database every bank entry shares, open while one of them is loaded."""

    db: TransactionStore
    coordinators: dict[str, BankCoordinator] = field(default_factory=dict)
    unsub_stop: CALLBACK_TYPE | None = None


async def async_banks(hass: HomeAssistant) -> Banks:
    """The shared state; the first caller opens the database."""
    domain = hass.data.setdefault(DOMAIN, {})
    if (banks := domain.get(BANKS)) is not None:
        return banks
    banks = domain[BANKS] = Banks(TransactionStore(hass.config.path(FILENAME)))

    async def on_stop(_: Event) -> None:
        banks.unsub_stop = None
        await _async_close(hass, banks)

    banks.unsub_stop = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, on_stop)
    await banks.db.async_open()
    return banks


async def async_release(hass: HomeAssistant, entry_id: str | None) -> None:
    """An entry is done with the database; the last one closes it."""
    if (banks := hass.data.get(DOMAIN, {}).get(BANKS)) is None:
        return
    banks.coordinators.pop(entry_id or "", None)
    if not banks.coordinators:
        if banks.unsub_stop is not None:
            banks.unsub_stop()
        await _async_close(hass, banks)


async def _async_close(hass: HomeAssistant, banks: Banks) -> None:
    if hass.data.get(DOMAIN, {}).get(BANKS) is banks:
        hass.data[DOMAIN].pop(BANKS)
        await banks.db.async_close()


async def async_remove_bank(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop the stored transactions and close the session (revokes the consent
    where the bank allows). Accounts another bank entry also links stay."""
    if (coordinator := getattr(entry, "runtime_data", None)) is not None:
        coordinator._closed = True
    await Store(hass, BANK_STORAGE_VERSION, f"{DOMAIN}.bank.{entry.entry_id}").async_remove()
    others = {
        account_key(a)
        for other in hass.config_entries.async_entries(DOMAIN)
        if other.entry_id != entry.entry_id and other.data.get(CONF_KIND) == KIND_BANK
        for a in other.data.get(CONF_ACCOUNTS) or []
    }
    banks = await async_banks(hass)
    try:
        await banks.db.async_forget(
            {account_key(a) for a in entry.data.get(CONF_ACCOUNTS) or []} - others
        )
    finally:
        await async_release(hass, None)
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


def account_tail(account: dict[str, Any]) -> str:
    """`···1234`, or empty without an IBAN."""
    number = account_iban(account) or ""
    return f"···{number[-4:]}" if len(number) >= 4 else ""


def default_savings_account(accounts: list[dict[str, Any]]) -> str:
    for account in accounts:
        if account.get("cash_account_type") == "SVGS":
            return account_key(account)
    return NO_SAVINGS_ACCOUNT


@dataclass(slots=True)
class BankData:
    """Everything the sensors show, derived from the cache."""

    period_start: date
    period_end: date
    categories: dict[str, dict[str, Any]]
    balances: dict[str, tuple[float, str]]
    savings: dict[str, Any] | None
    extra_income_total: float
    currency: str
    last_sync: datetime | None
    last_error: str | None
    valid_until: datetime | None
    period: payday.Period | None = None
    employer: str | None = None
    mode: str | None = None  # "goal" | "plan" | None (no budget to spend against)
    wallet_today: dict[str, Any] | None = None
    wallet_week: dict[str, Any] | None = None
    goal: dict[str, Any] | None = None
    periods_seen: int = 0  # salary periods in the history


@dataclass(slots=True)
class _View:
    """What the last derivation worked from; the queries read it too."""

    today: date
    pairs: list[tuple[str, banklogic.Classified]]  # (account key, classified)
    period: payday.Period
    bounds: list[tuple[date, date]]  # up to BANK_MAX_PERIODS, oldest first, the last ends today
    rows: list[dict[str, Any]]  # periods_table over `bounds`
    flows: list[tuple[date, float]]  # into the goal's savings account
    by_day: dict[date, float]  # variable spending
    fixed: set[str]
    flex: set[str]


@dataclass(slots=True)
class _Plan:
    mode: str | None = None
    wallet_today: dict[str, Any] | None = None
    wallet_week: dict[str, Any] | None = None
    goal: dict[str, Any] | None = None


def payday_rule(options: Mapping[str, Any]) -> payday.PaydayRule:
    return payday.PaydayRule(
        day=int(options.get(OPT_PAYDAY_DAY, DEFAULT_PAYDAY_DAY)),
        shift=options.get(OPT_PAYDAY_SHIFT, DEFAULT_PAYDAY_SHIFT),
        december_day=int(options.get(OPT_DECEMBER_DAY, DEFAULT_DECEMBER_DAY)),
        december_weekday=options.get(OPT_DECEMBER_WEEKDAY, DEFAULT_DECEMBER_WEEKDAY),
    )


def holiday_check(country: str, year: int) -> payday.HolidayCheck:
    """The public holidays of `country` around `year`. Loads the country's
    calendar and its translations from disk: run it in the executor."""
    import holidays  # noqa: PLC0415

    first, last = HOLIDAY_YEARS
    try:
        calendar = holidays.country_holidays(
            country, years=range(year + first, year + last + 1), expand=False
        )
    except NotImplementedError:
        _LOGGER.warning("No public holidays known for %s; only weekends move a payday", country)
        return payday.no_holidays
    return calendar.__contains__


class BankCoordinator(DataUpdateCoordinator[BankData]):
    """Syncs one Enable Banking session and derives the finance sensors."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, db: TransactionStore) -> None:
        hours = int(entry.options.get(OPT_UPDATE_HOURS, DEFAULT_UPDATE_HOURS))
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} bank {entry.title}",
            update_interval=timedelta(hours=hours),
            always_update=False,
        )
        self._interval = timedelta(hours=hours)
        self._store: Store[dict[str, Any]] = Store(
            hass, BANK_STORAGE_VERSION, f"{DOMAIN}.bank.{entry.entry_id}", private=True
        )
        self._cache: dict[str, Any] = {}  # read stamps, balances, extra income
        self._db = db
        self._transactions: dict[str, Rows] = {}  # per account, as in the database
        self._client: EnableBankingClient | None = None
        self._force_next = False
        self._sync_lock = asyncio.Lock()
        self._reauth_started = False
        self._closed = False  # set when the entry is removed: don't write its store again
        self._cancelled: set[str] = set()
        self.last_error: str | None = None
        self._unsubs: list[CALLBACK_TYPE] = []

        options = entry.options
        self.options_snapshot = dict(options)
        self.rules, self.categories = banklogic.parse_rules(
            options.get(OPT_RULES, banklogic.DEFAULT_RULES)
        )
        self.salary_keywords = banklogic.parse_keywords(
            options.get(OPT_SALARY_KEYWORDS, banklogic.DEFAULT_SALARY_KEYWORDS)
        )
        self.accounts: list[dict[str, Any]] = list(entry.data.get(CONF_ACCOUNTS) or [])
        self._account_keys = {account_key(a) for a in self.accounts}
        self.savings_key: str = options.get(
            OPT_SAVINGS_ACCOUNT, default_savings_account(self.accounts)
        )
        self.own_ibans = {n for a in self.accounts if (n := account_iban(a))} | {
            n
            for text in banklogic.parse_keywords(options.get(OPT_OWN_IBANS, ""))
            if (n := banklogic.iban(text))
        }
        self._by_key = {account_key(a): a for a in self.accounts}
        linked = account_iban(self._by_key.get(self.savings_key) or {})
        self.savings_ibans = frozenset({linked} if linked else ())
        self.savings_keys = frozenset(
            {self.savings_key} if self.savings_key.startswith(merchants.SAVINGS_PREFIX) else ()
        )
        self.fixed_categories = [
            c
            for c in options.get(OPT_FIXED_CATEGORIES, DEFAULT_FIXED_CATEGORIES)
            if c in self.categories
        ]
        self.payday_rule = payday_rule(options)
        self.holiday_country = str(
            options.get(OPT_HOLIDAY_COUNTRY) or hass.config.country or DEFAULT_HOLIDAY_COUNTRY
        )
        self._is_holiday: payday.HolidayCheck = payday.no_holidays
        # The options flow checks both; a broken value from elsewhere falls back.
        try:
            self.brands = merchants.parse_brands(
                options.get(OPT_STORE_BRANDS, merchants.DEFAULT_STORE_BRANDS)
            )
        except merchants.BrandsError as err:
            _LOGGER.warning("Store brands ignored: %s", err)
            self.brands = merchants.STORE_BRANDS
        try:
            self.savings_pattern = merchants.compile_savings_pattern(
                options.get(OPT_SAVINGS_PATTERN) or merchants.DEFAULT_SAVINGS_PATTERN
            )
        except (re.error, ValueError) as err:
            _LOGGER.warning("Savings account pattern ignored: %s", err)
            self.savings_pattern = merchants.SAVINGS_RE
        self.query_accounts = {
            key: bankquery.Account(
                key,
                account_label(a),
                uid=str(a.get("uid") or ""),
                iban=(a.get("account_id") or {}).get("iban") or "",
            )
            for key, a in self._by_key.items()
        }
        self._view: _View | None = None

    # --- lifecycle ---------------------------------------------------------------

    async def async_setup(self) -> None:
        """Load the cache and the key; wire the network-free re-derivations."""
        self._cache = await self._store.async_load() or {}
        self._cache.setdefault("accounts", {})
        self._cache.setdefault(
            "extra_income", {"since": dt_util.now().date().isoformat(), "total": 0.0, "seen": {}}
        )
        await self._async_load_transactions()
        key = await self.hass.async_add_executor_job(
            load_private_key, self.config_entry.data[CONF_PRIVATE_KEY]
        )
        self._client = EnableBankingClient(
            async_get_clientsession(self.hass), self.config_entry.data[CONF_APPLICATION_ID], key
        )
        ir.async_delete_issue(self.hass, DOMAIN, issue_id(ISSUE_KEY_REJECTED, self.config_entry))
        self._is_holiday = await self.hass.async_add_executor_job(
            holiday_check, self.holiday_country, dt_util.now().year
        )
        self._unsubs.append(
            async_track_time_change(self.hass, self._rederive, hour=0, minute=0, second=10)
        )
        self._unsubs.append(
            async_track_time_interval(
                self.hass, self._rederive, REDERIVE_EVERY, cancel_on_shutdown=True
            )
        )
        payday_entity = self.config_entry.options.get(OPT_PAYDAY_ENTITY, DEFAULT_PAYDAY_ENTITY)
        if payday_entity:
            self._unsubs.append(
                async_track_state_change_event(self.hass, [payday_entity], self._payday_changed)
            )
        if plan_entity := self.config_entry.options.get(OPT_PLAN_ENTITY, DEFAULT_PLAN_ENTITY):
            self._unsubs.append(
                async_track_state_change_event(self.hass, [plan_entity], self._rederive)
            )

    async def _async_load_transactions(self) -> None:
        """Move transactions out of the cache of earlier versions, then read them."""
        accounts = self._cache["accounts"]
        moved = {key: e.pop("transactions") for key, e in accounts.items() if "transactions" in e}
        for key, rows in moved.items():
            await self._db.async_apply(key, rows)
        if moved:
            await self._store.async_save(self._cache)
            _LOGGER.info("Moved the stored transactions of %s into %s", self.config_entry.title, FILENAME)
        self._transactions = await self._db.async_load(self._account_keys)

    @callback
    def async_shutdown_listeners(self) -> None:
        while self._unsubs:
            self._unsubs.pop()()

    @property
    def client(self) -> EnableBankingClient | None:
        return self._client

    async def async_force_refresh(self) -> None:
        """Read the bank now (the bank_refresh service), at most once an hour."""
        if (last := self._last_read()) is not None:
            wait = timedelta(seconds=MIN_REFRESH_GAP_S) - (dt_util.utcnow() - last)
            if wait > timedelta(0):
                minutes = max(1, round(wait.total_seconds() / 60))
                raise ServiceValidationError(
                    f"{self.config_entry.title} was read less than an hour ago and banks "
                    f"allow about 4 reads a day. Try again in {minutes} min."
                )
        self._force_next = True
        await self.async_refresh()

    @callback
    def _payday_changed(self, event: Event[EventStateChangedData]) -> None:
        # Attribute-only updates (a busy sensor) don't move the period.
        old, new = event.data["old_state"], event.data["new_state"]
        if (old and old.state, old and old.attributes.get("day")) != (
            new and new.state,
            new and new.attributes.get("day"),
        ):
            self._rederive()

    @callback
    def _rederive(self, *_: Any) -> None:
        # Not async_set_updated_data: that would reset the sync timer.
        if self.data is not None:
            self.data = self._derive()
            self.async_update_listeners()

    # --- sync ----------------------------------------------------------------------

    def _stamp(self, key: str) -> datetime | None:
        raw = self._cache.get(key)
        return dt_util.parse_datetime(raw) if isinstance(raw, str) else None

    def _last_sync(self) -> datetime | None:
        return self._stamp("last_sync")

    def _last_read(self) -> datetime | None:
        """The last time the bank was asked, answered or not."""
        return max(
            (t for t in (self._stamp("last_sync"), self._stamp("last_attempt")) if t),
            default=None,
        )

    def _wait(self) -> timedelta:
        """Between reads: `update_hours`, or an hour while nothing was ever read."""
        if self._last_sync() is None:
            return timedelta(seconds=MIN_REFRESH_GAP_S)
        return self._interval

    def _due(self) -> bool:
        last = self._last_read()
        if self._force_next or last is None:
            return True
        # A little slack so the scheduled refresh isn't skipped by a few seconds.
        return dt_util.utcnow() - last >= self._wait() - timedelta(minutes=10)

    def _schedule_next(self) -> None:
        """Next read a wait after the last one, also across restarts."""
        last = self._last_read()
        remaining = self._wait() if last is None else self._wait() - (dt_util.utcnow() - last)
        self.update_interval = max(remaining, timedelta(minutes=10))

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
            if not has_data:
                raise ConfigEntryAuthFailed(self.last_error) from err
            _LOGGER.warning("%s; showing the last data until you re-authorise", self.last_error)
            self._start_reauth()
        except EnableBankingKeyRejected as err:
            self.last_error = f"Enable Banking refuses the application key: {err}"
            self._create_issue(ISSUE_KEY_REJECTED)
            if not has_data:
                raise ConfigEntryError(self.last_error) from err
            _LOGGER.error("%s", self.last_error)
        except EnableBankingRateLimited as err:
            self.last_error = f"Bank rate limit reached, showing the last data: {err}"
            _LOGGER.warning("%s", self.last_error)
        except EnableBankingError as err:
            self.last_error = str(err)
            _LOGGER.warning("Bank sync failed, showing the last data: %s", err)
        else:
            self.last_error = warning

    async def _sync(self) -> str | None:
        """Read every account; returns a warning for a partial read."""
        assert self._client is not None
        # Saved before the first request: a reload mid-read must not read again.
        self._cache["last_attempt"] = dt_util.utcnow().isoformat()
        await self._store.async_save(self._cache)
        today = dt_util.now().date()
        stored = self._cache["accounts"]
        # Accounts that left the session (a re-auth with fewer accounts) are dropped,
        # so they can't keep counting.
        for gone in set(stored) - self._account_keys:
            stored.pop(gone)
        syncable = [a for a in self.accounts if a.get("uid")]
        failures: list[EnableBankingError] = []
        incomplete = 0
        self._cancelled = set()
        try:
            for account in syncable:
                try:
                    complete = await self._sync_account(
                        stored, account["uid"], account_key(account), today
                    )
                except (EnableBankingAuthError, EnableBankingKeyRejected, EnableBankingRateLimited):
                    raise  # every further call fails the same way, or spends the budget
                except EnableBankingError as err:
                    # One closed or failing account shouldn't keep the others stale.
                    failures.append(err)
                else:
                    incomplete += not complete
            if len(failures) < len(syncable):
                self._count_extra_income()
                self._cache["last_sync"] = dt_util.utcnow().isoformat()
        finally:
            if not self._closed:
                await self._store.async_save(self._cache)
        if failures:
            raise failures[0]
        if incomplete:
            return (
                f"Stopped after {MAX_TRANSACTION_PAGES} pages of transactions on "
                f"{incomplete} account(s); older history may be missing"
            )
        return None

    async def _sync_account(
        self, stored: dict[str, Any], uid: str, key: str, today: date
    ) -> bool:
        assert self._client is not None
        entry = stored.setdefault(key, {})
        # Per account: one that failed for a while catches up from its own last
        # good read, and one added at a re-auth starts with full history.
        last_ok = dt_util.parse_date(entry.get("last_ok") or "") if entry.get("synced") else None
        date_from, longest = banklogic.fetch_window(today, last_ok, BANK_HISTORY_DAYS)
        balances = await self._client.get_balances(uid)
        raws, complete = await self._client.get_transactions(
            uid, date_from=date_from, date_to=today, longest=longest
        )
        if (picked := banklogic.pick_balance(balances)) is not None:
            entry["balance"], entry["currency"] = picked
        rows, cancelled = banklogic.read_batch(raws)
        gone = await self._db.async_apply(key, rows, cancelled)
        stored = self._transactions.setdefault(key, {})
        stored.update(rows)
        for tx_key in gone:
            stored.pop(tx_key, None)
        self._cancelled |= {f"{key}:{k}" for k in gone}
        entry["synced"] = True
        entry["last_ok"] = today.isoformat()
        return complete

    def _count_extra_income(self) -> None:
        """Add newly seen extra income to the running total; take back cancelled ones."""
        extra = self._cache["extra_income"]
        seen: dict[str, list[Any]] = extra.setdefault("seen", {})
        total = float(extra.get("total", 0))
        for key in self._cancelled & seen.keys():
            total -= seen.pop(key)[1]
        for _, item in self._classified():
            key = item.key
            if item.kind == "extra_income" and item.tx["d"] >= extra["since"] and key not in seen:
                seen[key] = [item.tx["d"], item.tx["a"]]
                total += item.tx["a"]
        extra["total"] = round(total, 2)
        cutoff = (dt_util.now().date() - timedelta(days=BANK_HISTORY_DAYS)).isoformat()
        extra["seen"] = {k: v for k, v in seen.items() if v[0] >= cutoff}

    # --- consent -------------------------------------------------------------------

    def _check_consent(self) -> None:
        """A week before the consent ends: a Repairs entry and a re-auth flow."""
        valid_until = self.valid_until
        if valid_until is None:
            return
        if valid_until - dt_util.utcnow() > timedelta(days=REAUTH_BEFORE_DAYS):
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

    @property
    def session_id(self) -> str | None:
        return self.config_entry.data.get(CONF_SESSION_ID)

    # --- derive ----------------------------------------------------------------------

    def _payday(self) -> int:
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
        except (ValueError, OverflowError):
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

    def _number(self, entity_id: str | None) -> float | None:
        state = self.hass.states.get(entity_id) if entity_id else None
        try:
            return float(state.state) if state is not None else None
        except ValueError:
            return None

    def _plan_budgets(self, plan: str | None = None) -> dict[str, float] | None:
        """Per-period budget per category from the plan's helpers; None without a plan.

        `plan` names another plan than the one the plan helper is set to.
        """
        options = self.config_entry.options
        if plan is None:
            state = self.hass.states.get(options.get(OPT_PLAN_ENTITY, DEFAULT_PLAN_ENTITY) or "")
            if state is None or state.state in ("unknown", "unavailable", ""):
                return None
            plan = state.state
        pattern = options.get(OPT_BUDGET_PATTERN, DEFAULT_BUDGET_PATTERN)
        slug = banklogic.slug(plan)
        budgets = {
            category: value
            for category in self.categories
            if (value := self._number(pattern.format(category=category, plan=slug))) is not None
        }
        return budgets or None

    def _goal(
        self, today: date, amount: float | None = None, when: date | None = None
    ) -> goal.Goal | None:
        options = self.config_entry.options
        if amount is None:
            amount = float(options.get(OPT_GOAL_AMOUNT) or 0)
        if when is None:
            when = dt_util.parse_date(str(options.get(OPT_GOAL_DATE) or ""))
        if amount <= 0 or when is None or when <= today:
            return None
        return goal.Goal(amount, when)

    def _checking_items(self) -> list[tuple[str, str, dict[str, Any]]]:
        """(account key, namespaced key, transaction) outside the linked savings account."""
        return [
            (acc_key, f"{acc_key}:{tx_key}", tx)
            for acc_key, rows in self._transactions.items()
            if acc_key != self.savings_key and acc_key in self._account_keys
            for tx_key, tx in rows.items()
        ]

    def savings_accounts(self) -> dict[str, tuple[str, str]]:
        """Own savings accounts the transfers name: {option value: (name, number)}."""
        txs = [tx for _, _, tx in self._checking_items()]
        return merchants.savings_accounts(txs, self.savings_pattern)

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
        accounts = [
            {
                "key": key,
                "name": account.get("product") or "Account",
                "number": account_tail(account),
                "type": account.get("cash_account_type"),
                "balance": (cache.get(key) or {}).get("balance"),
                "currency": (cache.get(key) or {}).get("currency", account.get("currency")),
                "linked": True,
                "savings_goal": key == self.savings_key,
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
                "savings_goal": key == self.savings_key,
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

    def _classified(self) -> list[tuple[str, banklogic.Classified]]:
        """(account key, classified) for every non-savings transaction."""
        items = self._checking_items()
        account_of = {key: acc_key for acc_key, key, _ in items}
        classified = banklogic.classify(
            {key: tx for _, key, tx in items},
            rules=self.rules,
            categories=self.categories,
            own_ibans=self.own_ibans,
            salary_keywords=self.salary_keywords,
            savings_ibans=self.savings_ibans,
            savings_keys=self.savings_keys,
            savings_pattern=self.savings_pattern,
        )
        return [(account_of[item.key], item) for item in classified]

    def _derive(self) -> BankData:
        today = dt_util.now().date()
        pairs = self._classified()
        classified = [item for _, item in pairs]
        salaries = sorted((i for i in classified if i.kind == "salary"), key=lambda i: i.tx["d"])
        salary_days = [date.fromisoformat(i.tx["d"]) for i in salaries]
        period = payday.current_period(
            today,
            salary_days,
            override=self._override(),
            fallback_day=self._payday(),
            rule=self.payday_rule,
            is_holiday=self._is_holiday,
        )
        if period.from_salary:
            bounds = payday.period_bounds(payday.salary_starts(salary_days), today, BANK_MAX_PERIODS)
        else:
            bounds = payday.day_number_bounds(today, self._payday(), BANK_MAX_PERIODS)
        fixed = set(self.fixed_categories)
        flex = set(self.categories) - fixed - {goal.SAVINGS_CATEGORY}
        flows = self._savings_flows(classified)
        self._view = _View(
            today=today,
            pairs=pairs,
            period=period,
            bounds=bounds,
            rows=goal.periods_table(classified, bounds, fixed, flex, flows),
            flows=flows,
            by_day=goal.flex_by_day(classified, flex),
            fixed=fixed,
            flex=flex,
        )

        # A late salary keeps the period open past the predicted payday.
        start, end = period.start, max(period.next_payday, today + timedelta(days=1))
        accounts = self._cache.get("accounts", {})
        balances = {
            key: (entry["balance"], entry.get("currency", "EUR"))
            for key, entry in accounts.items()
            if key in self._account_keys and isinstance(entry.get("balance"), (int, float))
        }
        savings = None
        if self.savings_key != NO_SAVINGS_ACCOUNT and self.savings_key in accounts:
            savings = banklogic.savings_summary(self._transactions.get(self.savings_key) or {}, today)
            savings["balance"] = accounts[self.savings_key].get("balance")
        currency = next((c for _, c in balances.values()), "EUR")
        plan = self._plan(self._view)
        return BankData(
            period_start=start,
            period_end=end,
            categories=banklogic.category_totals(classified, self.categories, start, end),
            balances=balances,
            savings=savings,
            extra_income_total=float(self._cache["extra_income"].get("total", 0.0)),
            currency=currency,
            last_sync=self._last_sync(),
            last_error=self.last_error,
            valid_until=self.valid_until,
            period=period,
            employer=merchants.clean_name(salaries[-1].tx["shop"]) if salaries else None,
            mode=plan.mode,
            wallet_today=plan.wallet_today,
            wallet_week=plan.wallet_week,
            goal=plan.goal,
            periods_seen=len(bounds) if period.from_salary else 0,
        )

    def _savings_flows(self, classified: list[banklogic.Classified]) -> list[tuple[date, float]]:
        """(day, amount into the goal's savings account), from whichever side we can read."""
        if self.savings_key in self._by_key and self.savings_key in self._cache["accounts"]:
            txs = (self._transactions.get(self.savings_key) or {}).values()
            return [(date.fromisoformat(t["d"]), t["a"]) for t in txs]
        return [
            (date.fromisoformat(i.tx["d"]), -i.tx["a"]) for i in classified if i.kind == "savings"
        ]

    def _savings_balance(self) -> float | None:
        entry = self._cache.get("accounts", {}).get(self.savings_key) or {}
        if self.savings_key in self._by_key and isinstance(entry.get("balance"), (int, float)):
            return float(entry["balance"])
        return self._number(self.config_entry.options.get(OPT_SAVINGS_BALANCE_ENTITY))

    def _plan(
        self,
        view: _View,
        *,
        goal_amount: float | None = None,
        goal_date: date | None = None,
        plan: str | None = None,
    ) -> _Plan:
        """The wallets and the goal: goal mode with a goal and a savings balance,
        plan mode with the plan's budgets, else nothing to spend against."""
        today, period = view.today, view.period
        rows = view.rows[-(AVERAGE_PERIODS + 1) :]  # plus the running one
        budgets = self._plan_budgets(plan)
        balance = self._savings_balance()
        target = self._goal(today, goal_amount, goal_date)

        result = _Plan()
        budget: goal.Budget | None = None
        if target is not None and balance is not None:
            income = float(self.config_entry.options.get(OPT_HOUSEHOLD_INCOME) or 0)
            if income <= 0:
                income = goal.average_income(rows) or (rows[-1]["income"] if rows else 0.0)
            done = rows[:-1]
            if budgets:
                fixed_per_period = sum(v for c, v in budgets.items() if c in view.fixed)
            else:
                fixed_per_period = sum(r["fixed"] for r in done) / len(done) if done else 0.0
            inputs = goal.GoalInputs(
                balance=balance,
                saved_this_period=sum(a for d, a in view.flows if period.start <= d <= today),
                income=income,
                fixed=fixed_per_period,
            )
            budget, counts = goal.goal_budget(
                target, period, inputs, self.payday_rule, self._is_holiday
            )
            result.mode = "goal"
            result.goal = goal.goal_summary(
                target, budget, counts, inputs, today, view.by_day, goal.average_per_day(rows)
            )
        elif budgets:
            room = sum(v for c, v in budgets.items() if c in view.flex)
            horizon = max(period.next_payday, today + timedelta(days=1))
            budget = goal.Budget(room, period.start, horizon)
            result.mode = "plan"

        if budget is not None:
            result.wallet_today = goal.wallet_today(budget, today, view.by_day)
            result.wallet_week = goal.wallet_week(budget, today, view.by_day)
        return result

    # --- for the services and websocket commands ---------------------------------------

    def _current_view(self) -> _View:
        if self._view is None:
            raise ServiceValidationError(f"{self.config_entry.title} has no data yet")
        return self._view

    def budget_view(
        self,
        *,
        goal_amount: float | None = None,
        goal_date: date | None = None,
        plan: str | None = None,
        per_day: list[float] | None = None,
    ) -> dict[str, Any]:
        """The wallets and the goal, optionally for another goal or plan, with what-ifs."""
        view = self._current_view()
        if goal_date is not None and goal_date <= view.today:
            raise ServiceValidationError("goal_date must be after today")
        result = self._plan(view, goal_amount=goal_amount, goal_date=goal_date, plan=plan)
        return {
            "period": period_view(view.period, view.today),
            "mode": result.mode,
            "wallet_today": result.wallet_today,
            "wallet_week": result.wallet_week,
            "goal": result.goal,
            "what_if": goal.what_if(result.goal, per_day or []) if result.goal else [],
        }

    def periods_view(self, count: int) -> list[dict[str, Any]]:
        """The last `count` periods, oldest first; the running one ends today."""
        return copy.deepcopy(self._current_view().rows[-count:])

    def query_inputs(
        self,
    ) -> tuple[list[tuple[str, banklogic.Classified]], bankquery.Bounds, bankquery.QueryRules]:
        view = self._current_view()
        rules = bankquery.QueryRules(view.today, self.brands, self.query_accounts)
        return view.pairs, view.bounds, rules

    def transactions(
        self,
        start: date | None = None,
        end: date | None = None,
        *,
        account: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Classified transactions in [start, end], newest first."""
        lo = start.isoformat() if start else ""
        hi = end.isoformat() if end else "9999"
        out = []
        for acc_key, item in self._current_view().pairs:
            if not lo <= item.tx["d"] <= hi:
                continue
            known = self.query_accounts.get(acc_key) or bankquery.Account(acc_key, acc_key)
            if account and not known.matches(account):
                continue
            acc = self._by_key.get(acc_key) or {}
            out.append(
                {
                    "date": item.tx["d"],
                    "time": item.tx.get("t"),
                    "amount": item.tx["a"],
                    "shop": item.tx["shop"],
                    "name": merchants.clean_name(item.tx["shop"]),
                    "description": item.tx["text"],
                    "kind": item.kind,
                    "category": item.category,
                    "account": account_tail(acc) or None,
                    "account_name": acc.get("product"),
                }
            )
        out.sort(key=lambda t: (t["date"], t["time"] or ""), reverse=True)
        return out[:limit] if limit else out


def period_view(period: payday.Period, today: date) -> dict[str, Any]:
    """The pay period as the next-payday sensor and bank_budget show it."""
    return {
        "start": period.start.isoformat(),
        "next_payday": period.next_payday.isoformat(),
        "days": period.days(),
        "day": period.day(today),
        "days_left": period.days_left(today),
        "late": period.late,
        "override": period.override,
        "from_salary": period.from_salary,
    }
