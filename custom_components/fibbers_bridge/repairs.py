"""Repairs: remove the sensors the household replaced, in one click."""

from __future__ import annotations

from typing import Any

from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import entity_registry as er

from .bank.sensor import REPLACED, REPLACEMENTS
from .const import DOMAIN


def replaced_entities(hass: HomeAssistant, entry_id: str) -> list[str]:
    registry = er.async_get(hass)
    return [
        entity_id
        for suffix in REPLACED
        if (entity_id := registry.async_get_entity_id("sensor", DOMAIN, f"{entry_id}_{suffix}"))
    ]


class RemoveReplacedFlow(RepairsFlow):
    def __init__(self, entry_id: str) -> None:
        self._entry_id = entry_id

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        old = replaced_entities(self.hass, self._entry_id)
        if user_input is not None:
            registry = er.async_get(self.hass)
            for entity_id in old:
                registry.async_remove(entity_id)
            return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={"old": ", ".join(old), "new": REPLACEMENTS},
        )


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    return RemoveReplacedFlow(str((data or {})["entry_id"]))
