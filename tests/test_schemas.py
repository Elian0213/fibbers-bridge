"""Service schemas: the form, the texts and the schema agree, and the inputs that
drive long-running loops are bounded."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import voluptuous as vol
import yaml

from custom_components.fibbers_bridge.actions import Service
from custom_components.fibbers_bridge.philips.services import _TV_SEND_KEYS_FIELDS, SWEEP_SCHEMA
from custom_components.fibbers_bridge.services import AREAS

ROOT = Path(__file__).parents[1] / "custom_components" / "fibbers_bridge"
SERVICES = [service for area in AREAS for service in area.SERVICES]


@pytest.mark.parametrize("service", SERVICES, ids=lambda service: service.name)
def test_actions_offer_the_fields_their_schema_takes(service: Service) -> None:
    fields = service.schema
    if service.schema is SWEEP_SCHEMA:
        fields = ("entry_id", "start", "end", "step")
    form = yaml.safe_load((ROOT / "services.yaml").read_text(encoding="utf-8"))[service.name] or {}
    texts = json.loads((ROOT / "strings.json").read_text(encoding="utf-8"))["services"][
        service.name
    ]
    assert (
        set(form.get("fields", {})) == set(texts.get("fields", {})) == {str(key) for key in fields}
    )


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
