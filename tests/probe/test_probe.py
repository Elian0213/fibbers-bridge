"""Probe journal: annotate-most-recent, empty-notebook errors, export never raises."""

from __future__ import annotations

import pytest

from custom_components.fibbers_bridge.probe.notebook import ProbeJournal
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError


async def _journal(hass: HomeAssistant) -> ProbeJournal:
    journal = ProbeJournal(hass)
    await journal.ensure_loaded()
    journal._save = lambda: None  # no delayed-save timer in a unit test
    return journal


async def test_annotate_defaults_to_most_recent(hass: HomeAssistant) -> None:
    journal = await _journal(hass)
    nb = journal.create("n", None, None)["id"]
    journal.note(nb, "first")
    journal.note(nb, "second")
    journal.annotate(nb, None, "seen it", "works", ["tag"])
    last = journal.entries(nb)[-1]
    assert last["observation"] == "seen it"
    assert last["outcome"] == "works"
    assert last["tags"] == ["tag"]


async def test_annotate_empty_notebook_raises(hass: HomeAssistant) -> None:
    journal = await _journal(hass)
    nb = journal.create("n", None, None)["id"]
    with pytest.raises(ServiceValidationError):
        journal.annotate(nb, None, "x", None, None)


async def test_export_zero_entries_does_not_raise(hass: HomeAssistant) -> None:
    journal = await _journal(hass)
    nb = journal.create("empty", None, None)["id"]
    assert "# empty" in journal.export(nb)


@pytest.mark.parametrize("name", ["../../configuration", "a/b", "..", "", "x" * 65, "Bad Name"])
async def test_promote_rejects_unsafe_names(hass: HomeAssistant, tmp_path, name: str) -> None:
    hass.config.config_dir = str(tmp_path)
    journal = await _journal(hass)
    nb = journal.create("n", None, None)["id"]
    with pytest.raises(ServiceValidationError):
        await journal.promote(nb, [], name, None)
    assert not any(tmp_path.rglob("*.yaml"))


async def test_promote_writes_inside_the_macros_dir(hass: HomeAssistant, tmp_path) -> None:
    hass.config.config_dir = str(tmp_path)
    journal = await _journal(hass)
    nb = journal.create("n", None, None)["id"]
    result = await journal.promote(nb, [], "picture_style-2", None)
    assert result["path"] == str(tmp_path / "fibbers_bridge" / "macros" / "picture_style-2.yaml")


async def test_promote_schema_rejects_traversal(hass: HomeAssistant) -> None:
    import voluptuous as vol

    from custom_components.fibbers_bridge.probe.services import _PROBE_PROMOTE_FIELDS

    schema = vol.Schema(_PROBE_PROMOTE_FIELDS)
    schema({"notebook": "n", "name": "picture_style"})
    for name in ("ok/../x", "../x", "ok\n"):
        with pytest.raises(vol.Invalid):
            schema({"notebook": "n", "name": name})


async def test_concurrent_first_load_keeps_one_store(hass: HomeAssistant) -> None:
    import asyncio

    journal = ProbeJournal(hass)
    journal._save = lambda: None
    gates = [asyncio.Event(), asyncio.Event()]
    waiting = list(gates)

    async def slow_load():
        await waiting.pop(0).wait()
        return None

    journal._store.async_load = slow_load
    first = asyncio.create_task(journal.ensure_loaded())
    second = asyncio.create_task(journal.ensure_loaded())
    await asyncio.sleep(0)
    gates[0].set()
    await first
    nb = journal.create("n", None, None)["id"]
    gates[1].set()
    await second
    assert journal.entries(nb) == []


async def test_fire_checks_the_notebook_before_sending(hass: HomeAssistant) -> None:
    from custom_components.fibbers_bridge.probe import notebook
    from homeassistant.core import ServiceCall

    hass.data.setdefault("fibbers_bridge", {})
    calls: list[ServiceCall] = []

    async def record(call: ServiceCall) -> None:
        calls.append(call)

    hass.services.async_register("test", "record", record)
    with pytest.raises(ServiceValidationError) as exc:
        await notebook.fire(
            hass, "missing", kind="service", stimulus={"domain": "test", "service": "record"}
        )
    assert exc.value.translation_key == "notebook_not_found"
    assert calls == []
