"""Websocket commands: result and error shapes, against a fake Philips source."""

from __future__ import annotations

import pytest

from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.philips import jointspace, services, tvsettings
from custom_components.fibbers_bridge.runtime import bridge_data
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component


@pytest.fixture
async def client(hass: HomeAssistant, hass_ws_client, monkeypatch: pytest.MonkeyPatch):
    assert await async_setup_component(hass, DOMAIN, {})
    real_get_source = services.get_source
    fake = object()
    monkeypatch.setattr(
        services,
        "get_source",
        lambda hass_, entry_id: fake if entry_id == "tv" else real_get_source(hass_, entry_id),
    )

    async def list_settings(source, *, refresh=False):
        return {"controls": [], "refresh": refresh}

    async def read_current(source, node_ids):
        if 0 in node_ids:
            raise jointspace.JointSpaceError(403, "menuitems/settings/current")
        return {nid: {"node_id": nid} for nid in node_ids}

    async def write_node(source, node_id, value=None, data=None):
        return {"node_id": node_id, "changed": True, "value": value}

    monkeypatch.setattr(tvsettings, "list_settings", list_settings)
    monkeypatch.setattr(tvsettings, "read_current", read_current)
    monkeypatch.setattr(tvsettings, "write_node", write_node)
    return await hass_ws_client(hass)


async def _ask(client, **msg):
    await client.send_json_auto_id(msg)
    return await client.receive_json()


async def test_settings_list(client) -> None:
    reply = await _ask(client, type="fibbers_bridge/tv_settings_list", entry_id="tv", refresh=True)
    assert reply["success"] and reply["result"] == {"controls": [], "refresh": True}


async def test_settings_get(client) -> None:
    reply = await _ask(client, type="fibbers_bridge/tv_settings_get", entry_id="tv", node_ids=[710])
    assert reply["result"] == {"nodes": [{"node_id": 710}]}


async def test_settings_set(client) -> None:
    reply = await _ask(
        client, type="fibbers_bridge/tv_settings_set", entry_id="tv", node_id=710, value=5
    )
    assert reply["result"]["changed"] is True


async def test_tv_error_is_a_bridge_error(client) -> None:
    reply = await _ask(client, type="fibbers_bridge/tv_settings_get", entry_id="tv", node_ids=[0])
    assert not reply["success"]
    assert reply["error"]["code"] == "fibbers_bridge_error"
    assert "403" in reply["error"]["message"]


async def test_unknown_source(client) -> None:
    reply = await _ask(client, type="fibbers_bridge/tv_settings_list", entry_id="nope")
    assert reply["error"]["code"] == "fibbers_bridge_error"


async def test_probe_annotate_takes_entry_id(client, hass: HomeAssistant) -> None:
    created = await hass.services.async_call(
        DOMAIN, "probe_notebook_create", {"name": "n"}, blocking=True, return_response=True
    )
    await hass.services.async_call(
        DOMAIN,
        "probe_note",
        {"notebook": created["id"], "text": "x"},
        blocking=True,
        return_response=True,
    )
    reply = await _ask(
        client, type="fibbers_bridge/probe_annotate", notebook=created["id"], outcome="works"
    )
    assert reply["success"] and reply["result"]["outcome"] == "works"


async def test_ambilight_subscribe_filters_by_target(client, hass: HomeAssistant) -> None:
    reply = await _ask(client, type="fibbers_bridge/ambilight_subscribe", target="light.a")
    assert reply["success"]
    fanout = bridge_data(hass).subscribers
    fanout.send("light.b", {"target": "light.b"})
    fanout.send("light.a", {"target": "light.a"})
    event = await client.receive_json()
    assert event["event"] == {"target": "light.a"}


def test_fanout_drops_a_dead_sender() -> None:
    from custom_components.fibbers_bridge.philips.fanout import Fanout

    fanout, got = Fanout(), []

    def dead(payload):
        raise ConnectionError

    fanout.add(None, dead)
    unsubscribe = fanout.add("nb", got.append)
    fanout.send("nb", {"x": 1})
    assert got == [{"x": 1}] and len(fanout) == 1
    unsubscribe()
    assert len(fanout) == 0
