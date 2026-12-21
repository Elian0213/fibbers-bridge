"""Fibbers Bridge — a generic backend for Home Assistant cards.

The bridge exposes low-level device capabilities that Home Assistant doesn't
surface natively, as reusable **services** (for automations and card
`tap_action: call-service`) and low-latency **websocket commands** (for custom
cards). Any dashboard — Fibbers or third-party — can call them; the contract is
documented in docs/API.md and kept additive so it stays stable.

First capability: **Apple TV native touch** over pyatv's Companion protocol
(`atv.touch.swipe/action/click`). This reproduces the physical Siri Remote's
touch surface — e.g. a continuous timeline scrub in apps like Netflix that report
no position to Home Assistant, which `media_player.media_seek` therefore cannot do.

We reach the live pyatv object through the core `apple_tv` integration's config
entry (`entry.runtime_data.atv`). That is an internal API and may shift
between Home Assistant releases, so every access is guarded and fails with a
clear error instead of raising.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date, timedelta
import logging
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_HOST, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import (
    Context,
    Event,
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import (
    ConfigEntryError,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .philips.ambilight import (
    AmbilightSource,
    ensure_store,
    get_source,
    list_sources,
    snapshot,
    start_sync,
    stop_all_syncs,
    stop_sync,
)
from .bank.logic import query
from .bank.logic import classify
from .philips import macros
from .probe import notebook
from .philips import remote
from .appletv import touch
from .philips import tvsettings
from .bank.logic import transactions as txview
from .appletv.touch import lane_for
from .philips.tvprobe import probe_capabilities
from .const import (
    AMBILIGHT_MODES,
    APPLE_TV_DOMAIN,
    ATV_ACTION_KEYS,
    ATV_KEYS,
    BANK_HISTORY_DAYS,
    BANK_MAX_PERIODS,
    CONF_KIND,
    KIND_BANK,
    DEFAULT_KEY_DELAY_MS,
    DEFAULT_MODE,
    DEFAULT_RATE_HZ,
    DOMAIN,
    MAX_RATE_HZ,
    MAX_SWEEP_NODES,
    MAX_WAIT_MS,
    MIN_RATE_HZ,
    OPT_RULES,
    OPT_SAVINGS_ACCOUNT,
    PROBE_OUTCOMES,
    REMOVED_OPTIONS,
    RENAMED_OPTIONS,
)

_PLATFORMS = ["sensor"]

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

# --- key sequences + macros ---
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

# --- probe journal ---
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

# --- Enable Banking ---
_BANK_REFRESH_FIELDS = {vol.Optional("entry_id"): cv.string}
_BANK_TRANSACTIONS_FIELDS = {
    vol.Optional("entry_id"): cv.string,
    vol.Optional("start_date"): cv.date,
    vol.Optional("end_date"): cv.date,
    vol.Optional("account"): cv.string,
    vol.Optional("limit"): vol.All(vol.Coerce(int), vol.Range(min=1, max=2000)),
}
_STRINGS = vol.All(cv.ensure_list, [cv.string])
_BANK_RANGE = vol.Any(
    {
        vol.Required("period"): vol.All(
            vol.Coerce(int), vol.Range(min=1 - BANK_MAX_PERIODS, max=0)
        )
    },
    {vol.Required("days"): vol.All(vol.Coerce(int), vol.Range(min=1, max=BANK_HISTORY_DAYS))},
    {vol.Required("months"): vol.All(vol.Coerce(int), vol.Range(min=1, max=BANK_MAX_PERIODS))},
    {vol.Required("start"): cv.date, vol.Optional("end"): cv.date},
)
_BANK_QUERY_FIELDS = {
    vol.Optional("entry_id"): cv.string,
    vol.Optional("range"): _BANK_RANGE,
    vol.Optional("kinds"): vol.All(cv.ensure_list, [vol.In(query.KINDS)]),
    vol.Optional("categories"): _STRINGS,
    vol.Optional("exclude_categories"): _STRINGS,
    vol.Optional("accounts"): _STRINGS,
    vol.Optional("search"): cv.string,
    vol.Optional("group_by", default=list): vol.All(
        cv.ensure_list,
        [vol.In(query.DIMENSIONS)],
        vol.Length(max=query.MAX_GROUP_BY),
        vol.Unique(),
    ),
    vol.Optional("order", default="total"): vol.In(query.ORDERS),
    vol.Optional("limit"): vol.All(vol.Coerce(int), vol.Range(min=1, max=1000)),
}
_MONEY = vol.All(vol.Coerce(float), vol.Range(min=0, max=100_000_000))
_BANK_BUDGET_FIELDS = {
    vol.Optional("entry_id"): cv.string,  # accepted; the budget is the household's
    vol.Optional("goal_amount"): _MONEY,
    vol.Optional("goal_date"): cv.date,
    vol.Optional("per_day"): vol.All(cv.ensure_list, [_MONEY], vol.Length(max=10)),
}
_BANK_PERIODS_FIELDS = {
    vol.Optional("entry_id"): cv.string,
    vol.Optional("count", default=6): vol.All(
        vol.Coerce(int), vol.Range(min=1, max=BANK_MAX_PERIODS)
    ),
}
_BANK_ACCOUNTS_FIELDS = {vol.Optional("entry_id"): cv.string}
_BANK_DAY_BUDGET_FIELDS = {vol.Optional("date"): cv.date}
DAY_BUDGET_AHEAD_DAYS = 62
_BANK_SAVINGS_FIELDS = {
    vol.Optional("months", default=12): vol.All(vol.Coerce(int), vol.Range(min=1, max=BANK_MAX_PERIODS)),
}
_BANK_SET_SAVINGS_FIELDS = {
    vol.Optional("entry_id"): cv.string,
    vol.Required("account"): cv.string,
}
_BANK_ADD_RULE_FIELDS = {
    vol.Optional("entry_id"): cv.string,
    vol.Required("category"): cv.string,
    vol.Required("keyword"): cv.string,
}

_LOGGER = logging.getLogger(__name__)

# Companion touch coordinates are 0–1000 on both axes (normalised, not pixels).
_COORD = vol.All(vol.Coerce(int), vol.Range(min=0, max=1000))
_DURATION = vol.All(vol.Coerce(int), vol.Range(min=1, max=10000))

_SWIPE_FIELDS = {
    vol.Required("device_id"): cv.string,
    vol.Required("start_x"): _COORD,
    vol.Required("start_y"): _COORD,
    vol.Required("end_x"): _COORD,
    vol.Required("end_y"): _COORD,
    vol.Optional("duration_ms", default=500): _DURATION,
}
_TOUCH_FIELDS = {
    vol.Required("device_id"): cv.string,
    vol.Required("x"): _COORD,
    vol.Required("y"): _COORD,
    vol.Required("mode"): vol.In(["press", "hold", "release"]),
}
_CLICK_FIELDS = {
    vol.Required("device_id"): cv.string,
    vol.Optional("action", default="single"): vol.In(["single", "double", "hold"]),
}
_KEY_FIELDS = {
    vol.Required("device_id"): cv.string,
    vol.Required("key"): vol.In(list(ATV_KEYS)),
    vol.Optional("action"): vol.In(["single", "double", "hold"]),
}


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the services and websocket commands, independent of any entry."""
    store = ensure_store(hass)
    _register_global(hass)

    @callback
    def _cancel_lanes(_: Event) -> None:
        for lane in store.get("touch_lanes", {}).values():
            lane.cancel()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _cancel_lanes)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """A bank entry syncs its accounts; a Philips entry (one with a host) becomes a colour source."""
    if entry.data.get(CONF_KIND) == KIND_BANK:
        return await _async_setup_bank(hass, entry)

    if entry.data.get(CONF_HOST):
        store = hass.data[DOMAIN]
        store["sources"][entry.entry_id] = AmbilightSource(
            hass, entry.entry_id, entry.data
        )
        await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)
        _LOGGER.debug("Fibbers Bridge: Ambilight source %s ready", entry.data[CONF_HOST])

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Tear down a Philips source or bank; keep the global services across reloads."""
    if entry.data.get(CONF_KIND) == KIND_BANK:
        return await hass.config_entries.async_unload_platforms(entry, _PLATFORMS)
    if entry.data.get(CONF_HOST):
        await stop_all_syncs(hass, entry.entry_id)
        unloaded = await hass.config_entries.async_unload_platforms(entry, _PLATFORMS)
        if unloaded and (source := hass.data[DOMAIN]["sources"].pop(entry.entry_id, None)):
            await source.async_close()
        return unloaded
    return True


async def _async_setup_bank(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Start syncing one bank (see bank.py) and add its finance sensors."""
    from .bank.coordinator import BankCoordinator  # noqa: PLC0415
    from .bank.household_coordinator import (  # noqa: PLC0415
        HouseholdCoordinator,
        async_banks,
        async_household_changed,
        async_rebuild_household,
        async_release,
        host_entry_id,
    )
    from .bank.api import InvalidPrivateKey  # noqa: PLC0415

    banks = await async_banks(hass)
    coordinator = banks.coordinators[entry.entry_id] = BankCoordinator(hass, entry, banks.db)
    entry.async_on_unload(lambda: async_release(hass, entry.entry_id))
    async_rebuild_household(hass)
    try:
        await coordinator.async_setup()
    except InvalidPrivateKey as err:
        # Not a re-auth case: a new consent can't fix a broken key.
        raise ConfigEntryError(
            f"The stored Enable Banking key is unusable ({err}); remove the bank and add it again"
        ) from err
    entry.async_on_unload(coordinator.async_shutdown_listeners)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    entry.async_on_unload(coordinator.async_add_listener(lambda: async_household_changed(hass)))
    if host_entry_id(hass) == entry.entry_id:
        if (previous := banks.host) is not None:
            # An older entry came back: the one that stood in drops the household.
            hass.config_entries.async_schedule_reload(previous.config_entry.entry_id)
        banks.host = HouseholdCoordinator(hass, entry, banks)
        await banks.host.async_config_entry_first_refresh()
    else:
        async_household_changed(hass)
    entry.async_on_unload(entry.add_update_listener(_async_reload_on_options))
    await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)
    return True


