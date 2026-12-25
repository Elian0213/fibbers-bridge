"""Back to the amount the savings goal asks for this period."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant

from .coordinator import HouseholdConfigEntry, HouseholdCoordinator
from .entity import HouseholdEntity

if TYPE_CHECKING:
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

USE_CALCULATED_AMOUNT = "use_calculated_amount"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HouseholdConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([UseCalculatedAmountButton(entry.runtime_data)])


class UseCalculatedAmountButton(HouseholdEntity, ButtonEntity):
    _attr_translation_key = USE_CALCULATED_AMOUNT

    def __init__(self, coordinator: HouseholdCoordinator) -> None:
        super().__init__(coordinator, USE_CALCULATED_AMOUNT)

    @property
    def available(self) -> bool:
        return super().available and self._data.standing is not None

    async def async_press(self) -> None:
        await self.coordinator.async_choose_savings(None)
