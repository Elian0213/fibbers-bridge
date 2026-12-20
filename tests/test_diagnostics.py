"""Diagnostics redact what core philips_js redacts."""

from __future__ import annotations

from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fibbers_bridge.const import CONF_SYSTEM, DOMAIN
from custom_components.fibbers_bridge.diagnostics import async_get_config_entry_diagnostics


async def test_system_ids_are_redacted(hass: HomeAssistant) -> None:
    hass.data[DOMAIN] = {"sources": {}, "syncs": {}}
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "192.0.2.30",
            CONF_USERNAME: "dummy-user",
            CONF_PASSWORD: "dummy-pass",
            CONF_SYSTEM: {
                "name": "TV",
                "serialnumber_encrypted": "dummy-serial-enc",
                "serialnumber": "dummy-serial",
                "deviceid_encrypted": "dummy-id-enc",
                "deviceid": "dummy-id",
            },
        },
    )
    diag = await async_get_config_entry_diagnostics(hass, entry)
    data = diag["entry_data"]
    assert data[CONF_USERNAME] == data[CONF_PASSWORD] == "**REDACTED**"
    system = data[CONF_SYSTEM]
    assert system["name"] == "TV"
    for key in ("serialnumber_encrypted", "serialnumber", "deviceid_encrypted", "deviceid"):
        assert system[key] == "**REDACTED**"
