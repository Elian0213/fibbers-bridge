"""What the household still wants to save this period."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.core import HomeAssistant

from .coordinator import HouseholdConfigEntry, HouseholdCoordinator
from .entity import HouseholdEntity

if TYPE_CHECKING:
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

SAVE_THIS_PERIOD = "save_this_period"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HouseholdConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([SaveThisPeriodNumber(entry.runtime_data)])


class SaveThisPeriodNumber(HouseholdEntity, NumberEntity):
    """Still to move to savings before the next payday: the goal's amount until another is chosen."""

    _attr_translation_key = SAVE_THIS_PERIOD
    _attr_device_class = NumberDeviceClass.MONETARY
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = 1_000_000
    _attr_native_step = 0.01

    def __init__(self, coordinator: HouseholdCoordinator) -> None:
        super().__init__(coordinator, SAVE_THIS_PERIOD)

    @property
    def available(self) -> bool:
        return super().available and self._data.standing is not None

    @property
    def native_unit_of_measurement(self) -> str:
        return self._data.currency

    @property
    def native_value(self) -> float | None:
        return self._data.savings["needed_this_period"]

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_choose_savings(value)
