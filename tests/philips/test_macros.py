"""Macro argument validation happens before any key is sent."""

from __future__ import annotations

import pytest

from homeassistant.exceptions import ServiceValidationError

from custom_components.fibbers_bridge.philips.macros import _validate_args

_SPEC = {"index": {"type": "int", "min": 0, "max": 4}}


def test_in_range_arg_passes():
    assert _validate_args(_SPEC, {"index": 2}) == {"index": 2}


def test_out_of_range_arg_rejected():
    with pytest.raises(ServiceValidationError):
        _validate_args(_SPEC, {"index": 5})


def test_missing_arg_rejected():
    with pytest.raises(ServiceValidationError):
        _validate_args(_SPEC, {})


def test_macro_files_are_read_once_until_they_change(hass, tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace

    from homeassistant.util import yaml as ha_yaml

    from custom_components.fibbers_bridge.philips import macros

    hass.config.config_dir = str(tmp_path)
    user = tmp_path / "fibbers_bridge" / "macros"
    user.mkdir(parents=True)
    mine = user / "mine.yaml"
    mine.write_text("macros:\n  hello:\n    steps: [Home]\n", encoding="utf-8")
    loads = []
    real = ha_yaml.load_yaml
    monkeypatch.setattr(ha_yaml, "load_yaml", lambda path: loads.append(path) or real(path))
    source = SimpleNamespace(model="43PUS7608/12", system={})

    assert "hello" in macros._collect(hass, source)
    first = len(loads)
    assert "hello" in macros._collect(hass, source)
    assert len(loads) == first

    mine.write_text("macros:\n  bye:\n    steps: [Back]\n", encoding="utf-8")
    os.utime(mine, (os.path.getmtime(mine) + 5,) * 2)
    assert "bye" in macros._collect(hass, source)
    assert len(loads) == first + 1
