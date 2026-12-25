"""Bad input to the key, macro and probe paths is a validation error, not a traceback."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.fibbers_bridge.philips import remote
from custom_components.fibbers_bridge.philips.macros import _validate_args
from custom_components.fibbers_bridge.probe import notebook
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError


@pytest.mark.parametrize(
    "steps",
    [
        [{"select": {"direction": "up"}}],
        [{"select": {"direction": "sideways", "index": 0, "length": 3}}],
        [{"select": {"direction": "up", "index": "x", "length": 3}}],
        [{"key": "CursorUp", "repeat": "lots"}],
        [42],
    ],
)
async def test_bad_key_steps(hass: HomeAssistant, steps) -> None:
    source = SimpleNamespace(host="192.0.2.1", name="tv")
    with pytest.raises(ServiceValidationError):
        await remote.send_keys(hass, source, steps)


def test_macro_int_arg_not_a_number() -> None:
    with pytest.raises(ServiceValidationError) as exc:
        _validate_args({"index": {"type": "int", "min": 0, "max": 5}}, {"index": "abc"})
    assert exc.value.translation_key == "macro_arg_not_int"


async def _notebook(hass: HomeAssistant) -> str:
    hass.data.setdefault("fibbers_bridge", {})
    journal = notebook.get_journal(hass)
    await journal.ensure_loaded()
    journal._save = lambda: None
    return journal.create("n", None, None)["id"]


@pytest.mark.parametrize(
    ("kind", "stimulus"),
    [
        ("service", {"domain": "light"}),
        ("service", {"service": "turn_on"}),
        ("http", {"method": "GET"}),
    ],
)
async def test_probe_fire_missing_stimulus_fields(hass: HomeAssistant, kind, stimulus) -> None:
    nb = await _notebook(hass)
    with pytest.raises(ServiceValidationError):
        await notebook.fire(hass, nb, kind=kind, entry_id="x", stimulus=stimulus)


async def test_probe_fire_service_with_bad_data(hass: HomeAssistant) -> None:
    import voluptuous as vol

    nb = await _notebook(hass)

    async def handler(call) -> None:
        pass

    hass.services.async_register(
        "test", "strict", handler, schema=vol.Schema({vol.Required("x"): int})
    )
    with pytest.raises(ServiceValidationError) as exc:
        await notebook.fire(
            hass, nb, kind="service", stimulus={"domain": "test", "service": "strict", "data": {}}
        )
    assert exc.value.translation_key == "probe_service_invalid"
