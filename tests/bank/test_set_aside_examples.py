"""An account set aside for the rent, on the household of `sample_household`: the answers of
`data/set_aside.json`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from custom_components.fibbers_bridge.finance.merchants import savings_key
from homeassistant.core import HomeAssistant

from . import sample_household as sample
from .conftest import add_subentry, setup
from .household_data import raw

EXAMPLES = json.loads(
    (Path(__file__).parent / "data" / "set_aside.json").read_text(encoding="utf-8")
)
CASES = [name for name in EXAMPLES if name != "note"]
NUMBER = "B11112222"
BUFFER = savings_key(NUMBER)
NOTHING_THEN = {"balance": 0, "date": "2031-02-20"}  # the day before the pay period


def moved(amount: float, day: str = "2031-02-27", ref: str = "to-buffer") -> dict[str, Any]:
    """From the joint account to Buffer; a negative amount comes back."""
    way = "To" if amount > 0 else "From"
    return raw(-amount, day, "Sam", text=f"{way} savings account {NUMBER}", ref=ref)


async def start(hass: HomeAssistant, pem: str, client: Any, freezer, amount: float) -> None:
    """The household after moving `amount` to Buffer, which isn't linked."""
    freezer.move_to(sample.NOW)
    client.transactions = sample.payments()
    if amount:
        client.transactions["uid-joint"].append(moved(amount))
    client.balances = sample.balances({"uid-joint": -amount})
    await setup(hass, sample.add_entries(hass, pem))


async def set_aside(hass: HomeAssistant, purpose: str = "rent", **data: Any) -> None:
    await add_subentry(
        hass,
        "savings_account",
        "Buffer",
        account=BUFFER,
        **{"for": purpose, **NOTHING_THEN, **data},
    )


def attributes(hass: HomeAssistant, name: str = "day_budget") -> dict[str, Any]:
    return hass.states.get(f"sensor.household_{name}").attributes


def lines(hass: HomeAssistant) -> dict[str, dict[str, Any]]:
    return {line["key"]: line for line in attributes(hass)["calculation"]["lines"]}


def moves(hass: HomeAssistant) -> list[dict[str, Any]]:
    return [
        {k: v for k, v in one.items() if k != "entity"}
        for one in attributes(hass, "savings")["moves"]
    ]


@pytest.mark.parametrize("name", CASES)
async def test_without_the_setting(
    hass: HomeAssistant, pem: str, fake_client, freezer, name: str
) -> None:
    case = EXAMPLES[name]
    await start(hass, pem, fake_client, freezer, case["in_buffer"])
    now, expected = attributes(hass), case["without_the_setting"]
    assert (now["calculation"]["remaining"], now["today"]["budget"]) == (
        expected["remaining"],
        expected["budget_per_day"],
    )
    assert "set_aside" not in lines(hass)
    assert lines(hass).get("own_accounts", {"done": 0})["done"] == -case["in_buffer"]


@pytest.mark.parametrize("name", CASES)
async def test_the_examples(hass: HomeAssistant, pem: str, fake_client, freezer, name: str) -> None:
    case = EXAMPLES[name]
    await start(hass, pem, fake_client, freezer, case["in_buffer"])
    await set_aside(hass)
    now = attributes(hass)
    assert now["today"]["budget"] == case["budget_per_day"]
    assert now["calculation"]["remaining"] == case["remaining"]
    assert moves(hass) == case["moves"]
    expected = case["set_aside_line"]
    if case["in_buffer"]:
        line = lines(hass)["set_aside"]
        assert {key: line[key] for key in expected} == expected
        assert (line["section"], line["name"], line["for"], line["expected_on"]) == (
            "out",
            "Buffer",
            "rent",
            "2031-03-07",
        )
    else:
        assert "set_aside" not in lines(hass)  # nothing done, nothing expected
    assert "own_accounts" not in lines(hass)
    # It adds up to the cent.
    found = now["calculation"]
    assert round(sum(line["amount"] for line in found["lines"]), 2) == found["remaining"]
    ready = [
        row["set_aside"] and row["set_aside"]["amount"]
        for row in now["fixed_costs_due"]
        if row["group"] == "rent"
    ]
    assert sum(amount or 0 for amount in ready) == case["covered"]