async def _async_reload_on_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload when the options change (a re-auth reloads by itself)."""
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None or dict(entry.options) != coordinator.options_snapshot:
        await hass.config_entries.async_reload(entry.entry_id)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """1.2: the bank options 0.11 renamed take their new names, and the ones the
    wallets and plans used go."""
    if entry.version > 1:
        return False  # a newer version's entry
    if entry.minor_version < 2:
        options = dict(entry.options)
        if entry.data.get(CONF_KIND) == KIND_BANK:
            for old, new in RENAMED_OPTIONS.items():
                if old in options:
                    options.setdefault(new, options.pop(old))
            for gone in REMOVED_OPTIONS:
                options.pop(gone, None)
        hass.config_entries.async_update_entry(entry, options=options, minor_version=2)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """A bank entry was deleted: drop its stored transactions and close the
    Enable Banking session, which revokes the bank consent where the bank allows."""
    if entry.data.get(CONF_KIND) != KIND_BANK:
        return
    from .bank.coordinator import async_remove_bank  # noqa: PLC0415
    from .bank.household_coordinator import async_forget_entry  # noqa: PLC0415

    await async_remove_bank(hass, entry)
    await async_forget_entry(hass, entry)


def _bank_coordinators(hass: HomeAssistant, entry_id: str | None) -> list[Any]:
    """Loaded bank coordinators, or the one for `entry_id`; raise if none."""
    found = [
        entry.runtime_data
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state is ConfigEntryState.LOADED
        and entry.data.get(CONF_KIND) == KIND_BANK
        and (entry_id is None or entry.entry_id == entry_id)
    ]
    if not found:
        raise ServiceValidationError(
            f"No loaded bank entry {entry_id}" if entry_id else "No bank is set up in Fibbers Bridge."
        )
    return found


# --- Apple TV ------------------------------------------------------------------


def _resolve_atv(hass: HomeAssistant, device_id: str) -> Any:
    """The live pyatv object for an `apple_tv` device, or a ServiceValidationError.

    device registry -> the device's apple_tv entry -> `entry.runtime_data.atv`, an
    internal API of core's integration, so every step is guarded.
    """
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        raise ServiceValidationError(f"Unknown device_id: {device_id}")

    if not hass.config_entries.async_entries(APPLE_TV_DOMAIN):
        raise ServiceValidationError(
            "The Apple TV integration is not set up in Home Assistant."
        )

    # HA 2026.10 gives a device one config entry and deprecates `config_entries`.
    entry_ids = (
        (device.config_entry_id,)
        if hasattr(device, "config_entry_id")
        else device.config_entries
    )
    for entry_id in entry_ids:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != APPLE_TV_DOMAIN:
            continue
        atv = getattr(getattr(entry, "runtime_data", None), "atv", None)
        if atv is not None:
            return atv

    raise ServiceValidationError(
        f"No connected Apple TV for device {device_id} — is it powered on and "
        "paired via the Companion protocol (tvOS 15+)?"
    )


def _require_feature(atv: Any, feature_name: str) -> None:
    """Refuse what pyatv rules out; an Unknown state still gets a try."""
    from pyatv.const import FeatureName, FeatureState  # noqa: PLC0415

    if atv.features.in_state(
        [FeatureState.Unsupported, FeatureState.Unavailable], FeatureName[feature_name]
    ):
        raise ServiceValidationError(
            f"This Apple TV does not support {feature_name} "
            "(needs the Companion protocol / tvOS 15+)."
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
        await _resolve_atv(hass, device_id).touch.action(x, y, modes[mode])

    return send


async def _on_lane(
    hass: HomeAssistant,
    device_id: str,
    what: str,
    run: Callable[[touch.TouchLane], Awaitable[None]],
) -> None:
    """Run on the device's TouchLane (in order, time-boxed); pyatv errors -> HomeAssistantError."""
    try:
        await run(lane_for(hass.data[DOMAIN], device_id))
    except Exception as err:  # noqa: BLE001 - surface pyatv errors cleanly
        raise HomeAssistantError(f"Apple TV {what} failed: {err!r}") from err


