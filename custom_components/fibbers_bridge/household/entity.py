"""The base entity of the household entry."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ..const import DOMAIN
from .coordinator import HouseholdCoordinator, HouseholdData


class HouseholdEntity(CoordinatorEntity[HouseholdCoordinator]):
    """An entity on the Household device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: HouseholdCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"household_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, "household")},
            name="Household",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def _data(self) -> HouseholdData:
        return self.coordinator.data
