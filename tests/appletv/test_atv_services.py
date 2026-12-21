"""Apple TV services end to end against a fake pyatv object: atv_key, atv_swipe."""

from __future__ import annotations

import asyncio
from typing import Any

from pyatv.const import InputAction, Protocol, TouchAction
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
import voluptuous as vol

from custom_components.fibbers_bridge.appletv import touch
from custom_components.fibbers_bridge.const import APPLE_TV_DOMAIN, DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr


class _Recorder:
    def __init__(self, log: list[tuple[str, Any]], *, stall: bool = False) -> None:
        self._log = log
        self._stall = stall

    def __getattr__(self, name: str):
        async def call(*args: Any) -> None:
            self._log.append((name, args))
            if self._stall:
                await asyncio.Event().wait()

        return call


class _Facade(_Recorder):
    def __init__(self, log, companion) -> None:
        super().__init__(log)
        self._companion = companion

    def get(self, protocol: Protocol):
        return self._companion if protocol == Protocol.Companion else None


class _Touch:
    def __init__(self, log: list[tuple[str, Any]]) -> None:
        self._log = log

    async def action(self, x: int, y: int, mode: TouchAction) -> None:
        self._log.append(("action", (x, y, mode)))

    async def swipe(self, *args: Any) -> None:
        self._log.append(("pyatv_swipe", args))


class _Features:
    def in_state(self, states, *features) -> bool:
        return False


class _Atv:
    def __init__(self, *, companion: bool = True, stall: bool = False) -> None:
        self.facade_log: list[tuple[str, Any]] = []
        self.companion_log: list[tuple[str, Any]] = []
        self.touch_log: list[tuple[str, Any]] = []
        companion_rc = _Recorder(self.companion_log, stall=stall) if companion else None
        self.remote_control = _Facade(self.facade_log, companion_rc)
        self.touch = _Touch(self.touch_log)
        self.features = _Features()


class _Manager:
    def __init__(self, atv: _Atv) -> None:
        self.atv = atv


async def _setup(hass: HomeAssistant, atv: _Atv) -> str:
    bridge = MockConfigEntry(domain=DOMAIN, data={})
    bridge.add_to_hass(hass)
    assert await hass.config_entries.async_setup(bridge.entry_id)
    apple = MockConfigEntry(domain=APPLE_TV_DOMAIN)
    apple.add_to_hass(hass)
    apple.runtime_data = _Manager(atv)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=apple.entry_id, identifiers={(APPLE_TV_DOMAIN, "atv")}
    )
    return device.id


async def _key(hass: HomeAssistant, device_id: str, **data: Any) -> None:
    await hass.services.async_call(
        DOMAIN, "atv_key", {"device_id": device_id, **data}, blocking=True
    )


async def test_play_pause_goes_to_companion_not_the_facade(hass: HomeAssistant) -> None:
    atv = _Atv()
    device_id = await _setup(hass, atv)
    await _key(hass, device_id, key="play_pause")
    assert atv.companion_log == [("play_pause", ())]
    assert atv.facade_log == []


async def test_navigation_key_takes_an_action(hass: HomeAssistant) -> None:
    atv = _Atv()
    device_id = await _setup(hass, atv)
    await _key(hass, device_id, key="up", action="double")
    await _key(hass, device_id, key="select")
    assert atv.companion_log == [
        ("up", (InputAction.DoubleTap,)),
        ("select", (InputAction.SingleTap,)),
    ]


async def test_action_on_a_plain_key_is_rejected(hass: HomeAssistant) -> None:
    atv = _Atv()
    device_id = await _setup(hass, atv)
    with pytest.raises(ServiceValidationError) as exc:
        await _key(hass, device_id, key="volume_up", action="hold")
    assert exc.value.translation_key == "atv_key_no_action"
    assert atv.companion_log == []


async def test_unknown_key_is_rejected_by_the_schema(hass: HomeAssistant) -> None:
    device_id = await _setup(hass, _Atv())
    with pytest.raises(vol.Invalid):
        await _key(hass, device_id, key="power")


async def test_no_companion_connection(hass: HomeAssistant) -> None:
    device_id = await _setup(hass, _Atv(companion=False))
    with pytest.raises(ServiceValidationError) as exc:
        await _key(hass, device_id, key="play_pause")
    assert exc.value.translation_key == "atv_no_companion"


async def test_stalled_key_times_out(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(touch, "CALL_TIMEOUT_S", 0.01)
    device_id = await _setup(hass, _Atv(stall=True))
    with pytest.raises(HomeAssistantError) as exc:
        await _key(hass, device_id, key="menu")
    assert exc.value.translation_key == "atv_command_failed"


async def test_atv_key_websocket(hass: HomeAssistant, hass_ws_client) -> None:
    atv = _Atv()
    device_id = await _setup(hass, atv)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "fibbers_bridge/atv_key", "device_id": device_id, "key": "home"}
    )
    msg = await client.receive_json()
    assert msg["success"], msg
    assert msg["result"] == {"ok": True}
    assert atv.companion_log == [("home", (InputAction.SingleTap,))]


async def test_swipe_service_streams_touch_actions(hass: HomeAssistant) -> None:
    atv = _Atv()
    device_id = await _setup(hass, atv)
    await hass.services.async_call(
        DOMAIN,
        "atv_swipe",
        {
            "device_id": device_id,
            "start_x": 100,
            "start_y": 500,
            "end_x": 900,
            "end_y": 500,
            "duration_ms": 120,
        },
        blocking=True,
    )
    assert not any(name == "pyatv_swipe" for name, _ in atv.touch_log)
    phases = [args for _, args in atv.touch_log]
    assert phases[0] == (100, 500, TouchAction.Press)
    assert phases[-1] == (900, 500, TouchAction.Release)
    assert all(m == TouchAction.Hold and 100 <= x <= 900 for x, _, m in phases[1:-1])
