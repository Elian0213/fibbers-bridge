"""Philips TV actions: Ambilight sync, the settings tree, remote keys and macros."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv

from ..actions import ONLY, OPTIONAL, Service, ws_twin
from ..const import (
    AMBILIGHT_MODES,
    DEFAULT_KEY_DELAY_MS,
    DEFAULT_MODE,
    DEFAULT_RATE_HZ,
    MAX_RATE_HZ,
    MAX_SWEEP_NODES,
    MAX_WAIT_MS,
    MIN_RATE_HZ,
)
from ..runtime import bridge_data
from . import macros, remote, tvsettings
from .ambilight import get_source, list_sources, snapshot, start_sync, stop_sync
from .tvprobe import probe_capabilities

_AMBILIGHT_START_FIELDS = {
    vol.Required("entry_id"): cv.string,
    vol.Required("target"): cv.entity_id,
    vol.Optional("rate", default=DEFAULT_RATE_HZ): vol.All(
        vol.Coerce(int), vol.Range(min=MIN_RATE_HZ, max=MAX_RATE_HZ)
    ),
    vol.Optional("mode", default=DEFAULT_MODE): vol.In(AMBILIGHT_MODES),
}
_AMBILIGHT_STOP_FIELDS = {vol.Required("target"): cv.entity_id}
_AMBILIGHT_PROBE_FIELDS = {
    vol.Required("entry_id"): cv.string,
    vol.Optional("mode", default=DEFAULT_MODE): vol.In(AMBILIGHT_MODES),
}
_TV_PROBE_FIELDS = {
    vol.Required("entry_id"): cv.string,
    vol.Optional("include_raw", default=False): cv.boolean,
}
_TV_SETTINGS_LIST_FIELDS = {
    vol.Required("entry_id"): cv.string,
    vol.Optional("refresh", default=False): cv.boolean,
}
_TV_SETTINGS_GET_FIELDS = {
    vol.Required("entry_id"): cv.string,
    vol.Required("node_ids"): [vol.Coerce(int)],
}
_TV_SETTINGS_SET_FIELDS = {
    vol.Required("entry_id"): cv.string,
    vol.Required("node_id"): vol.Coerce(int),
    vol.Optional("value"): object,  # any JSON scalar/list the node takes
    vol.Optional("data"): dict,
}
_NODE_ID = vol.All(vol.Coerce(int), vol.Range(min=0, max=100000))
_WAIT_MS = vol.All(vol.Coerce(int), vol.Range(min=0, max=MAX_WAIT_MS))


def _sweep_span(data: dict[str, Any]) -> dict[str, Any]:
    if data["end"] < data["start"]:
        raise vol.Invalid("end must not be before start")
    if (data["end"] - data["start"]) // data["step"] + 1 > MAX_SWEEP_NODES:
        raise vol.Invalid(f"a sweep reads at most {MAX_SWEEP_NODES} node ids")
    return data


SWEEP_SCHEMA = vol.Schema(
    vol.All(
        {
            vol.Required("entry_id"): cv.string,
            vol.Required("start"): _NODE_ID,
            vol.Required("end"): _NODE_ID,
            vol.Optional("step", default=1): vol.All(vol.Coerce(int), vol.Range(min=1)),
        },
        _sweep_span,
    )
)
_TV_SEND_KEYS_FIELDS = {
    vol.Required("entry_id"): cv.string,
    vol.Required("keys"): list,
    vol.Optional("delay_ms", default=DEFAULT_KEY_DELAY_MS): _WAIT_MS,
    vol.Optional("settle_ms"): _WAIT_MS,
    vol.Optional("anchor"): vol.In(["home"]),
}
_TV_MACRO_FIELDS = {
    vol.Required("entry_id"): cv.string,
    vol.Required("macro"): cv.string,
    vol.Optional("args"): dict,
}
_TV_MACRO_LIST_FIELDS = {vol.Required("entry_id"): cv.string}


async def _ambilight_start(hass: HomeAssistant, data: dict[str, Any], context: Context) -> None:
    await start_sync(
        hass, entry_id=data["entry_id"], target=data["target"], rate=data["rate"], mode=data["mode"]
    )


async def _ambilight_stop(hass: HomeAssistant, data: dict[str, Any], context: Context) -> None:
    await stop_sync(hass, data["target"])


async def _ambilight_probe(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return await get_source(hass, data["entry_id"]).probe(data["mode"])


async def _tv_probe_settings(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    source = get_source(hass, data["entry_id"])
    return await probe_capabilities(source, include_raw=data["include_raw"])


async def _tv_settings_list(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return await tvsettings.list_settings(
        get_source(hass, data["entry_id"]), refresh=data["refresh"]
    )


async def _tv_settings_get(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    current = await tvsettings.read_current(get_source(hass, data["entry_id"]), data["node_ids"])
    return {"nodes": list(current.values())}


async def _tv_settings_set(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return await tvsettings.write_node(
        get_source(hass, data["entry_id"]), data["node_id"], data.get("value"), data.get("data")
    )


async def _tv_settings_sweep(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return await tvsettings.sweep_settings(
        get_source(hass, data["entry_id"]), data["start"], data["end"], data["step"]
    )


async def _tv_send_keys(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return await remote.send_keys(
        hass,
        get_source(hass, data["entry_id"]),
        data["keys"],
        delay_ms=data["delay_ms"],
        settle_ms=data.get("settle_ms"),
        anchor=data.get("anchor") == "home",
    )


async def _tv_macro(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    source = get_source(hass, data["entry_id"])
    return await macros.run_macro(hass, source, data["macro"], data.get("args"))


async def _tv_macro_list(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return {"macros": await macros.list_macros(hass, get_source(hass, data["entry_id"]))}


@websocket_api.websocket_command(
    {
        vol.Required("type"): "fibbers_bridge/ambilight_subscribe",
        vol.Optional("target"): cv.entity_id,
    }
)
@callback
def _ws_ambilight_subscribe(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Stream colour updates (optionally for one light); replay the current state first."""
    target = msg.get("target")

    @callback
    def forward(payload: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg["id"], payload))

    connection.subscriptions[msg["id"]] = bridge_data(hass).subscribers.add(target, forward)
    connection.send_result(msg["id"])
    for snap in snapshot(hass, target):
        forward(snap)


