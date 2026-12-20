"""Enable Banking coordinator: sync a bank's accounts and derive the finance sensors.

One coordinator per bank entry. It reads the bank at most every `update_hours`
(PSD2 lets banks refuse more than 4 unattended reads a day), keeps transactions in
a private `.storage` file so a restart doesn't spend that budget again, and
re-derives the sensors without a bank read at midnight and when payday changes.

Errors keep the last good data on screen, with `last_error` set.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import asyncio
import hashlib
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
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
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from . import banklogic
from .const import (
    BANK_HISTORY_DAYS,
    BANK_STORAGE_VERSION,
    CONF_ACCOUNTS,
    CONF_APPLICATION_ID,
    CONF_PRIVATE_KEY,
    CONF_SESSION_ID,
    CONF_VALID_UNTIL,
    DEFAULT_PAYDAY_DAY,
    DEFAULT_PAYDAY_ENTITY,
    DEFAULT_UPDATE_HOURS,
    DOMAIN,
    ISSUE_CONSENT_EXPIRING,
    ISSUE_KEY_REJECTED,
    MIN_REFRESH_GAP_S,
    NO_SAVINGS_ACCOUNT,
    OPT_OWN_IBANS,
    OPT_PAYDAY_DAY,
    OPT_PAYDAY_ENTITY,
    OPT_RULES,
    OPT_SALARY_KEYWORDS,
    OPT_SAVINGS_ACCOUNT,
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

DOCS_URL = "https://github.com/Elian0213/fibbers-bridge/blob/main/docs/BANKING.md"


def account_key(account: dict[str, Any]) -> str:
    """Stable account id: `uid` changes with every session, the identification hash
    doesn't, so entities survive a re-authorisation. Never a readable IBAN."""
    if hashed := account.get("identification_hash"):
        return str(hashed)
    iban = (account.get("account_id") or {}).get("iban")
    if isinstance(iban, str) and iban:
        normalized = iban.replace(" ", "").upper()
        return f"iban:{hashlib.sha256(normalized.encode()).hexdigest()[:16]}"
    return str(account.get("uid"))


def account_label(account: dict[str, Any]) -> str:
    """`Betaalrekening ···1234`: a name plus the last 4 of the IBAN, never the whole IBAN."""
    iban = ((account.get("account_id") or {}).get("iban") or "").replace(" ", "")
    tail = f" ···{iban[-4:]}" if len(iban) >= 4 else ""
    # Not `details` or `name`: some banks put the holder's name there.
    name = account.get("product") or "Account"
    return f"{name}{tail}"


def issue_id(kind: str, entry: ConfigEntry) -> str:
    return f"{kind}_{entry.entry_id}"


async def async_remove_bank(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop the stored transactions and close the session (revokes the consent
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
    category_order: list[str] = field(default_factory=list)


class BankCoordinator(DataUpdateCoordinator[BankData]):
    """Syncs one Enable Banking session and derives the finance sensors."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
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
        self._cache: dict[str, Any] = {}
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
        self.own_ibans = {
            iban.replace(" ", "").upper()
            for a in self.accounts
            if (iban := (a.get("account_id") or {}).get("iban"))
        } | {i.replace(" ", "").upper() for i in banklogic.parse_keywords(options.get(OPT_OWN_IBANS, ""))}

    # --- lifecycle ---------------------------------------------------------------

    async def async_setup(self) -> None:
        """Load the cache and the key; wire the network-free re-derivations."""
        self._cache = await self._store.async_load() or {}
        self._cache.setdefault("accounts", {})
        self._cache.setdefault(
            "extra_income", {"since": dt_util.now().date().isoformat(), "total": 0.0, "seen": {}}
        )
        key = await self.hass.async_add_executor_job(
            load_private_key, self.config_entry.data[CONF_PRIVATE_KEY]
        )
        self._client = EnableBankingClient(
            async_get_clientsession(self.hass), self.config_entry.data[CONF_APPLICATION_ID], key
        )
        ir.async_delete_issue(self.hass, DOMAIN, issue_id(ISSUE_KEY_REJECTED, self.config_entry))
        self._unsubs.append(
            async_track_time_change(self.hass, self._rederive, hour=0, minute=0, second=10)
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
        self._cancelled: set[str] = set()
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
        entry = stored.setdefault(key, {"transactions": {}})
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
        before = entry.get("transactions") or {}
        merged = banklogic.merge(before, raws)
        self._cancelled |= {f"{key}:{k}" for k in banklogic.cancelled(before, raws)}
        entry["transactions"] = banklogic.prune(merged, today - timedelta(days=BANK_HISTORY_DAYS))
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
        for key, item in self._classified():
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
            learn_more_url=DOCS_URL,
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

    def _classified(self) -> list[tuple[str, banklogic.Classified]]:
        """Classify every non-savings transaction (keys namespaced per account)."""
        merged: dict[str, dict[str, Any]] = {}
        for acc_key, entry in self._cache.get("accounts", {}).items():
            if acc_key == self.savings_key or acc_key not in self._account_keys:
                continue
            for tx_key, tx in (entry.get("transactions") or {}).items():
                merged[f"{acc_key}:{tx_key}"] = tx
        items = banklogic.classify(
            merged,
            rules=self.rules,
            categories=self.categories,
            own_ibans=self.own_ibans,
            salary_keywords=self.salary_keywords,
        )
        return [(item.key, item) for item in items]

    def _derive(self) -> BankData:
        today = dt_util.now().date()
        start, end = banklogic.pay_period(today, self._payday())
        classified = [item for _, item in self._classified()]
        accounts = self._cache.get("accounts", {})
        balances = {
            key: (entry["balance"], entry.get("currency", "EUR"))
            for key, entry in accounts.items()
            if key in self._account_keys and isinstance(entry.get("balance"), (int, float))
        }
        savings = None
        if self.savings_key != NO_SAVINGS_ACCOUNT and self.savings_key in accounts:
            entry = accounts[self.savings_key]
            savings = banklogic.savings_summary(entry.get("transactions") or {}, today)
            savings["balance"] = entry.get("balance")
        currency = next((c for _, c in balances.values()), "EUR")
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
            category_order=list(self.categories),
        )

    # --- for the transactions service -------------------------------------------------------

    def transactions(self, start: date, end: date) -> list[dict[str, Any]]:
        """Every classified transaction in [start, end], newest first."""
        lo, hi = start.isoformat(), end.isoformat()
        out = [
            {
                "date": item.tx["d"],
                "amount": item.tx["a"],
                "shop": item.tx["shop"],
                "description": item.tx["text"],
                "kind": item.kind,
                "category": item.category,
            }
            for _, item in self._classified()
            if lo <= item.tx["d"] <= hi
        ]
        return sorted(out, key=lambda t: t["date"], reverse=True)
