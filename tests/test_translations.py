"""The translations match strings.json: English is a copy, Dutch a subset with the
same placeholders."""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

ROOT = Path(__file__).parents[1] / "custom_components" / "fibbers_bridge"
STRINGS = json.loads((ROOT / "strings.json").read_text(encoding="utf-8"))
PLACEHOLDER = re.compile(r"\{(\w+)\}")


def _pairs(translated: dict, source: dict, path: str = ""):
    for key, value in translated.items():
        assert key in source, f"{path}/{key} isn't in strings.json"
        if isinstance(value, dict):
            yield from _pairs(value, source[key], f"{path}/{key}")
        else:
            yield f"{path}/{key}", value, source[key]


def test_english_is_strings_json() -> None:
    assert json.loads((ROOT / "translations" / "en.json").read_text(encoding="utf-8")) == STRINGS


def test_dutch_covers_the_bank_with_the_same_placeholders() -> None:
    dutch = json.loads((ROOT / "translations" / "nl.json").read_text(encoding="utf-8"))
    for section in ("options", "selector", "entity", "issues"):
        assert dutch[section].keys() == STRINGS[section].keys(), section
    for path, text, source in _pairs(dutch, STRINGS):
        assert set(PLACEHOLDER.findall(text)) == set(PLACEHOLDER.findall(source)), path


@pytest.mark.parametrize("state", ["good", "almost", "attention"])
def test_money_health_states_are_translated(state: str) -> None:
    dutch = json.loads((ROOT / "translations" / "nl.json").read_text(encoding="utf-8"))
    assert dutch["entity"]["sensor"]["money_health"]["state"][state]
