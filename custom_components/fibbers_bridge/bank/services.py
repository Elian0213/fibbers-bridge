"""Bank actions: reads of the stored transactions and the household, never of the bank,
except `bank_refresh`."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
import functools
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.util import dt as dt_util

from ..actions import ONLY, OPTIONAL, Handler, Service, ws_twin
from ..const import (
    BANK_HISTORY_DAYS,
    BANK_MAX_PERIODS,
    CONF_KIND,
    DOMAIN,
    KIND_BANK,
    OPT_SAVINGS_ACCOUNT,
)
from ..finance import classify, query, savings, table, transactions as txview
from ..finance.household import account_key, account_label
from ..finance.kinds import KINDS
from ..finance.merchants import masked_number
from ..finance.periods import comparison, periods_table
from .coordinator import OVERRIDES
from .settings import RULES, SAVINGS_NAMES, TABLE_MIN, TABLE_PCT, settings

DAY_BUDGET_AHEAD_DAYS = 62

_BANK_REFRESH_FIELDS = {vol.Optional("entry_id"): cv.string}
_BANK_TRANSACTIONS_FIELDS = {
    vol.Optional("entry_id"): cv.string,
    vol.Optional("start_date"): cv.date,
    vol.Optional("end_date"): cv.date,
    vol.Optional("account"): cv.string,
    vol.Optional("limit"): vol.All(vol.Coerce(int), vol.Range(min=1, max=2000)),
    vol.Optional("before"): cv.string,
}
_STRINGS = vol.All(cv.ensure_list, [cv.string])
_BANK_RANGE = vol.Any(
    {vol.Required("period"): vol.All(vol.Coerce(int), vol.Range(min=1 - BANK_MAX_PERIODS, max=0))},
    {vol.Required("days"): vol.All(vol.Coerce(int), vol.Range(min=1, max=BANK_HISTORY_DAYS))},
    {vol.Required("months"): vol.All(vol.Coerce(int), vol.Range(min=1, max=BANK_MAX_PERIODS))},
    {vol.Required("start"): cv.date, vol.Optional("end"): cv.date},
)
_BANK_QUERY_FIELDS = {
    vol.Optional("entry_id"): cv.string,
    vol.Optional("range"): _BANK_RANGE,
    vol.Optional("kinds"): vol.All(cv.ensure_list, [vol.In(KINDS)]),
    vol.Optional("categories"): _STRINGS,
    vol.Optional("exclude_categories"): _STRINGS,
    vol.Optional("accounts"): _STRINGS,
    vol.Optional("search"): cv.string,
    vol.Optional("group_by", default=list): vol.All(
        cv.ensure_list,
        [vol.In(query.DIMENSIONS)],
        vol.Length(max=query.MAX_GROUP_BY),
        vol.Unique(),
    ),
    vol.Optional("order", default="total"): vol.In(query.ORDERS),
    vol.Optional("month_basis", default="paid"): vol.In(query.MONTH_BASES),
    vol.Optional("sign", default="flow"): vol.In(query.SIGNS),
    vol.Optional("fill", default=False): cv.boolean,
    vol.Optional("limit"): vol.All(vol.Coerce(int), vol.Range(min=1, max=1000)),
}
_MONEY = vol.All(vol.Coerce(float), vol.Range(min=0, max=100_000_000))
_BANK_BUDGET_FIELDS = {
    vol.Optional("entry_id"): cv.string,  # accepted; the budget is the household's
    vol.Optional("goal_amount"): _MONEY,
    vol.Optional("goal_date"): cv.date,
    vol.Optional("per_day"): vol.All(cv.ensure_list, [_MONEY], vol.Length(max=10)),
}
_BANK_PERIODS_FIELDS = {
    vol.Optional("entry_id"): cv.string,
    vol.Optional("count", default=6): vol.All(vol.Coerce(int), vol.Range(min=1, max=BANK_MAX_PERIODS)),
}
_BANK_ACCOUNTS_FIELDS = {vol.Optional("entry_id"): cv.string}
_BANK_DAY_BUDGET_FIELDS = {vol.Optional("date"): cv.date}
_BANK_SAVINGS_FIELDS = {
    vol.Optional("months", default=12): vol.All(vol.Coerce(int), vol.Range(min=1, max=BANK_MAX_PERIODS)),
}
_BANK_SET_SAVINGS_FIELDS = {
    vol.Optional("entry_id"): cv.string,
    vol.Required("account"): cv.string,
}
_BANK_ADD_RULE_FIELDS = {
    vol.Optional("entry_id"): cv.string,
    vol.Required("category"): cv.string,
    vol.Required("keyword"): cv.string,
}
_SPENDING_TABLE_FIELDS = {
    vol.Exclusive("months", "columns"): vol.All(vol.Coerce(int), vol.Range(min=1, max=BANK_MAX_PERIODS)),
    vol.Exclusive("periods", "columns"): vol.All(vol.Coerce(int), vol.Range(min=1, max=BANK_MAX_PERIODS)),
    vol.Optional("month_basis", default="paid"): vol.In(query.MONTH_BASES),
}
_RENAME_SAVINGS_FIELDS = {
    vol.Required("account"): cv.string,
    vol.Optional("name"): vol.Any(None, cv.string),
}
_SET_CATEGORY_FIELDS = {
    vol.Required("transaction_id"): cv.string,
    vol.Optional("category"): vol.Any(None, cv.string),
}
_TRANSACTIONS_FIELDS = {
    vol.Required("entity_id"): cv.entity_id,
    vol.Optional("limit", default=50): vol.All(vol.Coerce(int), vol.Range(min=1, max=500)),
    vol.Optional("before"): cv.string,
    vol.Optional("kind"): vol.In(tuple(sorted(set(txview.KINDS.values())))),
}


SETTLE_S = 30.0  # how long a call waits for banks that are (re)loading
SETTLE_STEP_S = 0.2


def _settling(hass: HomeAssistant) -> bool:
    """A bank entry is setting up, unloading or reloading (an options change), or
    the household hasn't worked anything out since."""
    from .household_coordinator import BANKS  # noqa: PLC0415

    loaded = False
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.data.get(CONF_KIND) != KIND_BANK or entry.disabled_by:
            continue
        if entry.setup_lock.locked() or entry.state in (
            ConfigEntryState.SETUP_IN_PROGRESS,
            ConfigEntryState.UNLOAD_IN_PROGRESS,
            ConfigEntryState.SETUP_RETRY,
        ):
            return True
        loaded |= entry.state is ConfigEntryState.LOADED
    banks = hass.data.get(DOMAIN, {}).get(BANKS)
    return loaded and (banks is None or banks.host is None or banks.host.data is None)


