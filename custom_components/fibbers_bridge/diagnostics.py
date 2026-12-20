"""Diagnostics for a Philips Ambilight source or a bank.

A Philips source shows whether the bridge can reach the TV, what colour it last
read and how the running sync is faring; credentials are redacted. A bank shows
the shape of its data (counts, dates, flags, the last error) and nothing a
statement holds.
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import (
    CONF_ACCOUNTS,
    CONF_APPLICATION_ID,
    CONF_KIND,
    CONF_PRIVATE_KEY,
    CONF_REDIRECT_URL,
    CONF_SESSION_ID,
    DOMAIN,
    KIND_BANK,
    OPT_GOAL_AMOUNT,
    OPT_HOUSEHOLD_INCOME,
    OPT_OWN_IBANS,
    OPT_RULES,
    OPT_SAVINGS_ACCOUNT,
)

# same keys core philips_js redacts from /system
TO_REDACT = {
    CONF_USERNAME,
    CONF_PASSWORD,
    "serialnumber_encrypted",
    "serialnumber",
    "deviceid_encrypted",
    "deviceid",
}

# A bank entry's diagnostics must be safe to paste in a GitHub issue: no key, no
# session, no IBANs or account ids, no amounts or counterparties.
BANK_TO_REDACT = {
    CONF_PRIVATE_KEY,
    CONF_SESSION_ID,
    CONF_APPLICATION_ID,  # the JWT kid
    "account_id",
    "details",  # some banks put the holder's name here
    "product",
    "name",  # the holder, on entries that kept it
    "uid",
    "identification_hash",
    OPT_OWN_IBANS,
    OPT_SAVINGS_ACCOUNT,  # an account's identification hash
    CONF_REDIRECT_URL,  # may hold the user's own HA address
    OPT_GOAL_AMOUNT,
    OPT_HOUSEHOLD_INCOME,
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    from homeassistant.components.diagnostics import async_redact_data  # noqa: PLC0415

    if entry.data.get(CONF_KIND) == KIND_BANK:
        return _bank_diagnostics(entry, async_redact_data)

    store = hass.data.get(DOMAIN, {})
    source = store.get("sources", {}).get(entry.entry_id)

    syncs = [
        {
            "target": target,
            "active": sync.active,
            "rate": sync.rate,
            "mode": sync.mode,
            "sent": sync.sent_count,
            "errors": sync.error_count,
        }
        for target, sync in store.get("syncs", {}).items()
        if source is not None and sync.source.entry_id == entry.entry_id
    ]

    return {
        "entry_data": async_redact_data(dict(entry.data), TO_REDACT),
        "source": None
        if source is None
        else {
            "host": source.host,
            "name": source.name,
            "model": source.model,
            "available": source.available,
            "last_color": list(source.last_color) if source.last_color else None,
            "last_error": source.last_error,
        },
        "syncs": syncs,
    }


def _bank_diagnostics(entry: ConfigEntry, redact: Any) -> dict[str, Any]:
    """Shape of the data, not its contents: counts, dates and errors only."""
    coordinator = getattr(entry, "runtime_data", None)
    data = getattr(coordinator, "data", None)
    return {
        "entry_data": redact(dict(entry.data), BANK_TO_REDACT),
        "options": redact(
            {k: v for k, v in entry.options.items() if k != OPT_RULES}, BANK_TO_REDACT
        ),
        "rules_lines": len((entry.options.get(OPT_RULES) or "").splitlines()),
        "accounts": [
            {"type": a.get("cash_account_type"), "currency": a.get("currency")}
            for a in entry.data.get(CONF_ACCOUNTS) or []
        ],
        "sync": None
        if data is None
        else {
            "last_sync": data.last_sync.isoformat() if data.last_sync else None,
            "last_error": data.last_error,
            "valid_until": data.valid_until.isoformat() if data.valid_until else None,
            "period": [data.period_start.isoformat(), data.period_end.isoformat()],
            "transactions_per_category": {
                c: len(b.get("transactions", [])) for c, b in data.categories.items()
            },
            "has_savings": data.savings is not None,
            "balances": len(data.balances),
            "pay_period": _period_flags(data),
        },
    }


def _period_flags(data: Any) -> dict[str, Any] | None:
    """How the pay period and the wallets were worked out; flags and counts only."""
    period = data.period
    if period is None:
        return None
    return {
        "from_salary": period.from_salary,
        "late": period.late,
        "override": period.override,
        "periods_seen": data.periods_seen,
        "wallet_mode": data.mode,
        "has_goal": data.goal is not None,
    }
