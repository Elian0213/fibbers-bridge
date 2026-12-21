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
    OPT_ACCOUNT_ROLES,
    OPT_ALLOWANCE_MATCH,
    OPT_ALLOWANCE_PERSON,
    OPT_EXTRA_OWN_IBANS,
    OPT_FIXED_COSTS,
    OPT_GOAL_AMOUNT,
    OPT_INCOME_MATCH,
    OPT_MAIN_EARNER,
    OPT_PERSON_NAME,
    OPT_RULES,
    OPT_SAVINGS_ACCOUNT,
    OPT_SAVINGS_ANCHOR_AMOUNT,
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
# session, no IBANs or account ids, no names, amounts or counterparties. The
# transaction database isn't included at all.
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
    OPT_EXTRA_OWN_IBANS,
    OPT_SAVINGS_ACCOUNT,  # an account's identification hash
    OPT_ACCOUNT_ROLES,  # keyed by them
    CONF_REDIRECT_URL,  # may hold the user's own HA address
    OPT_PERSON_NAME,
    OPT_MAIN_EARNER,
    OPT_ALLOWANCE_PERSON,
    OPT_INCOME_MATCH,  # employers' names
    OPT_ALLOWANCE_MATCH,
    OPT_FIXED_COSTS,  # counterparties and amounts
    OPT_GOAL_AMOUNT,
    OPT_SAVINGS_ANCHOR_AMOUNT,
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    from homeassistant.components.diagnostics import async_redact_data  # noqa: PLC0415

    if entry.data.get(CONF_KIND) == KIND_BANK:
        return _bank_diagnostics(hass, entry, async_redact_data)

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


def _bank_diagnostics(hass: HomeAssistant, entry: ConfigEntry, redact: Any) -> dict[str, Any]:
    """Shape of the data, not its contents: counts, dates, flags and errors only."""
    from .bank.settings import RULES, settings  # noqa: PLC0415

    coordinator = getattr(entry, "runtime_data", None)
    data = getattr(coordinator, "data", None)
    return {
        "entry_data": redact(dict(entry.data), BANK_TO_REDACT),
        "options": redact(
            {k: v for k, v in entry.options.items() if k != OPT_RULES}, BANK_TO_REDACT
        ),
        "rules_lines": len(str(settings(hass).data[RULES]).splitlines()),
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
            "balances": len(data.balances),
            "pay_period": _period_flags(data),
        },
        "household": _household_flags(hass, entry),
    }


def _period_flags(data: Any) -> dict[str, Any] | None:
    """How this entry's pay period was worked out; flags and counts only."""
    period = data.period
    if period is None:
        return None
    return {
        "from_salary": period.from_salary,
        "late": period.late,
        "override": period.override,
        "periods_seen": data.periods_seen,
    }


def _household_flags(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any] | None:
    """On the entry that hosts it: how the household was worked out."""
    from .bank.coordinator import household  # noqa: PLC0415
    from .bank.household_coordinator import BANKS  # noqa: PLC0415

    banks = hass.data.get(DOMAIN, {}).get(BANKS)
    host = banks.host if banks is not None else None
    if host is None or host.config_entry.entry_id != entry.entry_id or host.data is None:
        return None
    data = host.data
    return {
        "entries": len(banks.coordinators),
        "persons": len(household(hass).persons),
        "accounts_by_role": {
            role: len(household(hass).keys(role)) for role in ("person", "joint", "savings")
        },
        "incomes": [
            {"kind": i.kind, "seen": len(i.starts), "late": i.late} for i in data.incomes
        ],
        "main_earner_known": data.main is not None,
        "period_from_salary": data.period.from_salary,
        "fixed_costs": len(data.fixed_costs),
        "has_goal": data.savings["goal"] is not None,
        "budget_days_kept": len(data.plan.history),
        "explanation": data.day_budget["explanation_key"],
        "verdict": data.health["verdict"],
    }
