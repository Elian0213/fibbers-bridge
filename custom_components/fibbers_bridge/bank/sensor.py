"""Sensors for an Enable Banking entry, shaped for the Fibbers finance cards.

Entity ids follow the Fibbers sensor contract so the finance package picks them
up without any templates:

* `sensor.bank_<category>_periode` — spent this pay period, `transactions` attribute
* `sensor.bank_extra_inkomen` — running total of income that isn't salary

plus a balance per account, `sensor.bank_next_payday` from this entry's salary,
and two diagnostic timestamps (last sync, access end). Breakdowns and history
are websocket queries (bank_query, bank_periods), not sensors.

The entry that hosts the household adds the household's sensors, on a device
named Household: `sensor.household_day_budget`, `sensor.household_money_health` and
`sensor.household_savings`. List and dict attributes are kept out of the recorder.

Sensors the household's replaced (`REPLACED`) stay registered until the user
removes them, with a Repairs issue naming what replaces them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .coordinator import BankCoordinator, BankData, period_view
from .household_coordinator import BANKS, HouseholdCoordinator, HouseholdData
from ..const import CONF_ASPSP, DOMAIN, ISSUE_ENTITIES_REPLACED, MIGRATION_DOCS_URL
from .logic.health import VERDICTS
from .logic.household import account_key, account_label

if TYPE_CHECKING:
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator: BankCoordinator = entry.runtime_data
    entities: list[SensorEntity] = [
        CategorySensor(coordinator, category) for category in coordinator.categories
    ]
    entities.append(ExtraIncomeSensor(coordinator))
    entities.extend(BalanceSensor(coordinator, account) for account in coordinator.accounts)
    entities.append(NextPaydaySensor(coordinator))
    entities.append(LastSyncSensor(coordinator))
    entities.append(AccessEndsSensor(coordinator))
    host = hass.data[DOMAIN][BANKS].host
    if host is not None and host.config_entry.entry_id == entry.entry_id:
        entities.extend(
            cls(host) for cls in (DayBudgetSensor, MoneyHealthSensor, HouseholdSavingsSensor)
        )
    replaced = {f"{entry.entry_id}_{suffix}" for suffix in REPLACED}
    _remove_stale(hass, entry, {e.unique_id for e in entities} | replaced)
    async_add_entities(entities)

    @callback
    def removed(_: Event[er.EventEntityRegistryUpdatedData]) -> None:
        _flag_replaced(hass, entry)

    _flag_replaced(hass, entry)
    entry.async_on_unload(
        hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, removed, event_filter=_is_removal)
    )


@callback
def _is_removal(data: er.EventEntityRegistryUpdatedData) -> bool:
    return data["action"] == "remove"


# The wallet and savings sensors, by unique id suffix, and what replaces them.
REPLACED = ("wallet_today", "wallet_week", "savings", "savings_goal")
REPLACEMENTS = "sensor.household_day_budget, sensor.household_savings"


@callback
def _flag_replaced(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """A Repairs issue while any of them is still registered; gone once they are."""
    registry = er.async_get(hass)
    old = [
        entity_id
        for suffix in REPLACED
        if (entity_id := registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{suffix}"))
    ]
    issue = f"{ISSUE_ENTITIES_REPLACED}_{entry.entry_id}"
    if not old:
        ir.async_delete_issue(hass, DOMAIN, issue)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue,
        is_fixable=True,
        data={"entry_id": entry.entry_id},
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_ENTITIES_REPLACED,
        translation_placeholders={"old": ", ".join(old), "new": REPLACEMENTS},
        learn_more_url=MIGRATION_DOCS_URL,
    )


def _remove_stale(hass: HomeAssistant, entry: ConfigEntry, keep: set[str | None]) -> None:
    """A dropped category, account or savings choice shouldn't linger as unavailable."""
    registry = er.async_get(hass)
    for reg_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if reg_entry.unique_id not in keep:
            registry.async_remove(reg_entry.entity_id)


class _BankEntity(CoordinatorEntity[BankCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator: BankCoordinator, suffix: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{suffix}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Enable Banking",
            model=str(entry.data.get(CONF_ASPSP) or "Bank"),
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://enablebanking.com/cp/applications",
        )

    @property
    def _data(self) -> BankData:
        return self.coordinator.data


class _MoneySensor(_BankEntity):
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 2

    @property
    def native_unit_of_measurement(self) -> str:
        return self._data.currency if self.coordinator.data else "EUR"


class CategorySensor(_MoneySensor):
    """Spent in one category this pay period (refunds subtracted)."""

    _attr_icon = "mdi:cart-outline"
    _unrecorded_attributes = frozenset({"transactions"})

    def __init__(self, coordinator: BankCoordinator, category: str) -> None:
        super().__init__(coordinator, f"category_{category}")
        self._category = category
        self._attr_translation_key = "category"
        self._attr_translation_placeholders = {
            "category": category.replace("_", " ").capitalize()
        }
        # The Fibbers contract name, so the finance package finds it as-is.
        self.entity_id = f"sensor.bank_{category}_periode"

    @property
    def native_value(self) -> float:
        return self._data.categories.get(self._category, {}).get("total", 0.0)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        bucket = self._data.categories.get(self._category, {})
        return {
            "transactions": bucket.get("transactions", []),
            "period_start": self._data.period_start.isoformat(),
            "period_end": self._data.period_end.isoformat(),
        }


class ExtraIncomeSensor(_MoneySensor):
    """Income that isn't salary, a refund or your own transfer, since setup."""

    _attr_icon = "mdi:cash-plus"
    # Monetary sensors only allow TOTAL; it only goes up and never resets.
    _attr_state_class = SensorStateClass.TOTAL
    _attr_last_reset = None
    _attr_translation_key = "extra_income"

    def __init__(self, coordinator: BankCoordinator) -> None:
        super().__init__(coordinator, "extra_income")
        self.entity_id = "sensor.bank_extra_inkomen"

    @property
    def native_value(self) -> float:
        return self._data.extra_income_total


class BalanceSensor(_MoneySensor):
    """The balance of one account."""

    _attr_icon = "mdi:bank-outline"
    _attr_state_class = SensorStateClass.TOTAL
    _unrecorded_attributes = frozenset({"recent_transactions"})

    def __init__(self, coordinator: BankCoordinator, account: dict[str, Any]) -> None:
        self._key = account_key(account)
        super().__init__(coordinator, f"balance_{self._key}")
        self._attr_translation_key = "balance"
        self._attr_translation_placeholders = {"account": account_label(account)}
        self._account_type = account.get("cash_account_type")

    @property
    def native_value(self) -> float | None:
        balance = self._data.balances.get(self._key)
        return balance[0] if balance else None

    @property
    def native_unit_of_measurement(self) -> str:
        balance = self.coordinator.data and self._data.balances.get(self._key)
        return balance[1] if balance else "EUR"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "account_type": self._account_type,
            "recent_transactions": self._data.recent.get(self._key, []),
        }


