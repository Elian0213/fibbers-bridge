"""Pure probe-journal helpers — markdown export and macro extraction."""

from __future__ import annotations

from custom_components.fibbers_bridge.probe.export import macro_steps_from_entries, to_markdown


def _key(cmd: str) -> dict:
    return {"kind": "remote_key", "stimulus": {"keys": [cmd]}}


def test_macro_steps_collapse_and_anchor():
    steps = macro_steps_from_entries([_key("CursorUp"), _key("CursorUp"), _key("Confirm")])
    # anchor prepended (Back x3 -> Home), then the collapsed run
    assert steps[:3] == [{"key": "Back"}, {"key": "Back"}, {"key": "Back"}]
    assert steps[-2:] == [{"key": "CursorUp", "repeat": 2}, "Confirm"]


def test_macro_steps_can_skip_anchor():
    steps = macro_steps_from_entries([_key("Home")], anchor=False)
    assert steps == ["Home"]


def test_to_markdown_zero_entries_does_not_raise():
    md = to_markdown({"name": "Empty", "entries": []})
    assert "# Empty" in md
    assert "| Time | Kind |" in md


def test_to_markdown_renders_device_and_entries():
    notebook = {
        "name": "N",
        "device": {"Model": "43PUS7608/12"},
        "entries": [
            {
                "ts": "t1",
                "kind": "remote_key",
                "stimulus": {"keys": ["Home"]},
                "outcome": "works",
                "observation": "home",
            },
        ],
    }
    md = to_markdown(notebook)
    assert "| Model | 43PUS7608/12 |" in md
    assert "Home" in md and "works" in md


def _fired(*keys) -> dict:
    # the shape probe.fire stores
    return {"kind": "remote_key", "stimulus": {"keys": list(keys)}}


def test_macro_steps_from_fired_entries():
    steps = macro_steps_from_entries(
        [
            _fired("CursorUp"),
            _fired("CursorUp", "Confirm"),
            _fired({"key": "CursorDown", "repeat": 2}),
        ],
        anchor=False,
    )
    assert steps == [
        {"key": "CursorUp", "repeat": 2},
        "Confirm",
        {"key": "CursorDown", "repeat": 2},
    ]


def test_macro_steps_keep_select_steps():
    select = {"select": {"direction": "down", "index": 2, "length": 5}}
    steps = macro_steps_from_entries([_fired("Home", select, "Confirm")], anchor=False)
    assert steps == ["Home", select, "Confirm"]


def _card_fire(*keys) -> dict:
    # how the fibbers-probe card records a key: remote.send_command via kind service
    return {
        "kind": "service",
        "stimulus": {
            "domain": "remote",
            "service": "send_command",
            "data": {"entity_id": "remote.tv", "command": list(keys)},
        },
    }


def test_macro_steps_from_card_fired_entries():
    steps = macro_steps_from_entries(
        [_card_fire("CursorUp"), _card_fire("CursorUp"), _card_fire("Back", "Home")], anchor=False
    )
    assert steps == [{"key": "CursorUp", "repeat": 2}, "Back", "Home"]


def test_other_service_entries_are_not_keys():
    entry = {"kind": "service", "stimulus": {"domain": "light", "service": "turn_on", "data": {}}}
    assert macro_steps_from_entries([entry], anchor=False) == []


def test_markdown_shows_card_fired_keys():
    md = to_markdown({"name": "N", "entries": [{"ts": "t", **_card_fire("Mute")}]})
    assert "Mute" in md