async def _atv_swipe(hass: HomeAssistant, data: dict[str, Any], context: Context) -> None:
    device_id = data["device_id"]
    _require_feature(_resolve_atv(hass, device_id), "Action")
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
    _require_feature(_resolve_atv(hass, device_id), "Action")
    send = _touch_sender(hass, device_id)
    await _on_lane(
        hass, device_id, "touch", lambda lane: lane.touch(send, data["mode"], data["x"], data["y"])
    )


async def _atv_click(hass: HomeAssistant, data: dict[str, Any], context: Context) -> None:
    device_id = data["device_id"]
    atv = _resolve_atv(hass, device_id)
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
            f"{key} takes no action; only {', '.join(ATV_ACTION_KEYS)} do"
        )
    device_id = data["device_id"]
    atv = _resolve_atv(hass, device_id)
    remote_control = atv.remote_control.get(Protocol.Companion)
    if remote_control is None:
        raise ServiceValidationError(
            f"No Companion connection to Apple TV {device_id} — is it paired via the "
            "Companion protocol (tvOS 15+)?"
        )
    _require_feature(atv, ATV_KEYS[key])
    args = (_input_action(data),) if key in ATV_ACTION_KEYS else ()
    await _on_lane(
        hass,
        device_id,
        "key",
        lambda lane: lane.exclusive(lambda: getattr(remote_control, key)(*args)),
    )


