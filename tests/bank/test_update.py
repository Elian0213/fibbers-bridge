"""Updating from 0.10.1. `data/stored_by_0.10.1.json` is what that version itself had stored of the
sample household on Thursday 6 March 2031: the database, the settings, the read stamps and its
sensors, right after a read at 13:00. By then a budget was kept on four days, a payment had a category by hand, one question
was answered with yes and one with no, and the amount to save was chosen."""

from __future__ import annotations

from datetime import timedelta
import json
from pathlib import Path
import sqlite3
from types import MappingProxyType
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from custom_components.fibbers_bridge.bank.store import MIGRATIONS
from custom_components.fibbers_bridge.const import DOMAIN
from homeassistant.components.recorder import get_instance, history
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import sample_household as sample
from .conftest import later
from .household_data import raw
from .test_questions import DAYS, IBAN

STORED = json.loads(
    (Path(__file__).parent / "data" / "stored_by_0.10.1.json").read_text(encoding="utf-8")
)
KINDS = ("unit_of_measurement", "state_class", "device_class")
PAYMENTS = "SELECT account, key, date, amount, shop, made FROM transactions ORDER BY account, key"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_db_url, enable_custom_integrations):
    """The suite's own, after the recorder's database: that has to be there before Home Assistant."""


def rows(path: str, sql: str) -> list[tuple[Any, ...]]:
    with sqlite3.connect(path) as conn:
        return conn.execute(sql).fetchall()


@pytest.fixture
def before(
    hass: HomeAssistant, pem: str, fake_client, freezer: FrozenDateTimeFactory, hass_storage
) -> str:
    """Home Assistant as 0.10.1 left it; returns the database's path."""
    freezer.move_to("2031-03-06T13:20:00-08:00")
    path = hass.config.path("fibbers_bridge.db")
    with sqlite3.connect(path) as conn:
        conn.executescript("\n".join(STORED["database"]))
        conn.execute(f"PRAGMA user_version = {STORED['user_version']}")
    for key, data in STORED["banks"].items():
        hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": data}
    for stored in STORED["entries"]:
        secret = {"private_key": pem} if stored["entry_id"] != "household" else {}
        MockConfigEntry(
            domain=DOMAIN,
            entry_id=stored["entry_id"],
            title=stored["title"],
            unique_id=stored["unique_id"],
            data=stored["data"] | secret,
            options=stored["options"],
            subentries_data=[
                {**sub, "data": MappingProxyType(sub["data"])} for sub in stored["subentries"]
            ],
            minor_version=stored["minor_version"],
        ).add_to_hass(hass)
    registry = er.async_get(hass)
    for one in STORED["entities"]:
        platform, name = one["entity_id"].split(".")
        entry = hass.config_entries.async_get_entry(one["entry"])
        made = registry.async_get_or_create(
            platform, DOMAIN, one["unique_id"], config_entry=entry, suggested_object_id=name
        )
        assert made.entity_id == one["entity_id"]
    # The bank still gives what it gave.
    fake_client.transactions = sample.payments()
    fake_client.transactions["uid-sam"] += [
        raw(-50, day, "Rainy Day Savings", iban=IBAN) for day in DAYS
    ]
    garage = (("2030-12-22", 30), ("2031-01-09", 40), ("2031-02-04", 50), ("2031-02-27", 250))
    fake_client.transactions["uid-sam"] += [raw(-amount, day, "Shell") for day, amount in garage]
    fake_client.balances = sample.balances()
    return path


async def update(hass: HomeAssistant) -> None:
    await hass.config_entries.async_setup("entry-sam")
    await hass.async_block_till_done(wait_background_tasks=True)


async def ask(hass: HomeAssistant, action: str, **fields: Any) -> dict[str, Any]:
    return await hass.services.async_call(
        DOMAIN, action, fields, blocking=True, return_response=True
    )


def sensors(hass: HomeAssistant) -> dict[str, str]:
    return {
        e.entity_id: e.unique_id
        for e in er.async_get(hass).entities.values()
        if e.platform == DOMAIN
    }


async def test_every_payment_is_still_there(
    hass: HomeAssistant, before: str, freezer: FrozenDateTimeFactory
) -> None:
    had = rows(before, PAYMENTS)
    total = round(sum(row[3] for row in had), 2)
    assert len(had) > 80
    assert rows(before, "PRAGMA user_version") == [(6,)]
    await update(hass)
    assert rows(before, "PRAGMA user_version") == [(len(MIGRATIONS),)] == [(7,)]
    await later(hass, freezer, 24)  # and once the bank has been read again
    now = rows(before, PAYMENTS)
    assert (len(now), round(sum(row[3] for row in now), 2)) == (len(had), total)
    assert now == had
    shown = (await ask(hass, "bank_transactions", start_date="2030-01-01"))["transactions"]
    assert (len(shown), round(sum(row["amount"] for row in shown), 2)) == (len(had), total)


