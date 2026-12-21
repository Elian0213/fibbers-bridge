"""Enable Banking coordinator: sync a bank's accounts and derive the finance sensors.

One coordinator per bank entry. It reads the bank at most every `update_hours`
(PSD2 lets banks refuse more than 4 unattended reads a day), keeps transactions in
the database every bank entry shares (store.py) and its read stamps and balances in
a private `.storage` file, so a restart doesn't spend that budget again, and
re-derives the sensors without a bank read at midnight and when payday changes.

Errors keep the last good data on screen, with `last_error` set.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import logging
import re
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from ..const import (
    BANK_DOCS_URL,
    BANK_HISTORY_DAYS,
    BANK_STORAGE_VERSION,
    CONF_ACCOUNTS,
    CONF_APPLICATION_ID,
    CONF_PRIVATE_KEY,
    CONF_SESSION_ID,
    CONF_VALID_UNTIL,
    DEFAULT_ALLOWANCE_DAY,
    DEFAULT_DECEMBER_DAY,
    DEFAULT_DECEMBER_WEEKDAY,
    DEFAULT_HOLIDAY_COUNTRY,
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
    OPT_HOLIDAY_COUNTRY,
    OPT_INCOME_AMOUNT,
    OPT_INCOME_MATCH,
    OPT_INCOME_MIN_GAP_DAYS,
    OPT_PAYDAY_DAY,
    OPT_PAYDAY_ENTITY,
    OPT_PAYDAY_SHIFT,
    OPT_PERSON_NAME,
    OPT_SAVINGS_ACCOUNT,
    OPT_UPDATE_HOURS,
    REAUTH_BEFORE_DAYS,
)
from ..finance import categories, classify, income, merchants, payday, query, transactions as txview
from ..finance.household import (
    Household,
    Member,
    account_key,
    account_label,
    account_tail,
    default_savings_account,
)
from ..finance.kinds import DEFAULT_CURRENCY
from ..finance.redact import redact
from .api import (
    MAX_TRANSACTION_PAGES,
    EnableBankingAuthError,
    EnableBankingClient,
    EnableBankingError,
    EnableBankingKeyRejected,
    EnableBankingRateLimited,
    load_private_key,
)
from .settings import settings
from .store import FILENAME, Rows, TransactionStore

_LOGGER = logging.getLogger(__name__)

HOLIDAY_YEARS = (-2, 12)  # years around this one whose holidays are loaded


def issue_id(kind: str, entry: ConfigEntry) -> str:
    return f"{kind}_{entry.entry_id}"


HOUSEHOLD = "household"  # hass.data[DOMAIN] key
HOUSEHOLD_PERIOD = "household_period"  # the household's pay period, once known
OVERRIDES = "overrides"  # hass.data[DOMAIN] key: {namespaced key: category} set by hand


def household(hass: HomeAssistant) -> Household:
    return hass.data.get(DOMAIN, {}).get(HOUSEHOLD) or Household()


async def async_remove_bank(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop the stored read stamps and close the session (revokes the consent
    where the bank allows)."""
    if (coordinator := getattr(entry, "runtime_data", None)) is not None:
        coordinator._closed = True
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

    period_start: date
    period_end: date
    categories: dict[str, dict[str, Any]]
    balances: dict[str, tuple[float, str]]
    extra_income_total: float
    currency: str
    last_sync: datetime | None
    last_error: str | None
    valid_until: datetime | None
    period: payday.Period | None = None
    employer: str | None = None
    periods_seen: int = 0  # salary periods in the history
    recent: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # per account, newest first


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
    options: Mapping[str, Any], person: str, salary: list[str], rule: payday.PaydayRule
) -> tuple[income.IncomeRule, ...]:
    """This entry's salary, and its allowance when one is set."""
    gap = int(options.get(OPT_INCOME_MIN_GAP_DAYS) or payday.MIN_PERIOD_DAYS)
    amount = options.get(OPT_INCOME_AMOUNT, DEFAULT_INCOME_AMOUNT)
    rules = [income.IncomeRule(person, tuple(salary), rule, "salary", gap, amount)]
    if allowance := classify.parse_keywords(options.get(OPT_ALLOWANCE_MATCH, "")):
        rules.append(
            income.IncomeRule(
                str(options.get(OPT_ALLOWANCE_PERSON) or person),
                tuple(allowance),
                payday.PaydayRule(day=int(options.get(OPT_ALLOWANCE_DAY, DEFAULT_ALLOWANCE_DAY)), shift="none"),
                "allowance",
                gap,
                amount,
            )
        )
    return tuple(rules)


