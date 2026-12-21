"""Service schemas bound the inputs that drive long-running loops."""

from __future__ import annotations

import pytest
import voluptuous as vol

from custom_components.fibbers_bridge.philips.services import SWEEP_SCHEMA, _TV_SEND_KEYS_FIELDS


def test_sweep_accepts_a_normal_range():
    assert SWEEP_SCHEMA({"entry_id": "e", "start": 1, "end": 300})["step"] == 1


@pytest.mark.parametrize(
    "data",
    [
        {"start": -1, "end": 10},
        {"start": 0, "end": 100001},
        {"start": 0, "end": 5000},
        {"start": 10, "end": 1},
        {"start": 0, "end": 10, "step": 0},
    ],
)
def test_sweep_rejects_unbounded_ranges(data):
    with pytest.raises(vol.Invalid):
        SWEEP_SCHEMA({"entry_id": "e", **data})


def test_sweep_span_counts_the_step():
    SWEEP_SCHEMA({"entry_id": "e", "start": 0, "end": 19990, "step": 10})


@pytest.mark.parametrize("field", ["delay_ms", "settle_ms"])
def test_send_keys_delays_are_bounded(field):
    schema = vol.Schema(_TV_SEND_KEYS_FIELDS)
    schema({"entry_id": "e", "keys": ["Home"], field: 10000})
    with pytest.raises(vol.Invalid):
        schema({"entry_id": "e", "keys": ["Home"], field: 10001})
    with pytest.raises(vol.Invalid):
        schema({"entry_id": "e", "keys": ["Home"], field: -1})
