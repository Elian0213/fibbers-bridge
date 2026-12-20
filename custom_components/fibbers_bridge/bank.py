"""Enable Banking coordinator: sync a bank's accounts and serve the finance view.

One coordinator per bank config entry. It

* reads balances and transactions at most every `update_hours` (default 6 h, so
  it stays inside PSD2's 4-unattended-reads-a-day budget per account),
* keeps the transactions in a private `.storage` file so a restart or reload
  doesn't spend that budget again, and the first fetch's history isn't lost,
* re-derives the sensors without any network call at midnight and when the
  payday helper changes (a new pay period starts on payday, not on a sync),
* asks the user to re-authorise a week before the bank consent ends, and right
  away when the bank refuses the session.

Network errors keep serving the last good data (with `last_error` set), because a
finance page that goes blank whenever a bank's API hiccups is worse than one that
is a few hours old.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import asyncio
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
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
    EnableBankingAuthError,
    EnableBankingClient,
    EnableBankingError,
    EnableBankingRateLimited,
    load_private_key,
)

_LOGGER = logging.getLogger(__name__)


def account_key(account: dict[str, Any]) -> str:
    """Stable id for an account: `uid` changes with every new session, the
    identification hash doesn't, so entities survive a re-authorisation."""
    iban = (account.get("account_id") or {}).get("iban")
    stable = account.get("identification_hash") or (
        f"iban:{iban.replace(' ', '').upper()}" if isinstance(iban, str) and iban else None
    )
    return str(stable or account.get("uid"))


def account_label(account: dict[str, Any]) -> str:
    """`Betaalrekening ···1234`: a name plus the last 4 of the IBAN, never the whole IBAN."""
    iban = ((account.get("account_id") or {}).get("iban") or "").replace(" ", "")
    tail = f" ···{iban[-4:]}" if len(iban) >= 4 else ""
    name = account.get("product") or account.get("details") or account.get("name") or "Account"
    return f"{name}{tail}"


async def async_remove_bank(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """The entry was deleted: drop the stored transactions and close the
    Enable Banking session, which revokes the bank consent where the bank allows."""
    await Store(hass, BANK_STORAGE_VERSION, f"{DOMAIN}.bank.{entry.entry_id}").async_remove()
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
        self._unsubs.append(
            async_track_time_change(self.hass, self._rederive, hour=0, minute=0, second=10)
        )
        payday_entity = self.config_entry.options.get(OPT_PAYDAY_ENTITY, DEFAULT_PAYDAY_ENTITY)
        if payday_entity:
            self._unsubs.append(
                async_track_state_change_event(self.hass, [payday_entity], self._rederive)
            )

    @callback
    def async_shutdown_listeners(self) -> None:
        while self._unsubs:
            self._unsubs.pop()()

    @property
    def client(self) -> EnableBankingClient | None:
        return self._client

    async def async_force_refresh(self) -> None:
        """Fetch from the bank now, regardless of the interval (the service)."""
        self._force_next = True
        await self.async_refresh()

    @callback
    def _rederive(self, *_: Any) -> None:
        if self.data is not None:
            self.data = self._derive()
            self.async_update_listeners()

    # --- sync ----------------------------------------------------------------------

    def _last_sync(self) -> datetime | None:
        raw = self._cache.get("last_sync")
        return dt_util.parse_datetime(raw) if isinstance(raw, str) else None

    def _due(self) -> bool:
        last = self._last_sync()
        if self._force_next or last is None:
            return True
        # A little slack so the scheduled refresh isn't skipped by a few seconds.
        return dt_util.utcnow() - last >= self._interval - timedelta(minutes=10)

    async def _async_update_data(self) -> BankData:
        self._check_consent()
        if not self._due():
            return self._derive()
        self._force_next = False
        try:
            async with self._sync_lock:
                await self._sync()
        except EnableBankingAuthError as err:
            raise ConfigEntryAuthFailed(
                f"The bank no longer accepts this connection: {err}"
            ) from err
        except EnableBankingRateLimited as err:
            self.last_error = f"Bank rate limit reached, showing the last data: {err}"
            _LOGGER.warning("%s", self.last_error)
        except EnableBankingError as err:
            self.last_error = str(err)
            if not self._cache.get("last_sync"):
                raise UpdateFailed(str(err)) from err
            _LOGGER.warning("Bank sync failed, showing the last data: %s", err)
        else:
            self.last_error = None
        return self._derive()

    async def _sync(self) -> None:
        assert self._client is not None
        today = dt_util.now().date()
        last = self._last_sync()
        date_from, longest = banklogic.fetch_window(
            today, last.date() if last else None, BANK_HISTORY_DAYS
        )
        stored = self._cache["accounts"]
        # Accounts that left the session (a re-auth with fewer accounts) are dropped,
        # so they can't keep counting.
        for gone in set(stored) - self._account_keys:
            stored.pop(gone)
        failures: list[EnableBankingError] = []
        for account in self.accounts:
            uid, key = account.get("uid"), account_key(account)
            if not uid:
                continue
            try:
                await self._sync_account(stored, uid, key, today, date_from, longest)
            except EnableBankingAuthError:
                raise
            except EnableBankingError as err:
                # One closed or failing account shouldn't keep the others stale.
                failures.append(err)
        if len(failures) < len(self.accounts):
            self._count_extra_income()
            self._cache["last_sync"] = dt_util.utcnow().isoformat()
            await self._store.async_save(self._cache)
        if failures:
            raise failures[0]

    async def _sync_account(
        self,
        stored: dict[str, Any],
        uid: str,
        key: str,
        today: date,
        date_from: date,
        longest: bool,
    ) -> None:
        assert self._client is not None
        entry = stored.setdefault(key, {"transactions": {}})
        # First sync of an account added later (after a re-auth) needs history too.
        if not entry.get("synced"):
            date_from, longest = banklogic.fetch_window(today, None, BANK_HISTORY_DAYS)
        balances = await self._client.get_balances(uid)
        raws = await self._client.get_transactions(
            uid, date_from=date_from, date_to=today, longest=longest
        )
        if (picked := banklogic.pick_balance(balances)) is not None:
            entry["balance"], entry["currency"] = picked
        entry["transactions"] = banklogic.prune(
            banklogic.merge(entry.get("transactions") or {}, raws),
            today - timedelta(days=BANK_HISTORY_DAYS),
        )
        entry["synced"] = True

    def _count_extra_income(self) -> None:
        """Add newly seen extra income to the running total (it only goes up)."""
        extra = self._cache["extra_income"]
        seen: dict[str, str] = extra.setdefault("seen", {})
        for key, item in self._classified():
            if item.kind == "extra_income" and item.tx["d"] >= extra["since"] and key not in seen:
                seen[key] = item.tx["d"]
                extra["total"] = round(float(extra.get("total", 0)) + item.tx["a"], 2)
        cutoff = (dt_util.now().date() - timedelta(days=BANK_HISTORY_DAYS)).isoformat()
        extra["seen"] = {k: d for k, d in seen.items() if d >= cutoff}

    def _check_consent(self) -> None:
        """Start re-authorisation once, a week before the bank consent ends."""
        valid_until = self.valid_until
        if valid_until is None or self._reauth_started:
            return
        if valid_until - dt_util.utcnow() <= timedelta(days=REAUTH_BEFORE_DAYS):
            self._reauth_started = True
            _LOGGER.info("Bank access ends %s; asking to re-authorise", valid_until.date())
            self.config_entry.async_start_reauth(self.hass)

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