async def _async_settle(hass: HomeAssistant) -> None:
    """Wait (up to `SETTLE_S`) while banks reload, so a call in that window gets
    an answer instead of "No bank is set up"."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + SETTLE_S
    while _settling(hass) and loop.time() < deadline:
        await asyncio.sleep(SETTLE_STEP_S)


def _settled(handler: Handler) -> Handler:
    @functools.wraps(handler)
    async def run(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
        await _async_settle(hass)
        return await handler(hass, data, context)

    return run


def _bank_coordinators(hass: HomeAssistant, entry_id: str | None) -> list[Any]:
    """Loaded bank coordinators, or the one for `entry_id`; raise if none."""
    found = [
        entry.runtime_data
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state is ConfigEntryState.LOADED
        and entry.data.get(CONF_KIND) == KIND_BANK
        and (entry_id is None or entry.entry_id == entry_id)
    ]
    if not found:
        raise ServiceValidationError(
            f"No loaded bank entry {entry_id}" if entry_id else "No bank is set up in Fibbers Bridge."
        )
    return found


def _host(hass: HomeAssistant) -> Any:
    """The household coordinator, once it has worked something out."""
    from .household_coordinator import BANKS  # noqa: PLC0415

    banks = hass.data.get(DOMAIN, {}).get(BANKS)
    if banks is None or banks.host is None or banks.host.data is None:
        raise ServiceValidationError("No bank is set up in Fibbers Bridge.")
    return banks.host


async def _bank_refresh(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """Read every bank (or one) now; per entry what happened and the reads of
    each account today."""
    results = []
    for coordinator in _bank_coordinators(hass, data.get("entry_id")):
        result = await coordinator.async_force_refresh()
        names = {account_key(a): account_label(a) for a in coordinator.accounts}
        result["reads_today"] = {names.get(k, k): n for k, n in result["reads_today"].items()}
        results.append(result)
    return {"results": results}


async def _bank_transactions(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """From start_date (default: the pay period's start, or all history with a
    limit) to end_date (default today), newest first; `before` (a date or an id)
    pages back, `has_more` says whether there's more."""
    out: list[dict[str, Any]] = []
    limit = data.get("limit")
    for coordinator in _bank_coordinators(hass, data.get("entry_id")):
        start = data.get("start_date")
        if start is None and not limit:
            start = coordinator.data.period_start
        end = data.get("end_date") or dt_util.now().date()
        if start is not None and end < start:
            raise ServiceValidationError("end_date is before start_date")
        out.extend(coordinator.transactions(start, end, account=data.get("account")))
    out.sort(key=lambda t: (t["date"], t["time"] or "", t["id"]), reverse=True)
    try:
        rows, more = txview.page(out, limit or len(out) or 1, data.get("before"))
    except KeyError as err:
        raise ServiceValidationError(f"No transaction {data['before']}") from err
    return {"transactions": rows, "has_more": more}