@websocket_api.websocket_command({vol.Required("type"): "fibbers_bridge/ambilight_sources"})
@callback
def _ws_ambilight_sources(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """The paired Philips TVs, for a card's source picker."""
    connection.send_result(msg["id"], {"sources": list_sources(hass)})


SERVICES = (
    Service("ambilight_start", _ambilight_start, _AMBILIGHT_START_FIELDS),
    Service("ambilight_stop", _ambilight_stop, _AMBILIGHT_STOP_FIELDS),
    Service("ambilight_probe", _ambilight_probe, _AMBILIGHT_PROBE_FIELDS, ONLY),
    Service("tv_probe_settings", _tv_probe_settings, _TV_PROBE_FIELDS, ONLY),
    Service("tv_settings_list", _tv_settings_list, _TV_SETTINGS_LIST_FIELDS, ONLY),
    Service("tv_settings_get", _tv_settings_get, _TV_SETTINGS_GET_FIELDS, ONLY),
    Service("tv_settings_set", _tv_settings_set, _TV_SETTINGS_SET_FIELDS, ONLY),
    Service("tv_settings_sweep", _tv_settings_sweep, SWEEP_SCHEMA, ONLY, admin=True),
    Service("tv_send_keys", _tv_send_keys, _TV_SEND_KEYS_FIELDS, OPTIONAL),
    Service("tv_macro", _tv_macro, _TV_MACRO_FIELDS, OPTIONAL),
    Service("tv_macro_list", _tv_macro_list, _TV_MACRO_LIST_FIELDS, ONLY),
)
WS_COMMANDS = (
    _ws_ambilight_subscribe,
    _ws_ambilight_sources,
    ws_twin("tv_settings_list", _TV_SETTINGS_LIST_FIELDS, _tv_settings_list),
    ws_twin("tv_settings_get", _TV_SETTINGS_GET_FIELDS, _tv_settings_get),
    ws_twin("tv_settings_set", _TV_SETTINGS_SET_FIELDS, _tv_settings_set),
)
