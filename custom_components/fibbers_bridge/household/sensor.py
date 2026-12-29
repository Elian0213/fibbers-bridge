"""The household's sensors: day budget, money health, savings, spending per category."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from ..const import DOMAIN
from ..finance import fixed_costs
from ..finance.health import VERDICTS
from ..finance.kinds import DEFAULT_CURRENCY
from .button import USE_CALCULATED_AMOUNT
from .coordinator import HouseholdConfigEntry, HouseholdCoordinator
from .data import bank_entries
from .entity import HouseholdEntity
from .number import SAVE_THIS_PERIOD

if TYPE_CHECKING:
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HouseholdConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    categories = [
        CategorySensor(coordinator, c.key, c.label) for c in coordinator.config.rules.categories
    ]
    _drop_old_categories(hass, entry, {sensor.unique_id for sensor in categories})
    async_add_entities(
        [DayBudgetSensor(coordinator), MoneyHealthSensor(coordinator), SavingsSensor(coordinator)]
    )
    async_add_entities(categories)


def _drop_old_categories(
    hass: HomeAssistant, entry: HouseholdConfigEntry, keep: set[str | None]
) -> None:
    """A category taken out of the rules doesn't linger as unavailable."""
    registry = er.async_get(hass)
    for old in er.async_entries_for_config_entry(registry, entry.entry_id):
        if old.unique_id.startswith("household_category_") and old.unique_id not in keep:
            registry.async_remove(old.entity_id)


class _HouseholdSensor(HouseholdEntity, SensorEntity):
    def _balance_sensor(self, key: str) -> str | None:
        """The balance sensor of an account, whatever it was renamed to."""
        registry = er.async_get(self.hass)
        entries = [entry.entry_id for entry in bank_entries(self.hass)]
        ids = (
            registry.async_get_entity_id("sensor", DOMAIN, f"{entry_id}_balance_{key}")
            for entry_id in entries
        )
        return next((one for one in ids if one), None)


class _MoneySensor(_HouseholdSensor):
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 2

    @property
    def native_unit_of_measurement(self) -> str:
        return self._data.currency if self.coordinator.data else DEFAULT_CURRENCY


class SavingsSensor(_MoneySensor):
    """The household's savings, month by month, and the pace to the goal."""

    _attr_translation_key = "household_savings"
    _attr_state_class = SensorStateClass.TOTAL
    _unrecorded_attributes = frozenset(
        {"months", "paydays_remaining", "plan", "outlook", "moves", "unplaced"}
    )

    def __init__(self, coordinator: HouseholdCoordinator) -> None:
        super().__init__(coordinator, "savings")

    @property
    def native_value(self) -> float | None:
        return self._data.savings["balance"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        found = self._data.savings
        moves = [
            {
                **{k: v for k, v in move.items() if k != "key"},
                "entity": move["key"] and self._balance_sensor(move["key"]),
            }
            for move in found["moves"]
        ]
        return {**{k: v for k, v in found.items() if k != "balance"}, "moves": moves}


class DayBudgetSensor(_MoneySensor):
    """What's left to spend today, with tomorrow, the week ahead and the week before."""

    _attr_translation_key = "day_budget"
    _unrecorded_attributes = frozenset(
        {
            "today",
            "yesterday",
            "unbooked",
            "tomorrow",
            "week_from_tomorrow",
            "this_week",
            "last_week",
            "period",
            "next_income",
            "explanation_params",
            "period_flow",
            "calculation",
            "next_period",
            "saving",
            "insights",
            "income_check",
            "incomes",
            "fixed_costs",
            "fixed_costs_due",
            "fixed_costs_summary",
        }
    )

    def __init__(self, coordinator: HouseholdCoordinator) -> None:
        super().__init__(coordinator, "day_budget")

    @property
    def native_value(self) -> float | None:
        return self._data.day_budget["today"]["left"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self._data
        return {
            **data.day_budget,
            "saving": self._saving(),
            "unbooked": self._unbooked(),
            "currency": data.currency,
            "incomes": [i.as_dict() for i in data.incomes],
            "fixed_costs": fixed_costs.rows(data.fixed_costs, data.fixed_due),
            "fixed_costs_due": [
                {
                    **due.as_dict(),
                    "group": (group := data.groups.get(due.cost)),
                    "rent": group == "rent",
                    "set_aside": self.coordinator.set_aside_for(due),
                }
                for due in data.fixed_due
            ],
            "fixed_costs_summary": fixed_costs.summary(data.fixed_due),
        }

    def _unbooked(self) -> dict[str, Any] | None:
        """With the balance sensor of each account instead of its key."""
        if (found := self._data.day_budget["unbooked"]) is None:
            return None
        accounts = [
            {
                **{k: v for k, v in one.items() if k != "key"},
                "entity": self._balance_sensor(one["key"]),
            }
            for one in found["accounts"]
        ]
        return {**found, "accounts": accounts}

    def _saving(self) -> dict[str, Any] | None:
        """With the entities that change the amount, whatever they were renamed to."""
        if (saving := self._data.day_budget["saving"]) is None:
            return None
        registry = er.async_get(self.hass)
        return {
            **saving,
            "number": registry.async_get_entity_id(
                "number", DOMAIN, f"household_{SAVE_THIS_PERIOD}"
            ),
            "reset": registry.async_get_entity_id(
                "button", DOMAIN, f"household_{USE_CALCULATED_AMOUNT}"
            ),
        }


class MoneyHealthSensor(_HouseholdSensor):
    """Good, almost or attention, with the signals behind it and what would help."""

    _attr_translation_key = "money_health"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(VERDICTS)
    _unrecorded_attributes = frozenset({"signals", "advice"})

    def __init__(self, coordinator: HouseholdCoordinator) -> None:
        super().__init__(coordinator, "money_health")

    @property
    def native_value(self) -> str:
        return self._data.health["verdict"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"signals": self._data.health["signals"], "advice": self._data.health["advice"]}


class CategorySensor(_MoneySensor):
    """Spent in one category this pay period, over every bank (refunds subtracted)."""

    _attr_translation_key = "category"
    _unrecorded_attributes = frozenset({"transactions"})

    def __init__(self, coordinator: HouseholdCoordinator, category: str, label: str) -> None:
        super().__init__(coordinator, f"category_{category}")
        self._category = category
        self._attr_translation_placeholders = {"category": label}
        self.entity_id = f"sensor.bank_{category}_periode"  # the id the finance cards read

    @property
    def native_value(self) -> float:
        return self._data.categories.get(self._category, {}).get("total", 0.0)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self._data
        return {
            "transactions": data.categories.get(self._category, {}).get("transactions", []),
            "period_start": data.period.start.isoformat(),
            "period_end": data.period.last_day(data.today).isoformat(),
        }