async def _bank_query(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """Sum transactions by up to two dimensions over the household's periods; with
    entry_id only that bank's accounts."""
    coordinators = _bank_coordinators(hass, data.get("entry_id"))
    home = _host(hass).data
    accounts = {k: a for c in coordinators for k, a in c.query_accounts.items()}
    pairs = [(account, item) for account, item in home.pairs if account in accounts]
    rules = query.QueryRules(home.today, coordinators[0].brands, accounts, home.due_months)
    try:
        return query.run(pairs, data, home.bounds, rules)
    except query.QueryError as err:
        raise ServiceValidationError(str(err)) from err


async def _bank_budget(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """The household's period and savings goal, for another goal too, with what-ifs."""
    host = _host(hass)
    if (goal_date := data.get("goal_date")) is not None and goal_date <= host.data.today:
        raise ServiceValidationError("goal_date must be after today")
    return host.budget(data.get("goal_amount"), goal_date, data.get("per_day") or [])


async def _bank_periods(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """Per household period: income, fixed costs, variable spending and savings;
    with entry_id only that bank's accounts."""
    accounts = {k for c in _bank_coordinators(hass, data.get("entry_id")) for k in c.query_accounts}
    home = _host(hass).data
    fixed = {key for cost in home.fixed_costs for key in cost.keys}
    items = [item for account, item in home.pairs if account in accounts]
    rows = periods_table(items, home.bounds[-data["count"] :], lambda item: item.key in fixed, home.flows)
    return {"periods": rows, "comparison": comparison(items, home.bounds, lambda item: item.key in fixed)}


async def _bank_day_budget(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """The day budget's attributes as that date sees them (default today)."""
    home = _host(hass).data
    day = data.get("date") or home.today
    back, ahead = timedelta(days=BANK_HISTORY_DAYS), timedelta(days=DAY_BUDGET_AHEAD_DAYS)
    if not home.today - back <= day <= home.today + ahead:
        raise ServiceValidationError(
            f"date must be at most {BANK_HISTORY_DAYS} days back and {DAY_BUDGET_AHEAD_DAYS} ahead"
        )
    return home.day_budget_on(day)


async def _bank_savings(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """The household's savings per month, and its withdrawals with what each was
    probably for."""
    host = _host(hass)
    home = host.data
    months = savings.months(home.flows, home.savings["balance"] or 0.0, home.today, data["months"])
    since = date.fromisoformat(f"{months[0]['month']}-01")
    return {
        "balance": home.savings["balance"],
        "months": months,
        "withdrawals": savings.withdrawals(home.flows, host.spending(), since),
    }


async def _bank_accounts(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return {"banks": [c.accounts_view() for c in _bank_coordinators(hass, data.get("entry_id"))]}


async def _bank_set_savings_account(
    hass: HomeAssistant, data: dict[str, Any], context: Context
) -> None:
    """Pick the savings account of the goal; the entry reloads with it."""
    chosen = [
        c
        for c in _bank_coordinators(hass, data.get("entry_id"))
        if data["account"] in c.savings_choices()
    ]
    if not chosen:
        raise ServiceValidationError(f"No bank has an account {data['account']!r}")
    for coordinator in chosen:
        entry = coordinator.config_entry
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, OPT_SAVINGS_ACCOUNT: data["account"]}
        )


async def _bank_add_rule(hass: HomeAssistant, data: dict[str, Any], context: Context) -> None:
    """Add a keyword to a category's rule line in the household's rules."""
    _bank_coordinators(hass, data.get("entry_id"))
    store = settings(hass)
    try:
        rules = classify.add_keyword(store.data[RULES], data["category"], data["keyword"])
    except classify.RulesError as err:
        raise ServiceValidationError(str(err)) from err
    await store.async_update({RULES: rules})


async def _spending_table(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """Spending per category per month (default 6) or per pay period, zero-filled,
    with totals, averages over complete columns, flags and a savings row."""
    home = _host(hass).data
    store = settings(hass)
    if "periods" in data:
        columns = table.period_columns(home.bounds, data["periods"])
    else:
        columns = table.month_columns(home.today, data.get("months", 6))
    by_month = "periods" not in data
    result = table.spending_table(
        home.pairs,
        columns,
        store.categories,
        home.flows,
        by_month=by_month,
        due_months=home.due_months if by_month and data["month_basis"] == "due" else None,
        pct=float(store.data[TABLE_PCT]),
        minimum=float(store.data[TABLE_MIN]),
    )
    looks = {c["key"]: c for c in store.describe()}
    for row in result["rows"]:
        look = looks.get(row["category"])
        row["label"] = look["label"] if look else row["category"].replace("_", " ").capitalize()
        row["icon"] = look["icon"] if look else None
    return {"basis": "month" if by_month else "period", "month_basis": data["month_basis"], **result}


def _savings_list(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Every own savings account: linked ones and those only transfers name."""
    from .coordinator import household  # noqa: PLC0415

    home = household(hass)
    names = settings(hass).savings_names()
    out: list[dict[str, Any]] = [
        {
            "id": account.key,
            "name": names.get(account.key) or account.label,
            "number": txview.mask_iban(account.iban) if account.iban else None,
            "linked": True,
            "renamed": account.key in names,
        }
        for account in home.accounts
        if account.role == "savings"
    ]
    seen: dict[str, str] = {}
    for coordinator in _bank_coordinators(hass, None):
        for key, number in coordinator.savings_numbers().items():
            seen.setdefault(key, number)
    out += [
        {
            "id": key,
            "name": names.get(key) or txview.savings_name(number, home.savings_name),
            "number": masked_number(number),
            "linked": False,
            "renamed": key in names,
        }
        for key, number in sorted(seen.items(), key=lambda kv: kv[1])
    ]
    return out


async def _savings_accounts(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return {"accounts": _savings_list(hass)}


async def _bank_rename_savings_account(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """Name a savings account as transactions and cards show it; an empty name
    goes back to the default."""
    if data["account"] not in {a["id"] for a in _savings_list(hass)}:
        raise ServiceValidationError(f"No savings account {data['account']}")
    store = settings(hass)
    names = store.savings_names()
    name = (data.get("name") or "").strip()
    if name:
        names[data["account"]] = name
    else:
        names.pop(data["account"], None)
    await store.async_update({SAVINGS_NAMES: names})
    return {"account": data["account"], "name": name or None}


async def _bank_set_category(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """Set one transaction's category by its id; no category (or an empty one)
    clears it and the rules decide again. Survives a re-sync and wins over rules."""
    from .household_coordinator import BANKS, async_rebuild_household  # noqa: PLC0415

    coordinators = _bank_coordinators(hass, None)
    key = next((k for c in coordinators if (k := c.keys_by_id.get(data["transaction_id"]))), None)
    if key is None:
        raise ServiceValidationError(f"No transaction {data['transaction_id']}")
    category = classify.slug(data.get("category") or "") or None
    if category is not None and category not in settings(hass).categories:
        raise ServiceValidationError(f"No category {category!r} in the rules")
    await hass.data[DOMAIN][BANKS].db.async_set_override(key, category)
    fixed = hass.data[DOMAIN].setdefault(OVERRIDES, {})
    if category is None:
        fixed.pop(key, None)
    else:
        fixed[key] = category
    async_rebuild_household(hass)
    return {"id": data["transaction_id"], "category": category}


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/categories"})
@callback
def _ws_categories(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """The household's categories in their order, with label and icon; any user."""
    store = settings(hass)
    connection.send_result(msg["id"], {"language": store.language, "categories": store.describe()})


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/transactions", **_TRANSACTIONS_FIELDS})
@websocket_api.async_response
async def _ws_transactions(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """One balance sensor's transactions, newest first, a page at a time."""
    await _async_settle(hass)
    entity = er.async_get(hass).async_get(msg["entity_id"])
    entry = hass.config_entries.async_get_entry(entity.config_entry_id or "") if entity else None
    prefix = f"{entry.entry_id}_balance_" if entry else ""
    if (
        entity is None
        or entry is None
        or entity.platform != DOMAIN
        or entry.state is not ConfigEntryState.LOADED
        or entry.data.get(CONF_KIND) != KIND_BANK
        or not entity.unique_id.startswith(prefix)
    ):
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, f"{msg['entity_id']} isn't a bank balance"
        )
        return
    try:
        rows = entry.runtime_data.account_transactions(entity.unique_id[len(prefix) :])
        found, more = txview.page(rows, msg["limit"], msg.get("before"), msg.get("kind"))
    except ServiceValidationError as err:
        connection.send_error(msg["id"], "fibbers_bridge_error", str(err))
        return
    except KeyError:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, f"No transaction {msg['before']}")
        return
    connection.send_result(msg["id"], {"transactions": found, "has_more": more})


SERVICES = (
    Service("bank_refresh", _settled(_bank_refresh), _BANK_REFRESH_FIELDS, OPTIONAL, admin=True),
    Service("bank_transactions", _settled(_bank_transactions), _BANK_TRANSACTIONS_FIELDS, ONLY, admin=True),
    Service("bank_query", _settled(_bank_query), _BANK_QUERY_FIELDS, ONLY, admin=True),
    Service("bank_budget", _settled(_bank_budget), _BANK_BUDGET_FIELDS, ONLY, admin=True),
    Service("bank_periods", _settled(_bank_periods), _BANK_PERIODS_FIELDS, ONLY, admin=True),
    Service("bank_accounts", _settled(_bank_accounts), _BANK_ACCOUNTS_FIELDS, ONLY, admin=True),
    Service("bank_day_budget", _settled(_bank_day_budget), _BANK_DAY_BUDGET_FIELDS, ONLY, admin=True),
    Service("bank_savings", _settled(_bank_savings), _BANK_SAVINGS_FIELDS, ONLY, admin=True),
    Service("bank_set_savings_account", _settled(_bank_set_savings_account), _BANK_SET_SAVINGS_FIELDS, admin=True),
    Service("bank_add_rule", _settled(_bank_add_rule), _BANK_ADD_RULE_FIELDS, admin=True),
    Service("bank_set_category", _settled(_bank_set_category), _SET_CATEGORY_FIELDS, OPTIONAL),
    Service("bank_rename_savings_account", _settled(_bank_rename_savings_account), _RENAME_SAVINGS_FIELDS, OPTIONAL),
)
WS_COMMANDS = (
    ws_twin("bank_refresh", _BANK_REFRESH_FIELDS, _settled(_bank_refresh), admin=True),
    ws_twin("bank_transactions", _BANK_TRANSACTIONS_FIELDS, _settled(_bank_transactions), admin=True),
    ws_twin("bank_query", _BANK_QUERY_FIELDS, _settled(_bank_query), admin=True),
    ws_twin("bank_budget", _BANK_BUDGET_FIELDS, _settled(_bank_budget), admin=True),
    ws_twin("bank_periods", _BANK_PERIODS_FIELDS, _settled(_bank_periods), admin=True),
    ws_twin("bank_accounts", _BANK_ACCOUNTS_FIELDS, _settled(_bank_accounts), admin=True),
    ws_twin("bank_day_budget", _BANK_DAY_BUDGET_FIELDS, _settled(_bank_day_budget), admin=True),
    ws_twin("bank_savings", _BANK_SAVINGS_FIELDS, _settled(_bank_savings), admin=True),
    _ws_transactions,
    _ws_categories,
    ws_twin("set_category", _SET_CATEGORY_FIELDS, _settled(_bank_set_category)),
    ws_twin("spending_table", _SPENDING_TABLE_FIELDS, _settled(_spending_table)),
    ws_twin("savings_accounts", {}, _settled(_savings_accounts)),
    ws_twin("rename_savings_account", _RENAME_SAVINGS_FIELDS, _settled(_bank_rename_savings_account)),
)
