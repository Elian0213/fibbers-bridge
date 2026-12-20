"""Sensors for an Enable Banking entry, shaped for the Fibbers finance cards.

Entity ids follow the Fibbers sensor contract so the finance package picks them
up without any templates:

* `sensor.bank_<category>_periode` — spent this pay period, `transactions` attribute
* `sensor.spaarrekening` — savings balance with `last_withdrawal`, `months`,
  `today_in`, `today_out`
* `sensor.bank_extra_inkomen` — running total of income that isn't salary

plus a balance per account and two diagnostic timestamps (last sync, access end).
The transaction lists are kept out of the recorder: they're bulky, they change on
every sync, and the history database is no place for a copy of your bank statement.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .bank import BankCoordinator, BankData, account_key, account_label
from .const import CONF_ASPSP, DOMAIN


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: BankCoordinator = entry.runtime_data
    _remove_dropped_categories(hass, entry, coordinator.categories)
    entities: list[SensorEntity] = [
        CategorySensor(coordinator, category) for category in coordinator.categories
    ]
    entities.append(ExtraIncomeSensor(coordinator))
    if coordinator.savings_key in {account_key(a) for a in coordinator.accounts}:
        entities.append(SavingsSensor(coordinator))
    entities.extend(BalanceSensor(coordinator, account) for account in coordinator.accounts)
    entities.append(LastSyncSensor(coordinator))
    entities.append(AccessEndsSensor(coordinator))
    async_add_entities(entities)


def _remove_dropped_categories(
    hass: HomeAssistant, entry: ConfigEntry, categories: list[str]
) -> None:
    """A category taken out of the rules shouldn't linger as an unavailable sensor."""
    registry = er.async_get(hass)
    keep = {f"{entry.entry_id}_category_{c}" for c in categories}
    prefix = f"{entry.entry_id}_category_"
    for reg_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if reg_entry.unique_id.startswith(prefix) and reg_entry.unique_id not in keep:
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
        self._attr_name = f"{category.replace('_', ' ').capitalize()} this period"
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
    _attr_name = "Extra income"

    def __init__(self, coordinator: BankCoordinator) -> None:
        super().__init__(coordinator, "extra_income")
        self.entity_id = "sensor.bank_extra_inkomen"

    @property
    def native_value(self) -> float:
        return self._data.extra_income_total


class SavingsSensor(_MoneySensor):
    """The savings account: balance plus what Fibbers' savings card reads."""

    _attr_icon = "mdi:piggy-bank-outline"
    _attr_name = "Savings account"
    _attr_state_class = SensorStateClass.TOTAL
    _unrecorded_attributes = frozenset({"months"})

    def __init__(self, coordinator: BankCoordinator) -> None:
        super().__init__(coordinator, "savings")
        self.entity_id = "sensor.spaarrekening"

    @property
    def native_value(self) -> float | None:
        savings = self._data.savings or {}
        return savings.get("balance")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        savings = dict(self._data.savings or {})
        savings.pop("balance", None)
        return savings


class BalanceSensor(_MoneySensor):
    """The balance of one account."""

    _attr_icon = "mdi:bank-outline"
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, coordinator: BankCoordinator, account: dict[str, Any]) -> None:
        self._key = account_key(account)
        super().__init__(coordinator, f"balance_{self._key}")
        self._attr_name = f"{account_label(account)} balance"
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
        return {"account_type": self._account_type}


class LastSyncSensor(_BankEntity):
    """When the bank was last read, and why the last attempt failed (if it did)."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "Last sync"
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
    _attr_name = "Bank access ends"
    _attr_icon = "mdi:shield-key-outline"

    def __init__(self, coordinator: BankCoordinator) -> None:
        super().__init__(coordinator, "valid_until")

    @property
    def native_value(self):
        return self._data.valid_until