# --- handlers ------------------------------------------------------------------
#
# One shape for every service and websocket command: (hass, data, context) ->
# response or None. Errors are HomeAssistantError (JointSpaceError is one).

Handler = Callable[[HomeAssistant, dict[str, Any], Context], Awaitable[Any]]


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
    return await tvsettings.list_settings(get_source(hass, data["entry_id"]), refresh=data["refresh"])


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


# --- bank ----------------------------------------------------------------------


async def _bank_refresh(hass: HomeAssistant, data: dict[str, Any], context: Context) -> None:
    coordinators = _bank_coordinators(hass, data.get("entry_id"))
    refused: list[ServiceValidationError] = []
    for coordinator in coordinators:
        try:
            await coordinator.async_force_refresh()
        except ServiceValidationError as err:  # read too recently; the others still go
            refused.append(err)
    if len(refused) == len(coordinators):
        raise refused[0]


async def _bank_transactions(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """From start_date (default: the pay period's start, or all history with a
    limit) to end_date (default today), newest first."""
    out: list[dict[str, Any]] = []
    limit = data.get("limit")
    for coordinator in _bank_coordinators(hass, data.get("entry_id")):
        start = data.get("start_date")
        if start is None and not limit:
            start = coordinator.data.period_start
        end = data.get("end_date") or dt_util.now().date()
        if start is not None and end < start:
            raise ServiceValidationError("end_date is before start_date")
        out.extend(coordinator.transactions(start, end, account=data.get("account"), limit=limit))
    out.sort(key=lambda t: (t["date"], t["time"] or ""), reverse=True)
    return {"transactions": out[:limit] if limit else out}


def _household_data(hass: HomeAssistant) -> Any:
    """What the household coordinator last worked out; raise before it has."""
    from .bank.household_coordinator import BANKS  # noqa: PLC0415

    banks = hass.data.get(DOMAIN, {}).get(BANKS)
    if banks is None or banks.host is None or banks.host.data is None:
        raise ServiceValidationError("No bank is set up in Fibbers Bridge.")
    return banks.host.data


async def _bank_query(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """Sum transactions by up to two dimensions (query.py) over the household's
    periods; with entry_id only that bank's accounts."""
    coordinators = _bank_coordinators(hass, data.get("entry_id"))
    home = _household_data(hass)
    accounts = {k: a for c in coordinators for k, a in c.query_accounts.items()}
    pairs = [(account, item) for account, item in home.pairs if account in accounts]
    rules = query.QueryRules(home.today, coordinators[0].brands, accounts)
    try:
        return query.run(pairs, data, home.bounds, rules)
    except query.QueryError as err:
        raise ServiceValidationError(str(err)) from err


async def _bank_budget(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """The household's period and savings goal, for another goal too, with what-ifs."""
    from .bank.household_coordinator import BANKS  # noqa: PLC0415

    home = _household_data(hass)
    if (goal_date := data.get("goal_date")) is not None and goal_date <= home.today:
        raise ServiceValidationError("goal_date must be after today")
    host = hass.data[DOMAIN][BANKS].host
    return host.budget(data.get("goal_amount"), goal_date, data.get("per_day") or [])


async def _bank_periods(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """Per household period: income, fixed costs, variable spending and savings;
    with entry_id only that bank's accounts."""
    from .bank.logic.periods import periods_table  # noqa: PLC0415

    accounts = {k for c in _bank_coordinators(hass, data.get("entry_id")) for k in c.query_accounts}
    home = _household_data(hass)
    fixed = {key for cost in home.fixed_costs for key in cost.keys}
    rows = periods_table(
        (item for account, item in home.pairs if account in accounts),
        home.bounds[-data["count"] :],
        lambda item: item.key in fixed,
        home.flows,
    )
    return {"periods": rows}


async def _bank_day_budget(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """The day budget's attributes as that date sees them (default today)."""
    home = _household_data(hass)
    day = data.get("date") or home.today
    back, ahead = timedelta(days=BANK_HISTORY_DAYS), timedelta(days=DAY_BUDGET_AHEAD_DAYS)
    if not home.today - back <= day <= home.today + ahead:
        raise ServiceValidationError(
            f"date must be at most {BANK_HISTORY_DAYS} days back and {DAY_BUDGET_AHEAD_DAYS} ahead"
        )
    return home.day_budget_on(day)


async def _bank_savings(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    """The household's savings per month, and its withdrawals with what each was
    probably for."""
    from .bank.logic import savings  # noqa: PLC0415
    from .bank.household_coordinator import BANKS  # noqa: PLC0415

    home = _household_data(hass)
    months = savings.months(home.flows, home.savings["balance"] or 0.0, home.today, data["months"])
    since = date.fromisoformat(f"{months[0]['month']}-01")
    host = hass.data[DOMAIN][BANKS].host
    return {
        "balance": home.savings["balance"],
        "months": months,
        "withdrawals": savings.withdrawals(home.flows, host.spending(), since),
    }


async def _bank_accounts(hass: HomeAssistant, data: dict[str, Any], context: Context) -> Any:
    return {
        "banks": [c.accounts_view() for c in _bank_coordinators(hass, data.get("entry_id"))]
    }


async def _bank_set_savings_account(
    hass: HomeAssistant, data: dict[str, Any], context: Context
) -> None:
    """Pick the savings account of the goal; the entry reloads with it."""
    chosen = [
        c
        for c in _bank_coordinators(hass, data.get("entry_id"))
        if data["account"] in c.savings_choices()
    ]
    if not chosen:
        raise ServiceValidationError(f"No bank has an account {data['account']!r}")
    for coordinator in chosen:
        entry = coordinator.config_entry
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, OPT_SAVINGS_ACCOUNT: data["account"]}
        )


async def _bank_add_rule(hass: HomeAssistant, data: dict[str, Any], context: Context) -> None:
    """Add a keyword to a category's rule line; the entry reloads with it."""
    for coordinator in _bank_coordinators(hass, data.get("entry_id")):
        entry = coordinator.config_entry
        try:
            rules = classify.add_keyword(
                entry.options.get(OPT_RULES, classify.DEFAULT_RULES),
                data["category"],
                data["keyword"],
            )
        except classify.RulesError as err:
            raise ServiceValidationError(str(err)) from err
        hass.config_entries.async_update_entry(entry, options={**entry.options, OPT_RULES: rules})


# --- registration --------------------------------------------------------------

_NONE, _ONLY, _OPTIONAL = SupportsResponse.NONE, SupportsResponse.ONLY, SupportsResponse.OPTIONAL

# name, handler, schema, response, admin
_SERVICES: tuple[tuple[str, Handler, Any, SupportsResponse, bool], ...] = (
    ("atv_swipe", _atv_swipe, _SWIPE_FIELDS, _NONE, False),
    ("atv_touch", _atv_touch, _TOUCH_FIELDS, _NONE, False),
    ("atv_click", _atv_click, _CLICK_FIELDS, _NONE, False),
    ("atv_key", _atv_key, _KEY_FIELDS, _NONE, False),
    ("ambilight_start", _ambilight_start, _AMBILIGHT_START_FIELDS, _NONE, False),
    ("ambilight_stop", _ambilight_stop, _AMBILIGHT_STOP_FIELDS, _NONE, False),
    ("ambilight_probe", _ambilight_probe, _AMBILIGHT_PROBE_FIELDS, _ONLY, False),
    ("tv_probe_settings", _tv_probe_settings, _TV_PROBE_FIELDS, _ONLY, False),
    ("tv_settings_list", _tv_settings_list, _TV_SETTINGS_LIST_FIELDS, _ONLY, False),
    ("tv_settings_get", _tv_settings_get, _TV_SETTINGS_GET_FIELDS, _ONLY, False),
    ("tv_settings_set", _tv_settings_set, _TV_SETTINGS_SET_FIELDS, _ONLY, False),
    ("tv_settings_sweep", _tv_settings_sweep, SWEEP_SCHEMA, _ONLY, True),
    ("tv_send_keys", _tv_send_keys, _TV_SEND_KEYS_FIELDS, _OPTIONAL, False),
    ("tv_macro", _tv_macro, _TV_MACRO_FIELDS, _OPTIONAL, False),
    ("tv_macro_list", _tv_macro_list, _TV_MACRO_LIST_FIELDS, _ONLY, False),
    ("probe_notebook_create", _probe_create, _PROBE_CREATE_FIELDS, _ONLY, False),
    ("probe_notebook_list", _probe_list, {}, _ONLY, False),
    ("probe_notebook_delete", _probe_delete, _PROBE_DELETE_FIELDS, _NONE, True),
    ("probe_fire", _probe_fire, _PROBE_FIRE_FIELDS, _ONLY, True),
    ("probe_annotate", _probe_annotate, _PROBE_ANNOTATE_FIELDS, _ONLY, False),
    ("probe_note", _probe_note, _PROBE_NOTE_FIELDS, _ONLY, False),
    ("probe_export", _probe_export, _PROBE_EXPORT_FIELDS, _ONLY, False),
    ("probe_promote", _probe_promote, _PROBE_PROMOTE_FIELDS, _ONLY, True),
    ("bank_refresh", _bank_refresh, _BANK_REFRESH_FIELDS, _NONE, True),
    ("bank_transactions", _bank_transactions, _BANK_TRANSACTIONS_FIELDS, _ONLY, True),
    ("bank_query", _bank_query, _BANK_QUERY_FIELDS, _ONLY, True),
    ("bank_budget", _bank_budget, _BANK_BUDGET_FIELDS, _ONLY, True),
    ("bank_periods", _bank_periods, _BANK_PERIODS_FIELDS, _ONLY, True),
    ("bank_accounts", _bank_accounts, _BANK_ACCOUNTS_FIELDS, _ONLY, True),
    ("bank_day_budget", _bank_day_budget, _BANK_DAY_BUDGET_FIELDS, _ONLY, True),
    ("bank_savings", _bank_savings, _BANK_SAVINGS_FIELDS, _ONLY, True),
    ("bank_set_savings_account", _bank_set_savings_account, _BANK_SET_SAVINGS_FIELDS, _NONE, True),
    ("bank_add_rule", _bank_add_rule, _BANK_ADD_RULE_FIELDS, _NONE, True),
)


def _register_global(hass: HomeAssistant) -> None:
    """Register every service and websocket command."""
    for name, handler, fields, response, admin in _SERVICES:

        async def service(call: ServiceCall, handler: Handler = handler) -> ServiceResponse:
            return await handler(hass, dict(call.data), call.context)

        schema = fields if isinstance(fields, vol.Schema) else vol.Schema(fields)
        if admin:
            async_register_admin_service(
                hass, DOMAIN, name, service, schema=schema, supports_response=response
            )
        else:
            hass.services.async_register(
                DOMAIN, name, service, schema=schema, supports_response=response
            )

    for command in _WS_COMMANDS:
        websocket_api.async_register_command(hass, command)


def _ws(name: str, fields: dict[Any, Any], handler: Handler, *, admin: bool = False):
    """A websocket twin of a service: same handler, result or fibbers_bridge_error."""

    async def command(
        hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
    ) -> None:
        data = {k: v for k, v in msg.items() if k not in ("id", "type")}
        try:
            result = await handler(hass, data, connection.context(msg))
        except HomeAssistantError as err:
            connection.send_error(msg["id"], "fibbers_bridge_error", str(err))
            return
        connection.send_result(msg["id"], {"ok": True} if result is None else result)

    command = websocket_api.async_response(command)
    if admin:
        command = websocket_api.require_admin(command)
    return websocket_api.websocket_command(
        {vol.Required("type"): f"{DOMAIN}/{name}", **fields}
    )(command)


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

    connection.subscriptions[msg["id"]] = ensure_store(hass)["subscribers"].add(target, forward)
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
    notebook = msg["notebook"]
    try:
        entries = (await _journal(hass)).entries(notebook)
    except HomeAssistantError as err:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, str(err))
        return

    @callback
    def forward(entry: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg["id"], entry))

    connection.subscriptions[msg["id"]] = ensure_store(hass)["probe_subscribers"].add(
        notebook, forward
    )
    connection.send_result(msg["id"])
    for entry in entries:
        forward(entry)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/transactions",
        vol.Required("entity_id"): cv.entity_id,
        vol.Optional("limit", default=50): vol.All(vol.Coerce(int), vol.Range(min=1, max=500)),
        vol.Optional("before"): cv.string,
        vol.Optional("kind"): vol.In(tuple(sorted(set(txview.KINDS.values())))),
    }
)
@callback
def _ws_transactions(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """One balance sensor's transactions, newest first, a page at a time."""
    entity = er.async_get(hass).async_get(msg["entity_id"])
    entry = hass.config_entries.async_get_entry(entity.config_entry_id or "") if entity else None
    prefix = f"{entry.entry_id}_balance_" if entry else ""
    if (
        entity is None
        or entry is None
        or entity.platform != DOMAIN
        or entry.state is not ConfigEntryState.LOADED
        or entry.data.get(CONF_KIND) != KIND_BANK
        or not entity.unique_id.startswith(prefix)
    ):
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, f"{msg['entity_id']} isn't a bank balance")
        return
    try:
        rows = entry.runtime_data.account_transactions(entity.unique_id[len(prefix) :])
        found, more = txview.page(rows, msg["limit"], msg.get("before"), msg.get("kind"))
    except ServiceValidationError as err:
        connection.send_error(msg["id"], "fibbers_bridge_error", str(err))
        return
    except KeyError:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, f"No transaction {msg['before']}")
        return
    connection.send_result(msg["id"], {"transactions": found, "has_more": more})


