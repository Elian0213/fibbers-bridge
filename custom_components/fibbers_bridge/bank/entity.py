"""Base entities: one bank entry's, and the household's."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ..const import CONF_ASPSP, DOMAIN
from .coordinator import BankCoordinator, BankData
from .household_coordinator import HouseholdCoordinator, HouseholdData


class BankEntity(CoordinatorEntity[BankCoordinator]):
    """An entity of one bank entry, on that bank's device."""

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


class HouseholdEntity(CoordinatorEntity[HouseholdCoordinator]):
    """A household entity: one per household, whichever entry hosts it."""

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
