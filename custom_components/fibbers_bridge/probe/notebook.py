"""The probe journal — record a stimulus and what a human saw, in one action.

Firing and recording are the same call (`probe_fire`), so an observation can never
be lost to a forgotten note. Notebooks persist via HA's Store; entries stream to
subscribed cards.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import re
import time
from typing import Any

import voluptuous as vol

from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util, ulid as ulid_util

from ..const import DOMAIN, PROBE_STORAGE_KEY, PROBE_STORAGE_VERSION
from ..philips import jointspace, remote
from ..philips.ambilight import get_source
from ..runtime import bridge_data
from . import export

_LOGGER = logging.getLogger(__name__)


MACRO_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")


# --- journal -------------------------------------------------------------------


class ProbeJournal:
    """Notebooks of probe entries, backed by HA Store."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store: Store = Store(hass, PROBE_STORAGE_VERSION, PROBE_STORAGE_KEY)
        self._notebooks: dict[str, dict[str, Any]] = {}
        self._loaded = False
        self._load_lock = asyncio.Lock()

    async def ensure_loaded(self) -> None:
        async with self._load_lock:
            if self._loaded:
                return
            data = await self._store.async_load()
            self._notebooks = (data or {}).get("notebooks", {})
            self._loaded = True

    def _save(self) -> None:
        self._store.async_delay_save(lambda: {"notebooks": self._notebooks}, 2.0)

    def _get(self, notebook_id: str) -> dict[str, Any]:
        notebook = self._notebooks.get(notebook_id)
        if notebook is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="notebook_not_found",
                translation_placeholders={"notebook": notebook_id},
            )
        return notebook

    def create(self, name: str, target: str | None, device: dict[str, Any] | None) -> dict[str, Any]:
        notebook = {
            "id": ulid_util.ulid_now(),
            "name": name,
            "target": target,
            "device": device or {},
            "created": dt_util.utcnow().isoformat(),
            "entries": [],
        }
        self._notebooks[notebook["id"]] = notebook
        self._save()
        return {k: v for k, v in notebook.items() if k != "entries"}

    def list(self) -> list[dict[str, Any]]:
        return [
            {
                "id": nb["id"],
                "name": nb["name"],
                "target": nb.get("target"),
                "entries": len(nb.get("entries", [])),
            }
            for nb in self._notebooks.values()
        ]

    def delete(self, notebook_id: str) -> None:
        self._notebooks.pop(notebook_id, None)
        self._save()

    def entries(self, notebook_id: str) -> list[dict[str, Any]]:
        return list(self._get(notebook_id).get("entries", []))

    def _append(self, notebook_id: str, entry: dict[str, Any]) -> dict[str, Any]:
        self._get(notebook_id)["entries"].append(entry)
        self._save()
        bridge_data(self.hass).probe_subscribers.send(notebook_id, entry)
        return entry

    def note(self, notebook_id: str, text: str) -> dict[str, Any]:
        return self._append(notebook_id, _new_entry("note", None, {}, 0, observation=text))

    def annotate(
        self,
        notebook_id: str,
        entry_id: str | None,
        observation: str | None,
        outcome: str | None,
        tags: list[str] | None,
    ) -> dict[str, Any]:
        entries = self._get(notebook_id)["entries"]
        if not entries:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="notebook_empty")
        entry = next((e for e in reversed(entries) if e["id"] == entry_id), None) if entry_id else entries[-1]
        if entry is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="entry_not_found",
                translation_placeholders={"entry": entry_id},
            )
        if observation is not None:
            entry["observation"] = observation
        if outcome is not None:
            entry["outcome"] = outcome
        if tags is not None:
            entry["tags"] = tags
        self._save()
        bridge_data(self.hass).probe_subscribers.send(notebook_id, entry)
        return entry

    def export(self, notebook_id: str) -> str:
        return export.to_markdown(self._get(notebook_id))

    async def promote(
        self, notebook_id: str, entry_ids: list[str], name: str, args: dict[str, Any] | None
    ) -> dict[str, Any]:
        if not MACRO_NAME.match(name):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="macro_name_invalid",
                translation_placeholders={"name": repr(name)},
            )
        entries = self._get(notebook_id)["entries"]
        chosen = [e for e in entries if e["id"] in set(entry_ids)] if entry_ids else entries
        steps = export.macro_steps_from_entries(chosen)
        doc = {
            "meta": {"generated": dt_util.utcnow().isoformat(), "source_notebook": notebook_id},
            "macros": {
                name: {
                    "description": f"Promoted from notebook {self._get(notebook_id)['name']}.",
                    "verified": False,
                    "anchor": "home",
                    **({"args": args} if args else {}),
                    "steps": steps,
                }
            },
        }
        macros_dir = Path(self.hass.config.path(DOMAIN, "macros"))
        path = macros_dir / f"{name}.yaml"
        if path.resolve().parent != macros_dir.resolve():
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="macro_name_outside",
                translation_placeholders={"name": repr(name)},
            )
        text = await self.hass.async_add_executor_job(_write_yaml, path, doc)
        return {"path": str(path), "yaml": text}


