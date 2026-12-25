"""A bank's actions: read the bank now, its transactions and its accounts."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.util import dt as dt_util

from ..actions import ONLY, OPTIONAL, Service, ws_twin
from ..const import CONF_KIND, DOMAIN, KIND_BANK
from ..finance import transactions as txview
from ..finance.calculation import LINES, LineId
from ..finance.household import account_key, account_label
from ..household.data import async_household_up_to_date, loaded_banks, loaded_household, one_update
from ..household.services import open_question

_FILTER_FIELDS = {
    vol.Optional("search"): cv.string,
    vol.Optional("category"): cv.string,
    vol.Optional("kind"): vol.In(tuple(sorted(set(txview.KINDS.values())))),
}
_REFRESH_FIELDS = {vol.Optional("entry_id"): cv.string}
_TRANSACTIONS_FIELDS = {
    vol.Optional("entry_id"): cv.string,
    vol.Optional("start_date"): cv.date,
    vol.Optional("end_date"): cv.date,
    vol.Optional("account"): cv.string,
    vol.Optional("limit"): vol.All(vol.Coerce(int), vol.Range(min=1, max=2000)),
    vol.Optional("before"): cv.string,
    **_FILTER_FIELDS,
    vol.Optional("line"): vol.In(LINES),
    vol.Optional("person"): cv.string,
    vol.Optional("name"): cv.string,
    vol.Optional("question"): cv.string,
}
_ACCOUNTS_FIELDS = {vol.Optional("entry_id"): cv.string}
_PAGE_FIELDS = {
    vol.Required("entity_id"): cv.entity_id,
    vol.Optional("limit", default=50): vol.All(vol.Coerce(int), vol.Range(min=1, max=500)),
    vol.Optional("before"): cv.string,
    **_FILTER_FIELDS,
}


async def _refresh(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """Read every bank (or one) now; per entry what happened and today's reads."""
    results = []
    with one_update(hass):
        for bank in loaded_banks(hass, data.get("entry_id")):
            result = await bank.async_force_refresh()
            names = {account_key(a): account_label(a) for a in bank.accounts}
            result["reads_today"] = {names.get(k, k): n for k, n in result["reads_today"].items()}
            results.append(result)
    await async_household_up_to_date(hass)
    return {"results": results}


def _filters(data: dict[str, Any]) -> dict[str, Any]:
    return {field: data.get(field) for field in ("search", "category", "kind")}


def _behind(hass: HomeAssistant, data: dict[str, Any]) -> set[str] | None:
    """The ids of the payments behind a line of the calculation or a question; None
    when neither is asked."""
    ids = None
    if "question" in data:
        ids = {txview.item_id(key) for key in open_question(hass, data["question"]).keys}
    if "line" not in data:
        return ids

    def asked(line: LineId) -> bool:
        return line.key == data["line"] and all(
            data.get(field) in (None, value)
            for field, value in (("person", line.person), ("name", line.name))
        )

    in_line = {
        txview.item_id(key)
        for key, line in loaded_household(hass).data.lines.items()
        if asked(line)
    }
    return in_line if ids is None else in_line & ids


async def _transactions(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """From start_date (default: the pay period's start, or all history with a limit,
    a line or a question) to end_date (default today) that pass every filter, newest first;
    `before` pages back."""
    limit = data.get("limit")
    ids = _behind(hass, data)
    found: dict[str, dict[str, Any]] = {}  # by id: a joint account two banks link comes from both
    for bank in loaded_banks(hass, data.get("entry_id")):
        start = data.get("start_date")
        if start is None and not limit and ids is None:
            start = bank.data.period_start
        end = data.get("end_date") or dt_util.now().date()
        if start is not None and end < start:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="end_before_start"
            )
        for row in bank.transactions(start, end, account=data.get("account")):
            found.setdefault(row["id"], row)
    chosen = txview.select(found.values(), **_filters(data), ids=ids)
    rows = sorted(chosen, key=txview.sort_key, reverse=True)
    try:
        page, more = txview.page(rows, limit or len(rows) or 1, data.get("before"))
    except KeyError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="no_transaction",
            translation_placeholders={"id": data["before"]},
        ) from err
    return {"transactions": page, "has_more": more}


async def _accounts(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return {"banks": [bank.accounts_view() for bank in loaded_banks(hass, data.get("entry_id"))]}


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/transactions", **_PAGE_FIELDS})
@callback
def _ws_page(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """One balance sensor's transactions, newest first, a page at a time; any user."""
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
        found, more = txview.page(
            txview.select(rows, **_filters(msg)), msg["limit"], msg.get("before")
        )
    except KeyError:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, f"No transaction {msg['before']}"
        )
        return
    connection.send_result(msg["id"], {"transactions": found, "has_more": more})


SERVICES = (
    Service("bank_refresh", _refresh, _REFRESH_FIELDS, OPTIONAL, admin=True),
    Service("bank_transactions", _transactions, _TRANSACTIONS_FIELDS, ONLY, admin=True),
    Service("bank_accounts", _accounts, _ACCOUNTS_FIELDS, ONLY, admin=True),
)
WS_COMMANDS = (
    ws_twin("bank_refresh", _REFRESH_FIELDS, _refresh, admin=True),
    ws_twin("bank_transactions", _TRANSACTIONS_FIELDS, _transactions, admin=True),
    ws_twin("bank_accounts", _ACCOUNTS_FIELDS, _accounts, admin=True),
    _ws_page,
)