def holiday_names(country: str, year: int, lang: str | None = None) -> Callable[[date], str | None]:
    """The name of a public holiday of `country` around `year`, or None, in `lang`
    (`en`, `nl`) when the calendar has it, else its own language. Loads the
    country's calendar and its translations from disk: run it in the executor."""
    import holidays  # noqa: PLC0415

    first, last = HOLIDAY_YEARS
    years = range(year + first, year + last + 1)
    try:
        calendar = holidays.country_holidays(country, years=years, expand=False)
    except NotImplementedError:
        _LOGGER.warning("No public holidays known for %s; only weekends move a payday", country)
        return lambda _: None
    if lang and (wanted := categories.holiday_language(lang, tuple(calendar.supported_languages))):
        if wanted != calendar.default_language:
            calendar = holidays.country_holidays(country, years=years, expand=False, language=wanted)
    return calendar.get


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
        self.sensor_categories = list(settings(hass).categories)  # the category sensors it set up
        self.salary_keywords = classify.parse_keywords(
            options.get(OPT_INCOME_MATCH, classify.DEFAULT_SALARY_KEYWORDS)
        )
        self.person = str(options.get(OPT_PERSON_NAME) or entry.title)
        self.accounts: list[dict[str, Any]] = list(entry.data.get(CONF_ACCOUNTS) or [])
        self._account_keys = {account_key(a) for a in self.accounts}
        self.savings_key: str = options.get(
            OPT_SAVINGS_ACCOUNT, default_savings_account(self.accounts)
        )
        self.payday_rule = payday_rule(options)
        self.income_rules = income_rules(options, self.person, self.salary_keywords, self.payday_rule)
        self.member = Member(
            entry_id=entry.entry_id,
            person=self.person,
            accounts=tuple(self.accounts),
            roles=dict(options.get(OPT_ACCOUNT_ROLES) or {}),
            savings_account=self.savings_key,
            income_keywords=tuple(k for rule in self.income_rules for k in rule.keywords),
        )
        self._by_key = {account_key(a): a for a in self.accounts}
        self.holiday_country = str(
            options.get(OPT_HOLIDAY_COUNTRY) or hass.config.country or DEFAULT_HOLIDAY_COUNTRY
        )
        self.holiday_name: Callable[[date], str | None] = lambda _: None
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
        self.keys_by_id: dict[str, str] = {}  # transaction item id → namespaced key
        self._outcome: tuple[str, str | None] = ("error", None)  # the last read: status, message
        self._names = txview.Names()
        self._account_rows: dict[str, list[dict[str, Any]]] = {}  # per account, newest first

    # --- the household's settings ---------------------------------------------------

    @property
    def rules(self) -> list[classify.Rule]:
        return settings(self.hass).rules

    @property
    def categories(self) -> list[str]:
        return settings(self.hass).categories

    @property
    def brands(self) -> merchants.Brands:
        return settings(self.hass).brands

    @property
    def savings_pattern(self) -> re.Pattern[str]:
        return settings(self.hass).savings_pattern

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
        self.holiday_name = await self.hass.async_add_executor_job(
            holiday_names, self.holiday_country, dt_util.now().year, settings(self.hass).language
        )
        self._unsubs.append(
            async_track_time_change(self.hass, self._rederive, hour=0, minute=0, second=10)
        )
        payday_entity = self.config_entry.options.get(OPT_PAYDAY_ENTITY, DEFAULT_PAYDAY_ENTITY)
        if payday_entity:
            self._unsubs.append(
                async_track_state_change_event(self.hass, [payday_entity], self._payday_changed)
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

    async def async_force_refresh(self) -> dict[str, Any]:
        """Read the bank now (the bank_refresh service), at most once an hour, and
        say what happened: `read`, `skipped_hourly_limit`, `refused` (the bank or
        Enable Banking said no: rate limit, consent, key) or `error`."""
        result: dict[str, Any] = {"entry_id": self.config_entry.entry_id, "title": self.config_entry.title}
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
        self._force_next = True
        self._outcome = ("error", None)
        await self.async_refresh()
        status, message = self._outcome
        return {**result, "status": status, "message": message, "reads_today": self.reads_today()}

    def reads_today(self) -> dict[str, int]:
        """{account key: reads of it today}; banks allow about 4 a day per account."""
        reads = self._cache.get("reads") or {}
        if reads.get("date") != dt_util.now().date().isoformat():
            return {key: 0 for key in self._account_keys}
        return {key: int(reads.get("counts", {}).get(key, 0)) for key in self._account_keys}

    def _count_read(self, key: str, today: date) -> None:
        reads = self._cache.setdefault("reads", {})
        if reads.get("date") != today.isoformat():
            reads.clear()
            reads.update({"date": today.isoformat(), "counts": {}})
        reads["counts"][key] = reads["counts"].get(key, 0) + 1

    @callback
    def _payday_changed(self, event: Event[EventStateChangedData]) -> None:
        # Attribute-only updates (a busy sensor) don't move the period.
        old, new = event.data["old_state"], event.data["new_state"]
        if (old and old.state, old and old.attributes.get("day")) != (
            new and new.state,
            new and new.attributes.get("day"),
        ):
            self._rederive()

    def stored(self, account: str) -> Rows:
        """One account's transactions as stored."""
        return self._transactions.get(account) or {}

    def is_holiday(self, day: date) -> bool:
        return self.holiday_name(day) is not None

    @property
    def view(self) -> _View | None:
        """What the last derivation worked from; None before the first."""
        return self._view

    @callback
    def rederive(self) -> None:
        """Derive again from what's stored, without reading the bank."""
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
        date_from, longest = classify.fetch_window(today, last_ok, BANK_HISTORY_DAYS)
        self._count_read(key, today)
        balances = await self._client.get_balances(uid)
        raws, complete = await self._client.get_transactions(
            uid, date_from=date_from, date_to=today, longest=longest
        )
        if (picked := classify.pick_balance(balances)) is not None:
            entry["balance"], entry["currency"] = picked
        rows, cancelled = classify.read_batch(raws)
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

    def fallback_payday(self) -> int:
        """The payday's day number while no salary is known."""
        return self._payday()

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

    def _checking_items(self, *, savings: bool = False) -> list[tuple[str, str, dict[str, Any]]]:
        """(account key, namespaced key, transaction) outside the savings accounts,
        or with `savings` only in them."""
        keys = household(self.hass).keys("savings") | {self.savings_key}
        return [
            (acc_key, f"{acc_key}:{tx_key}", tx)
            for acc_key, rows in self._transactions.items()
            if (acc_key in keys) == savings and acc_key in self._account_keys
            for tx_key, tx in rows.items()
        ]

    def savings_accounts(self) -> dict[str, tuple[str, str]]:
        """Own savings accounts the transfers name: {option value: (name, number)}."""
        txs = [tx for _, _, tx in self._checking_items()]
        return merchants.savings_accounts(txs, self.savings_pattern)

    def savings_numbers(self) -> dict[str, str]:
        """{id: account number} of the unlinked savings accounts the transfers name."""
        return merchants.savings_numbers([tx for _, _, tx in self._checking_items()], self.savings_pattern)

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
        home = household(self.hass)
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
                "savings_goal": key == self.savings_key,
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
        home = household(self.hass)
        classified = classify.classify(
            {key: tx for _, key, tx in items},
            rules=self.rules,
            categories=self.categories,
            own_ibans=home.own_ibans,
            salary_keywords=list(home.income_keywords or self.salary_keywords),
            savings_ibans=home.savings_ibans,
            savings_keys=home.savings_keys,
            savings_pattern=self.savings_pattern,
            own_names=settings(self.hass).own_names(),
        )
        fixed: dict[str, str] = self.hass.data.get(DOMAIN, {}).get(OVERRIDES) or {}
        if fixed and not savings:
            classified = [
                classify.override(item, fixed[item.key]) if item.key in fixed else item for item in classified
            ]
        return [(account_of[item.key], item) for item in classified]

    def _derive(self) -> BankData:
        today = dt_util.now().date()
        pairs = self._classified()
        classified = [item for _, item in pairs]
        # Regular income is anyone's salary or allowance; this entry's period is its own salary.
        salaries = sorted(
            (
                i
                for i in classified
                if i.kind == "salary" and classify.matches_any(i.tx, self.salary_keywords)
            ),
            key=lambda i: i.tx["d"],
        )
        salary_days = [date.fromisoformat(i.tx["d"]) for i in salaries]
        period = payday.current_period(
            today,
            salary_days,
            override=self._override(),
            fallback_day=self._payday(),
            rule=self.payday_rule,
            is_holiday=self.is_holiday,
        )
        self._view = _View(today=today, pairs=pairs, period=period)

        # The household's period when it's known, else this entry's own; a late
        # salary keeps it open past the predicted payday.
        shared: payday.Period = self.hass.data.get(DOMAIN, {}).get(HOUSEHOLD_PERIOD) or period
        start, end = shared.start, shared.last_day(today) + timedelta(days=1)
        accounts = self._cache.get("accounts", {})
        balances = {
            key: (entry["balance"], entry.get("currency", DEFAULT_CURRENCY))
            for key, entry in accounts.items()
            if key in self._account_keys and isinstance(entry.get("balance"), (int, float))
        }
        currency = next((c for _, c in balances.values()), DEFAULT_CURRENCY)
        store = settings(self.hass)
        names = self._names = txview.names(
            household(self.hass), self.savings_pattern, store.labels(), store.savings_names()
        )
        by_account: dict[str, list[tuple[str, classify.Classified]]] = {k: [] for k in self._account_keys}
        for acc_key, item in [*pairs, *self._classified(savings=True)]:
            by_account[acc_key].append((acc_key, item))
        self._account_rows = {
            key: txview.items(rows, names, balances.get(key, (0.0, currency))[1])
            for key, rows in by_account.items()
        }
        self.keys_by_id = {txview.item_id(item.key): item.key for rows in by_account.values() for _, item in rows}
        return BankData(
            period_start=start,
            period_end=end,
            categories=classify.category_totals(
                classified,
                self.categories,
                start,
                end,
                accounts={item.key: names.account(acc_key) for acc_key, item in pairs},
            ),
            balances=balances,
            extra_income_total=float(self._cache["extra_income"].get("total", 0.0)),
            currency=currency,
            last_sync=self._last_sync(),
            last_error=self.last_error,
            valid_until=self.valid_until,
            period=period,
            employer=merchants.clean_name(salaries[-1].tx["shop"]) if salaries else None,
            periods_seen=len(payday.salary_starts(salary_days)) if period.from_salary else 0,
            recent={key: txview.recent(rows) for key, rows in self._account_rows.items()},
        )

    # --- for the services and websocket commands ---------------------------------------

    def _current_view(self) -> _View:
        if self._view is None:
            raise ServiceValidationError(f"{self.config_entry.title} has no data yet")
        return self._view

    def account_transactions(self, account: str) -> list[dict[str, Any]]:
        """One account's transactions as the cards show them, newest first."""
        if self._view is None:
            raise ServiceValidationError(f"{self.config_entry.title} has no data yet")
        return self._account_rows.get(account, [])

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
            known = self.query_accounts.get(acc_key) or query.Account(acc_key, acc_key)
            if account and not known.matches(account):
                continue
            acc = self._by_key.get(acc_key) or {}
            counterparty, note = txview.parties(item.tx, self._names)
            out.append(
                {
                    "id": txview.item_id(item.key),
                    "date": item.tx["d"],
                    "time": item.tx.get("t"),
                    "amount": item.tx["a"],
                    "shop": redact(item.tx["shop"], self.savings_pattern),
                    "name": merchants.clean_name(redact(item.tx["shop"])),
                    "description": redact(item.tx["text"], self.savings_pattern),
                    "counterparty": counterparty,
                    "title": merchants.title(counterparty),
                    "note": note,
                    "kind": item.kind,
                    "category": item.category,
                    "account": account_tail(acc) or None,
                    "account_name": acc.get("product"),
                }
            )
        out.sort(key=lambda t: (t["date"], t["time"] or "", t["id"]), reverse=True)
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