def _write_yaml(path: Path, doc: dict[str, Any]) -> str:
    import yaml  # noqa: PLC0415 - PyYAML ships with Home Assistant

    path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(doc, sort_keys=False, default_flow_style=False)
    path.write_text(text, encoding="utf-8")
    return text


def _new_entry(
    kind: str,
    target: str | None,
    stimulus: dict[str, Any],
    elapsed_ms: int,
    *,
    observation: str | None = None,
    outcome: str = "unknown",
) -> dict[str, Any]:
    return {
        "id": ulid_util.ulid_now(),
        "ts": dt_util.utcnow().isoformat(),
        "kind": kind,
        "target": target,
        "stimulus": stimulus,
        "elapsed_ms": elapsed_ms,
        "observation": observation,
        "outcome": outcome,
        "tags": [],
    }


def get_journal(hass: HomeAssistant) -> ProbeJournal:
    data = bridge_data(hass)
    if data.journal is None:
        data.journal = ProbeJournal(hass)
    return data.journal


# --- fire: execute a stimulus and record it ------------------------------------


async def fire(
    hass: HomeAssistant,
    notebook_id: str,
    *,
    kind: str,
    entry_id: str | None = None,
    target: str | None = None,
    stimulus: dict[str, Any] | None = None,
    context: Context | None = None,
) -> dict[str, Any]:
    """Send a stimulus and record the entry in one action."""
    journal_ = get_journal(hass)
    await journal_.ensure_loaded()
    journal_._get(notebook_id)
    stimulus = dict(stimulus or {})
    began = time.monotonic()

    if kind == "remote_key":
        source = get_source(hass, _require(entry_id, "entry_id"))
        keys = stimulus.get("keys")
        if not keys:
            single = stimulus.get("command") or stimulus.get("key")
            if single:
                keys = [single]
        if not keys:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="probe_keys_missing")
        result = await remote.send_keys(hass, source, list(keys))
        elapsed = result["elapsed_ms"]
        target = target or source.name
        stimulus = {"keys": list(keys)}
    elif kind == "service":
        domain = _require(stimulus.get("domain"), "stimulus.domain")
        service = _require(stimulus.get("service"), "stimulus.service")
        try:
            await hass.services.async_call(
                domain, service, stimulus.get("data") or {}, blocking=True, context=context
            )
        except vol.Invalid as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="probe_service_invalid",
                translation_placeholders={"service": f"{domain}.{service}", "error": str(err)},
            ) from err
        elapsed = round((time.monotonic() - began) * 1000)
        target = target or f"{domain}.{service}"
    elif kind == "http":
        path = _require(stimulus.get("path"), "stimulus.path")
        source = get_source(hass, _require(entry_id, "entry_id"))
        await jointspace.request_json(
            source, stimulus.get("method", "GET"), path, stimulus.get("body")
        )
        elapsed = round((time.monotonic() - began) * 1000)
        target = target or source.host
    else:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="probe_kind_unknown",
            translation_placeholders={"kind": str(kind)},
        )

    return journal_._append(notebook_id, _new_entry(kind, target, stimulus, elapsed))


def _require(value: str | None, name: str) -> str:
    if not value:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="field_required",
            translation_placeholders={"field": name},
        )
    return value
