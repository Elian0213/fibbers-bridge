"""Services and websocket commands exist as soon as the integration is set up."""

from __future__ import annotations

from custom_components.fibbers_bridge.const import DOMAIN
from custom_components.fibbers_bridge.runtime import bridge_data
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component


async def test_services_without_any_entry(hass: HomeAssistant, hass_ws_client) -> None:
    assert await async_setup_component(hass, DOMAIN, {})
    for service in ("atv_swipe", "atv_key", "tv_send_keys", "probe_fire"):
        assert hass.services.has_service(DOMAIN, service)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "fibbers_bridge/ambilight_sources"})
    reply = await client.receive_json()
    assert reply["success"] and reply["result"] == {"sources": []}


async def test_stop_cancels_touch_lanes(hass: HomeAssistant) -> None:
    from custom_components.fibbers_bridge.appletv.touch import lane_for

    assert await async_setup_component(hass, DOMAIN, {})
    lane = lane_for(bridge_data(hass).touch_lanes, "atv")
    cancelled = []
    lane.cancel = lambda: cancelled.append(True)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert cancelled
