"""Probe journal actions: notebooks, firing stimuli, notes and macro export."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv

from ..actions import ONLY, Service, ws_twin
from ..const import PROBE_OUTCOMES
from ..philips.ambilight import ensure_store
from . import notebook

_PROBE_CREATE_FIELDS = {
    vol.Required("name"): cv.string,
    vol.Optional("target"): cv.string,
    vol.Optional("device"): dict,
}
_PROBE_DELETE_FIELDS = {vol.Required("notebook"): cv.string}
_PROBE_FIRE_FIELDS = {
    vol.Required("notebook"): cv.string,
    vol.Required("kind"): vol.In(["remote_key", "service", "http"]),
    vol.Optional("entry_id"): cv.string,
    vol.Optional("target"): cv.string,
    vol.Optional("stimulus", default=dict): dict,
}
_PROBE_ANNOTATE_FIELDS = {
    vol.Required("notebook"): cv.string,
    vol.Optional("id"): cv.string,
    vol.Optional("observation"): cv.string,
    vol.Optional("outcome"): vol.In(PROBE_OUTCOMES),
    vol.Optional("tags"): [cv.string],
}
_PROBE_NOTE_FIELDS = {vol.Required("notebook"): cv.string, vol.Required("text"): cv.string}
_PROBE_EXPORT_FIELDS = {vol.Required("notebook"): cv.string}
_PROBE_PROMOTE_FIELDS = {
    vol.Required("notebook"): cv.string,
    vol.Required("name"): vol.All(cv.string, vol.Match(notebook.MACRO_NAME)),
    vol.Optional("entry_ids", default=list): [cv.string],
    vol.Optional("args"): dict,
}


async def _journal(hass: HomeAssistant) -> notebook.ProbeJournal:
    journal = notebook.get_journal(hass)
    await journal.ensure_loaded()
    return journal


async def _probe_create(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return (await _journal(hass)).create(data["name"], data.get("target"), data.get("device"))


async def _probe_list(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return {"notebooks": (await _journal(hass)).list()}


async def _probe_delete(hass: HomeAssistant, data: dict[str, Any], context: Context) -> None:
    (await _journal(hass)).delete(data["notebook"])


async def _probe_fire(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return await notebook.fire(
        hass,
        data["notebook"],
        kind=data["kind"],
        entry_id=data.get("entry_id"),
        target=data.get("target"),
        stimulus=data["stimulus"],
        context=context,
    )


async def _probe_annotate(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return (await _journal(hass)).annotate(
        data["notebook"],
        data.get("id", data.get("entry_id")),  # the websocket envelope owns `id`
        data.get("observation"),
        data.get("outcome"),
        data.get("tags"),
    )


async def _probe_note(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return (await _journal(hass)).note(data["notebook"], data["text"])


async def _probe_export(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return {"markdown": (await _journal(hass)).export(data["notebook"])}


async def _probe_promote(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return await (await _journal(hass)).promote(
        data["notebook"], data["entry_ids"], data["name"], data.get("args")
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "fibbers_bridge/probe_subscribe",
        vol.Required("notebook"): cv.string,
    }
)
@websocket_api.async_response
async def _ws_probe_subscribe(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Stream one notebook's entries; replay the existing ones on subscribe."""
    name = msg["notebook"]
    try:
        entries = (await _journal(hass)).entries(name)
    except HomeAssistantError as err:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, str(err))
        return

    @callback
    def forward(entry: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg["id"], entry))

    connection.subscriptions[msg["id"]] = ensure_store(hass)["probe_subscribers"].add(name, forward)
    connection.send_result(msg["id"])
    for entry in entries:
        forward(entry)


SERVICES = (
    Service("probe_notebook_create", _probe_create, _PROBE_CREATE_FIELDS, ONLY),
    Service("probe_notebook_list", _probe_list, {}, ONLY),
    Service("probe_notebook_delete", _probe_delete, _PROBE_DELETE_FIELDS, admin=True),
    Service("probe_fire", _probe_fire, _PROBE_FIRE_FIELDS, ONLY, admin=True),
    Service("probe_annotate", _probe_annotate, _PROBE_ANNOTATE_FIELDS, ONLY),
    Service("probe_note", _probe_note, _PROBE_NOTE_FIELDS, ONLY),
    Service("probe_export", _probe_export, _PROBE_EXPORT_FIELDS, ONLY),
    Service("probe_promote", _probe_promote, _PROBE_PROMOTE_FIELDS, ONLY, admin=True),
)
WS_COMMANDS = (
    _ws_probe_subscribe,
    ws_twin("probe_fire", _PROBE_FIRE_FIELDS, _probe_fire, admin=True),
    ws_twin(
        "probe_annotate",
        {
            **{k: v for k, v in _PROBE_ANNOTATE_FIELDS.items() if k != "id"},
            vol.Optional("entry_id"): cv.string,
        },
        _probe_annotate,
        admin=True,
    ),
)
