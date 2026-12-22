"""Capability probe for a paired Philips TV.

`ha-philipsjs` gates most calls on `system.featuring.jsonfeatures`, but Titan OS
sets serve endpoints they don't list there. This asks each endpoint directly and
keeps the HTTP status, which the library's `getReq` turns into None:

* 200: there, advertised or not.
* 404: not implemented on this firmware.
* 401: a pairing problem. 403 is how Titan OS answers a path it doesn't implement
  (docs/TITANOS.md), so it rarely means "re-pair".

Read-only.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING, Any

from . import jointspace
from .tvsettings import STRUCTURE

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .ambilight import AmbilightSource

_LOGGER = logging.getLogger(__name__)

_MAX_JSON_BYTES = 1_048_576  # parsed; anything larger isn't a menu
_MAX_PREVIEW_BYTES = 4096  # kept in the result; a person reads it


@dataclass(frozen=True)
class Endpoint:
    """One endpoint to probe, and what a 200 from it would buy us."""

    path: str
    method: str
    purpose: str
    payload: dict[str, Any] | None = None


# Ordered most- to least-interesting; the summary reads the first hit.
PROBE_ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint(
        STRUCTURE,
        "GET",
        "Settings tree — picture style/profile, brightness, contrast, colour",
    ),
    Endpoint("ambilight/supportedstyles", "GET", "Ambilight preset list"),
    Endpoint("ambilight/currentconfiguration", "GET", "Current Ambilight preset"),
    Endpoint("ambilight/power", "GET", "Ambilight on/off"),
    Endpoint("ambilight/topology", "GET", "Ambilight LED layout"),
    Endpoint(
        "menuitems/settings/current",
        "POST",
        "Read a settings node (root, always exists) — proves the read path",
        {"nodes": [{"nodeid": 1}]},
    ),
    Endpoint("screenshot", "GET", "Still frame of what is on screen"),
    Endpoint("applications", "GET", "Installed app list"),
)

SETTINGS_PATH = PROBE_ENDPOINTS[0].path


# --- pure helpers (no I/O) -----------------------------------------------------


def verdict_for(status: int | None) -> str:
    """Classify an HTTP status into what it means for building on the endpoint."""
    if status is None:
        return "unreachable"
    if status == 200:
        return "available"
    if status in (401, 403):
        return "forbidden"
    if status == 404:
        return "not_implemented"
    return "unexpected"


def advertised_features(system: Mapping[str, Any] | None) -> dict[str, Any]:
    """Pull `featuring.jsonfeatures` / `systemfeatures` out of a system blob."""
    featuring = (system or {}).get("featuring") or {}
    if not isinstance(featuring, Mapping):
        return {"jsonfeatures": None, "systemfeatures": None}
    return {
        "jsonfeatures": featuring.get("jsonfeatures"),
        "systemfeatures": featuring.get("systemfeatures"),
    }


def os_type(system: Mapping[str, Any] | None) -> str | None:
    systemfeatures = advertised_features(system).get("systemfeatures")
    found = systemfeatures.get("os_type") if isinstance(systemfeatures, Mapping) else None
    return found or (system or {}).get("os_type")


def feature_advertised(system: Mapping[str, Any] | None, feature: str) -> bool:
    """Whether the TV lists `feature` in its advertised json features."""
    jsonfeatures = advertised_features(system).get("jsonfeatures")
    return isinstance(jsonfeatures, Mapping) and feature in jsonfeatures


def trim_previews(
    results: dict[str, dict[str, Any]], limit: int = _MAX_PREVIEW_BYTES
) -> dict[str, dict[str, Any]]:
    """Drop parsed bodies too large to read, and say so."""
    for result in results.values():
        if "json" in result and result.get("bytes", 0) > limit:
            del result["json"]
            result["json_omitted"] = True
    return results


def collect_nodes(structure: Any, _depth: int = 0) -> list[dict[str, Any]]:
    """Every node with an id in a `menuitems/settings/structure` tree, however the
    firmware nests it: what `current` reads and `update` writes."""
    # Deep enough for any real menu; a guard against a self-referential payload.
    if _depth > 12:
        return []
    found: list[dict[str, Any]] = []
    if isinstance(structure, dict):
        node_id = structure.get("node_id", structure.get("nodeid"))
        if isinstance(node_id, int):
            found.append(
                {
                    "node_id": node_id,
                    "type": structure.get("type"),
                    "context": structure.get("context"),
                    "string_id": structure.get("string_id"),
                }
            )
        for value in structure.values():
            found.extend(collect_nodes(value, _depth + 1))
    elif isinstance(structure, list):
        for value in structure:
            found.extend(collect_nodes(value, _depth + 1))
    return found


def summarise(
    results: dict[str, dict[str, Any]], node_count: int
) -> tuple[bool, str]:
    """Reduce the raw probe into (settings_available, one-sentence verdict)."""
    settings = results.get(SETTINGS_PATH, {})
    verdict = settings.get("verdict")

    if verdict == "available":
        if node_count:
            return True, (
                f"The settings tree is there (unadvertised) with {node_count} "
                "addressable nodes — brightness and picture profiles can be read "
                "and set over the API."
            )
        return True, (
            "The settings endpoint answered 200 but returned no addressable "
            "nodes — likely a stub. Check the raw payload."
        )

    if verdict == "not_implemented":
        return False, (
            "This firmware does not implement the settings tree (404). Brightness "
            "and picture profiles cannot be set over the API — remote key macros "
            "are the only route."
        )
    if verdict == "forbidden" and settings.get("status") == 403:
        return False, (
            "The TV refused the settings endpoint (403). Titan OS answers 403 for "
            "paths it doesn't implement, so remote key macros are the likely route; "
            "re-pairing only helps if /system fails as well."
        )
    if verdict == "forbidden":
        return False, (
            "The settings endpoint refused the request (401), a pairing problem: "
            "re-pair the TV and probe again."
        )
    if verdict == "unreachable":
        return False, (
            "Could not reach the TV. Make sure it is powered on and on the same "
            "network, then probe again."
        )
    return False, "The settings endpoint returned an unexpected status."


# --- I/O -----------------------------------------------------------------------


async def _probe_one(source: AmbilightSource, endpoint: Endpoint) -> dict[str, Any]:
    """Issue one request and report what came back, never raising."""
    result: dict[str, Any] = {
        "purpose": endpoint.purpose,
        "method": endpoint.method,
    }
    try:
        response = await jointspace.raw_request(
            source, endpoint.method, endpoint.path, endpoint.payload
        )
    except jointspace.JointSpaceError as err:
        result["status"] = None
        result["verdict"] = verdict_for(None)
        result["error"] = str(err.__cause__ or err)
        return result

    body = response.content or b""
    result["status"] = response.status_code
    result["verdict"] = verdict_for(response.status_code)
    result["content_type"] = response.headers.get("content-type")
    result["bytes"] = len(body)

    # Large bodies are trimmed after their node ids are read, not here.
    content_type = result["content_type"] or ""
    if (
        response.status_code == 200
        and "json" in content_type
        and len(body) <= _MAX_JSON_BYTES
    ):
        try:
            result["json"] = response.json()
        except ValueError:
            result["json"] = None
    return result


async def probe_capabilities(
    source: AmbilightSource, *, include_raw: bool = False
) -> dict[str, Any]:
    """What the TV advertises, what each endpoint answered, the settings nodes and a
    one-line verdict."""
    report: dict[str, Any] = {
        "host": source.host,
        "name": source.name,
        "model": source.model,
    }

    try:
        await source.ensure_transport()
    except Exception as err:  # noqa: BLE001 - probe anyway; the statuses will tell
        report["transport_error"] = str(err)

    # the blob stored at pairing; the client's own copy needs a getSystem() we never make
    system = source.system or {}
    report["os_type"] = os_type(system)
    report["advertised"] = advertised_features(system)
    report["menuitems_advertised"] = feature_advertised(system, "menuitems")

    # all reads, so ask at once: a sleeping TV costs one timeout, not eight
    answers = await asyncio.gather(*(_probe_one(source, e) for e in PROBE_ENDPOINTS))
    results = {e.path: answer for e, answer in zip(PROBE_ENDPOINTS, answers)}
    structure = results.get(SETTINGS_PATH, {}).get("json")
    nodes = collect_nodes(structure)
    # After collect_nodes: trimming drops a large tree.
    report["endpoints"] = trim_previews(results)
    report["settings_nodes"] = len(nodes)
    # A full menu has hundreds of nodes; `include_raw` gives them all.
    report["settings_nodes_sample"] = nodes[:25]
    if include_raw:
        report["raw"] = structure

    available, summary = summarise(results, len(nodes))
    report["settings_available"] = available
    report["summary"] = summary
    return report