class LastSyncSensor(_BankEntity):
    """When the bank was last read, and why the last attempt failed (if it did)."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "last_sync"
    _attr_icon = "mdi:bank-transfer"

    def __init__(self, coordinator: BankCoordinator) -> None:
        super().__init__(coordinator, "last_sync")

    @property
    def native_value(self):
        return self._data.last_sync

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"last_error": self._data.last_error}


class AccessEndsSensor(_BankEntity):
    """When the bank consent ends; you're asked to renew it a week before."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "valid_until"
    _attr_icon = "mdi:shield-key-outline"

    def __init__(self, coordinator: BankCoordinator) -> None:
        super().__init__(coordinator, "valid_until")

    @property
    def native_value(self):
        return self._data.valid_until


class NextPaydaySensor(_BankEntity):
    """The next payday; the period runs from the salary that last arrived."""

    _attr_translation_key = "next_payday"
    _attr_device_class = SensorDeviceClass.DATE
    _attr_icon = "mdi:cash-clock"

    def __init__(self, coordinator: BankCoordinator) -> None:
        super().__init__(coordinator, "next_payday")
        self.entity_id = "sensor.bank_next_payday"

    @property
    def native_value(self):
        period = self._data.period
        return period.next_payday if period else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        period = self._data.period
        if period is None:
            return {}
        view = period_view(period, dt_util.now().date())
        return {
            "period_start": view["start"],
            "period_days": view["days"],
            "day": view["day"],
            "days_left": view["days_left"],
            "employer": self._data.employer,
            "override": view["override"],
            "late": view["late"],
            "from_salary": view["from_salary"],
        }


# --- the household ----------------------------------------------------------------------


class _HouseholdEntity(CoordinatorEntity[HouseholdCoordinator], SensorEntity):
    """A household sensor: one per household, whichever entry hosts it."""

    _attr_has_entity_name = True
    _key: str

    def __init__(self, coordinator: HouseholdCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"household_{self._key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, "household")},
            name="Household",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def _data(self) -> HouseholdData:
        return self.coordinator.data


class _HouseholdMoney(_HouseholdEntity):
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 2

    @property
    def native_unit_of_measurement(self) -> str:
        return self._data.currency if self.coordinator.data else "EUR"


class HouseholdSavingsSensor(_HouseholdMoney):
    """The household's savings, month by month, and the pace to the goal."""

    _key = "savings"
    _attr_translation_key = "household_savings"
    _attr_icon = "mdi:piggy-bank-outline"
    _attr_state_class = SensorStateClass.TOTAL
    _unrecorded_attributes = frozenset({"months", "paydays_remaining"})

    @property
    def native_value(self) -> float | None:
        return self._data.savings["balance"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attributes = dict(self._data.savings)
        attributes.pop("balance")
        attributes.pop("needed_this_period")
        return attributes


class DayBudgetSensor(_HouseholdMoney):
    """What's left to spend today, with tomorrow, the week ahead and the week before."""

    _key = "day_budget"
    _attr_translation_key = "day_budget"
    _attr_icon = "mdi:wallet-outline"
    _unrecorded_attributes = frozenset(
        {
            "today",
            "tomorrow",
            "week_from_tomorrow",
            "this_week",
            "last_week",
            "period",
            "next_income",
            "explanation_params",
            "incomes",
            "fixed_costs",
        }
    )

    @property
    def native_value(self) -> float | None:
        return self._data.day_budget["today"]["left"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self._data
        return {
            **data.day_budget,
            "currency": data.currency,
            "incomes": [i.as_dict() for i in data.incomes],
            "fixed_costs": [c.as_dict(data.period.start) for c in data.fixed_costs],
        }


class MoneyHealthSensor(_HouseholdEntity):
    """Good, almost or attention, with the signals behind it and what would help."""

    _key = "money_health"
    _attr_translation_key = "money_health"
    _attr_icon = "mdi:heart-pulse"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(VERDICTS)
    _unrecorded_attributes = frozenset({"signals", "advice"})

    @property
    def native_value(self) -> str:
        return self._data.health["verdict"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"signals": self._data.health["signals"], "advice": self._data.health["advice"]}