_WS_COMMANDS = (
    _ws("atv_swipe", _SWIPE_FIELDS, _atv_swipe),
    _ws("atv_touch", _TOUCH_FIELDS, _atv_touch),
    _ws("atv_key", _KEY_FIELDS, _atv_key),
    _ws_ambilight_subscribe,
    _ws_ambilight_sources,
    _ws("tv_settings_list", _TV_SETTINGS_LIST_FIELDS, _tv_settings_list),
    _ws("tv_settings_get", _TV_SETTINGS_GET_FIELDS, _tv_settings_get),
    _ws("tv_settings_set", _TV_SETTINGS_SET_FIELDS, _tv_settings_set),
    _ws_probe_subscribe,
    _ws("probe_fire", _PROBE_FIRE_FIELDS, _probe_fire, admin=True),
    _ws(
        "probe_annotate",
        {
            **{k: v for k, v in _PROBE_ANNOTATE_FIELDS.items() if k != "id"},
            vol.Optional("entry_id"): cv.string,
        },
        _probe_annotate,
        admin=True,
    ),
    _ws("bank_transactions", _BANK_TRANSACTIONS_FIELDS, _bank_transactions, admin=True),
    _ws("bank_query", _BANK_QUERY_FIELDS, _bank_query, admin=True),
    _ws("bank_budget", _BANK_BUDGET_FIELDS, _bank_budget, admin=True),
    _ws("bank_periods", _BANK_PERIODS_FIELDS, _bank_periods, admin=True),
    _ws("bank_accounts", _BANK_ACCOUNTS_FIELDS, _bank_accounts, admin=True),
    _ws("bank_day_budget", _BANK_DAY_BUDGET_FIELDS, _bank_day_budget, admin=True),
    _ws("bank_savings", _BANK_SAVINGS_FIELDS, _bank_savings, admin=True),
    _ws_transactions,
)
