"""Apple TV actions: touch, swipes, clicks and keys over pyatv's Companion protocol.

We reach the live pyatv object through the core `apple_tv` integration's config
entry (`entry.runtime_data.atv`). That is an internal API and may shift between
Home Assistant releases, so every access is guarded and fails with a clear error.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import voluptuous as vol

from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr

from ..actions import Service, ws_twin
from ..const import APPLE_TV_DOMAIN, ATV_ACTION_KEYS, ATV_KEYS, DOMAIN
from ..runtime import bridge_data
from . import touch
from .touch import lane_for

# Companion touch coordinates are 0–1000 on both axes (normalised, not pixels).
_COORD = vol.All(vol.Coerce(int), vol.Range(min=0, max=1000))
_DURATION = vol.All(vol.Coerce(int), vol.Range(min=1, max=10000))

SWIPE_FIELDS = {
    vol.Required("device_id"): cv.string,
    vol.Required("start_x"): _COORD,
    vol.Required("start_y"): _COORD,
    vol.Required("end_x"): _COORD,
    vol.Required("end_y"): _COORD,
    vol.Optional("duration_ms", default=500): _DURATION,
}
TOUCH_FIELDS = {
    vol.Required("device_id"): cv.string,
    vol.Required("x"): _COORD,
    vol.Required("y"): _COORD,
    vol.Required("mode"): vol.In(["press", "hold", "release"]),
}
CLICK_FIELDS = {
    vol.Required("device_id"): cv.string,
    vol.Optional("action", default="single"): vol.In(["single", "double", "hold"]),
}
KEY_FIELDS = {
    vol.Required("device_id"): cv.string,
    vol.Required("key"): vol.In(list(ATV_KEYS)),
    vol.Optional("action"): vol.In(["single", "double", "hold"]),
}


def resolve_atv(hass: HomeAssistant, device_id: str) -> Any:
    """The live pyatv object for an `apple_tv` device, or a ServiceValidationError.

    device registry -> the device's apple_tv entry -> `entry.runtime_data.atv`, an
    internal API of core's integration, so every step is guarded.
    """
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_device",
            translation_placeholders={"device_id": device_id},
        )

    if not hass.config_entries.async_entries(APPLE_TV_DOMAIN):
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="atv_not_set_up")

    # HA 2026.10 gives a device one config entry and deprecates `config_entries`.
    entry_ids = (
        (device.config_entry_id,) if hasattr(device, "config_entry_id") else device.config_entries
    )
    for entry_id in entry_ids:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != APPLE_TV_DOMAIN:
            continue
        atv = getattr(getattr(entry, "runtime_data", None), "atv", None)
        if atv is not None:
            return atv

    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="atv_not_found",
        translation_placeholders={"device_id": device_id},
    )


def _require_feature(atv: Any, feature_name: str) -> None:
    """Refuse what pyatv rules out; an Unknown state still gets a try."""
    from pyatv.const import FeatureName, FeatureState  # noqa: PLC0415

    if atv.features.in_state(
        [FeatureState.Unsupported, FeatureState.Unavailable], FeatureName[feature_name]
    ):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="atv_feature_unsupported",
            translation_placeholders={"feature": feature_name},
        )


def _input_action(data: dict[str, Any]) -> Any:
    from pyatv.const import InputAction  # noqa: PLC0415

    return InputAction[
        {"single": "SingleTap", "double": "DoubleTap", "hold": "Hold"}[data.get("action", "single")]
    ]


def _touch_sender(hass: HomeAssistant, device_id: str) -> touch.Sender:
    from pyatv.const import TouchAction  # noqa: PLC0415

    modes = {"press": TouchAction.Press, "hold": TouchAction.Hold, "release": TouchAction.Release}

    async def send(mode: str, x: int, y: int) -> None:
        # Re-resolved per phase, so a queued phase reaches a reconnected Apple TV.
        await resolve_atv(hass, device_id).touch.action(x, y, modes[mode])

    return send


async def _on_lane(
    hass: HomeAssistant,
    device_id: str,
    what: str,
    run: Callable[[touch.TouchLane], Awaitable[None]],
) -> None:
    """Run on the device's TouchLane (in order, time-boxed); pyatv errors -> HomeAssistantError."""
    try:
        await run(lane_for(bridge_data(hass).touch_lanes, device_id))
    except Exception as err:  # noqa: BLE001 - surface pyatv errors cleanly
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="atv_command_failed",
            translation_placeholders={"what": what, "error": repr(err)},
        ) from err


async def _atv_swipe(hass: HomeAssistant, data: dict[str, Any], context: Context) -> None:
    device_id = data["device_id"]
    _require_feature(resolve_atv(hass, device_id), "Action")
    send = _touch_sender(hass, device_id)
    await _on_lane(
        hass,
        device_id,
        "swipe",
        lambda lane: lane.swipe(
            send,
            data["start_x"],
            data["start_y"],
            data["end_x"],
            data["end_y"],
            data.get("duration_ms", 500),
        ),
    )


async def _atv_touch(hass: HomeAssistant, data: dict[str, Any], context: Context) -> None:
    device_id = data["device_id"]
    _require_feature(resolve_atv(hass, device_id), "Action")
    send = _touch_sender(hass, device_id)
    await _on_lane(
        hass, device_id, "touch", lambda lane: lane.touch(send, data["mode"], data["x"], data["y"])
    )


async def _atv_click(hass: HomeAssistant, data: dict[str, Any], context: Context) -> None:
    device_id = data["device_id"]
    atv = resolve_atv(hass, device_id)
    _require_feature(atv, "Click")
    action = _input_action(data)
    await _on_lane(
        hass, device_id, "click", lambda lane: lane.exclusive(lambda: atv.touch.click(action))
    )


async def _atv_key(hass: HomeAssistant, data: dict[str, Any], context: Context) -> None:
    # atv.remote_control prefers MRP (the "now playing" app); Companion HID hits
    # the foreground app.
    from pyatv.const import Protocol  # noqa: PLC0415

    key = data["key"]
    if "action" in data and key not in ATV_ACTION_KEYS:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="atv_key_no_action",
            translation_placeholders={"key": key, "keys": ", ".join(ATV_ACTION_KEYS)},
        )
    device_id = data["device_id"]
    atv = resolve_atv(hass, device_id)
    remote_control = atv.remote_control.get(Protocol.Companion)
    if remote_control is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="atv_no_companion",
            translation_placeholders={"device_id": device_id},
        )
    _require_feature(atv, ATV_KEYS[key])
    args = (_input_action(data),) if key in ATV_ACTION_KEYS else ()
    await _on_lane(
        hass,
        device_id,
        "key",
        lambda lane: lane.exclusive(lambda: getattr(remote_control, key)(*args)),
    )


SERVICES = (
    Service("atv_swipe", _atv_swipe, SWIPE_FIELDS),
    Service("atv_touch", _atv_touch, TOUCH_FIELDS),
    Service("atv_click", _atv_click, CLICK_FIELDS),
    Service("atv_key", _atv_key, KEY_FIELDS),
)
WS_COMMANDS = (
    ws_twin("atv_swipe", SWIPE_FIELDS, _atv_swipe),
    ws_twin("atv_touch", TOUCH_FIELDS, _atv_touch),
    ws_twin("atv_key", KEY_FIELDS, _atv_key),
)