async def test_the_last_read_keeps_its_time(hass: HomeAssistant, before: str, fake_client) -> None:
    """Without a new read yesterday is as complete as it was."""
    await update(hass)
    assert fake_client.calls == []
    now = hass.states.get("sensor.household_day_budget").attributes
    banks = ("entry-sam", "entry-robin")
    assert STORED["shown"] == {
        "complete_until": {
            bank: hass.config_entries.async_get_entry(
                bank
            ).runtime_data.data.complete_until.isoformat()
            for bank in banks
        },
        **{key: now[key] for key in ("reported_until", "yesterday")},
        **{key: now["insights"][key] for key in ("days", "plan", "streak")},
    }
    assert STORED["shown"]["reported_until"] == "2031-03-05"


async def test_a_time_of_another_day_is_not_the_last_read_s(
    hass: HomeAssistant, before: str, hass_storage
) -> None:
    """After a step back to 0.10.0, which only wrote the day: that day counts from midnight."""
    for key in STORED["banks"]:
        accounts = {
            account: {**stored, "last_ok_at": "2031-03-05T13:00:00-08:00"}
            for account, stored in STORED["banks"][key]["accounts"].items()
        }
        hass_storage[key]["data"] = {**STORED["banks"][key], "accounts": accounts}
    await update(hass)
    assert (
        hass.states.get("sensor.household_day_budget").attributes["reported_until"] == "2031-03-04"
    )


async def test_the_kept_budgets_are_still_there(hass: HomeAssistant, before: str) -> None:
    had = rows(before, "SELECT date, budget FROM budget_history ORDER BY date")
    assert [day for day, _ in had] == ["2031-03-03", "2031-03-04", "2031-03-05", "2031-03-06"]
    await update(hass)
    assert rows(before, "SELECT date, budget FROM budget_history ORDER BY date")[:3] == had[:3]
    days = hass.states.get("sensor.household_day_budget").attributes["this_week"]["days"]
    assert [(day["date"], day["budget"], day["budget_source"]) for day in days[:3]] == [
        (*one, "kept") for one in had[:3]
    ]
    # Nobody kept the plan of the period before; this one's is from now on.
    assert [start for start, *_ in rows(before, "SELECT start FROM period_plans")] == ["2031-02-21"]


async def test_what_was_chosen_and_answered_is_still_there(
    hass: HomeAssistant, before: str
) -> None:
    tables = ("category_overrides", "not_own", "savings_choice")
    had = {table: rows(before, f"SELECT * FROM {table}") for table in tables}
    assert [len(had[table]) for table in tables] == [2, 1, 1]
    await update(hass)
    assert {table: rows(before, f"SELECT * FROM {table}") for table in tables} == had
    found = (await ask(hass, "bank_transactions", start_date="2031-02-20"))["transactions"]
    by_hand = {
        (row["title"], row["date"]): row["category"]
        for row in found
        if row["category_source"] == "override"
    }
    assert by_hand == {
        ("Daily Basket", "2031-03-02"): "uitjes",
        ("Shell", "2031-02-27"): "eenmalig",
    }
    # Answered with no, and with yes: neither is asked again.
    kinds = {question["kind"] for question in (await ask(hass, "bank_questions"))["questions"]}
    assert not kinds & {"own_account", "one_off"}
    assert hass.states.get("number.household_save_this_period").state == "300.0"


async def test_every_sensor_keeps_its_entity_id(hass: HomeAssistant, before: str) -> None:
    had = {one["entity_id"]: one["unique_id"] for one in STORED["entities"]}
    assert sensors(hass) == had and len(had) == 35
    await update(hass)
    assert sensors(hass) == had
    for one in STORED["entities"]:
        state = hass.states.get(one["entity_id"])
        assert state is not None and state.state != "unavailable", one["entity_id"]
        # Another unit or class would start other statistics.
        assert {kind: state.attributes.get(kind) for kind in KINDS} == {
            kind: one[kind] for kind in KINDS
        }


async def test_every_sensor_keeps_its_history(
    recorder_mock, hass: HomeAssistant, before: str, freezer: FrozenDateTimeFactory
) -> None:
    ids = [one["entity_id"] for one in STORED["entities"]]
    start = dt_util.utcnow() - timedelta(minutes=1)
    for entity_id in ids:
        hass.states.async_set(entity_id, "12.34", {"from": "0.10.1"})
    await async_wait_recording_done(hass)
    for entity_id in ids:
        hass.states.async_remove(entity_id)
    freezer.tick(60)
    await update(hass)
    await async_wait_recording_done(hass)
    found = await get_instance(hass).async_add_executor_job(
        lambda: history.get_significant_states(
            hass, start, entity_ids=ids, significant_changes_only=False
        )
    )
    assert set(found) == set(ids)
    for entity_id in ids:
        assert found[entity_id][0].state == "12.34", entity_id
        assert found[entity_id][-1].state == hass.states.get(entity_id).state, entity_id
