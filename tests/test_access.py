"""Probe services that write files or fire arbitrary calls are admin-only."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.runtime import bridge_data
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.exceptions import Unauthorized


async def _setup(hass: HomeAssistant) -> str:
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    result = await hass.services.async_call(
        DOMAIN, "probe_notebook_create", {"name": "n"}, blocking=True, return_response=True
    )
    return result["id"]


@pytest.mark.parametrize(
    ("service", "data"),
    [
        ("probe_fire", {"kind": "service", "stimulus": {"domain": "x", "service": "y"}}),
        ("probe_promote", {"name": "m"}),
        ("probe_notebook_delete", {}),
    ],
)
async def test_probe_writes_need_admin(
    hass: HomeAssistant, hass_read_only_user, service: str, data: dict
) -> None:
    notebook = await _setup(hass)
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            service,
            {"notebook": notebook, **data},
            blocking=True,
            return_response=service != "probe_notebook_delete",
            context=Context(user_id=hass_read_only_user.id),
        )


async def test_settings_sweep_needs_admin(hass: HomeAssistant, hass_read_only_user) -> None:
    await _setup(hass)
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "tv_settings_sweep",
            {"entry_id": "x", "start": 1, "end": 2},
            blocking=True,
            return_response=True,
            context=Context(user_id=hass_read_only_user.id),
        )


async def test_fired_service_runs_as_the_caller(hass: HomeAssistant, hass_admin_user) -> None:
    notebook = await _setup(hass)
    seen: list[Context] = []

    async def record(call: ServiceCall) -> None:
        seen.append(call.context)

    hass.services.async_register("test", "record", record)
    await hass.services.async_call(
        DOMAIN,
        "probe_fire",
        {
            "notebook": notebook,
            "kind": "service",
            "stimulus": {"domain": "test", "service": "record"},
        },
        blocking=True,
        return_response=True,
        context=Context(user_id=hass_admin_user.id),
    )
    assert seen[0].user_id == hass_admin_user.id


@pytest.mark.parametrize("command", ["probe_fire", "probe_annotate"])
async def test_probe_websocket_needs_admin(
    hass: HomeAssistant, hass_ws_client, hass_read_only_access_token, command: str
) -> None:
    notebook = await _setup(hass)
    client = await hass_ws_client(hass, hass_read_only_access_token)
    msg = {"type": f"fibbers_bridge/{command}", "notebook": notebook}
    if command == "probe_fire":
        msg |= {"kind": "service", "stimulus": {"domain": "x", "service": "y"}}
    await client.send_json_auto_id(msg)
    reply = await client.receive_json()
    assert not reply["success"]
    assert reply["error"]["code"] == "unauthorized"


async def test_subscribe_to_an_unknown_notebook(hass: HomeAssistant, hass_ws_client) -> None:
    await _setup(hass)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "fibbers_bridge/probe_subscribe", "notebook": "nope"})
    reply = await client.receive_json()
    assert not reply["success"]
    assert reply["error"]["code"] == "not_found"
    assert not bridge_data(hass).probe_subscribers


async def test_probe_fire_http_failure_is_a_ha_error(
    hass: HomeAssistant, hass_admin_user, monkeypatch: pytest.MonkeyPatch
) -> None:
    from custom_components.fibbers_bridge.philips import jointspace
    from custom_components.fibbers_bridge.probe import notebook as probe
    from homeassistant.exceptions import HomeAssistantError

    notebook = await _setup(hass)

    async def failing(*args, **kwargs):
        raise jointspace.JointSpaceError(403, "x")

    monkeypatch.setattr(probe, "get_source", lambda hass, entry_id: object())
    monkeypatch.setattr(jointspace, "request_json", failing)
    with pytest.raises(HomeAssistantError, match="403"):
        await hass.services.async_call(
            DOMAIN,
            "probe_fire",
            {"notebook": notebook, "kind": "http", "entry_id": "e", "stimulus": {"path": "x"}},
            blocking=True,
            return_response=True,
            context=Context(user_id=hass_admin_user.id),
        )
