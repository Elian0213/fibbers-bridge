"""Named, per-model key macros — shipped with the integration, overridable by the user.

A macro is a reliable key sequence for one thing (e.g. set the picture style). It
says what it *sent*; it can never report what the TV now *is* — Titan OS gives no
feedback.
"""

from __future__ import annotations

import fnmatch
import logging
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from ..const import DOMAIN
from . import remote
from .tvprobe import os_type as os_type_of

if TYPE_CHECKING:
    from .ambilight import AmbilightSource

_LOGGER = logging.getLogger(__name__)

_TEMPLATE = re.compile(r"^\{\{\s*(\w+)\s*\}\}$")


def _matches(meta: dict[str, Any], source: AmbilightSource) -> bool:
    model = meta.get("model")
    os_type = meta.get("os_type")
    if model and not fnmatch.fnmatch(source.model or "", model):
        return False
    return not os_type or (os_type_of(source.system) or "").lower() == str(os_type).lower()


# path -> (mtime, parsed); a file is parsed again only when it changes
_PARSED: dict[Path, tuple[float, Any]] = {}


def _load(path: Path) -> Any:
    from homeassistant.util import yaml as ha_yaml  # noqa: PLC0415

    mtime = path.stat().st_mtime
    hit = _PARSED.get(path)
    if hit is None or hit[0] != mtime:
        hit = _PARSED[path] = (mtime, ha_yaml.load_yaml(str(path)))
    return hit[1]


def _load_docs(root: Path) -> list[dict[str, Any]]:
    """Every macro file in root and its direct subfolders (macros/<os_type>/)."""
    docs: list[dict[str, Any]] = []
    for path in sorted(root.glob("*/*.yaml")) + sorted(root.glob("*.yaml")):
        try:
            data = _load(path)
        except Exception as err:  # noqa: BLE001 - a broken user file must not kill the rest
            _LOGGER.warning("Skipping macro file %s: %s", path, err)
            continue
        if isinstance(data, dict):
            docs.append(data)
    return docs


def _collect(hass: HomeAssistant, source: AmbilightSource) -> dict[str, dict[str, Any]]:
    """Macros matching this TV; user files (loaded last) win on name collision."""
    shipped = Path(__file__).parent / "macros"
    user = Path(hass.config.path(f"{DOMAIN}/macros"))
    macros: dict[str, dict[str, Any]] = {}
    for root in (shipped, user):
        for doc in _load_docs(root):
            if not _matches(doc.get("meta") or {}, source):
                continue
            for name, macro in (doc.get("macros") or {}).items():
                macros[name] = macro
    return macros


async def list_macros(hass: HomeAssistant, source: AmbilightSource) -> list[dict[str, Any]]:
    macros = await hass.async_add_executor_job(_collect, hass, source)
    return [
        {
            "name": name,
            "description": macro.get("description"),
            "args": macro.get("args") or {},
            "verified": bool(macro.get("verified", False)),
        }
        for name, macro in sorted(macros.items())
    ]


def _validate_args(spec: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """Range-check args before a single key is sent — half-run navigation is worse than none."""
    resolved: dict[str, Any] = {}
    for name, rule in (spec or {}).items():
        if name not in args:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="macro_arg_missing",
                translation_placeholders={"name": name},
            )
        value = args[name]
        if rule.get("type") == "int":
            try:
                value = int(value)
            except (TypeError, ValueError) as err:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="macro_arg_not_int",
                    translation_placeholders={"name": name, "value": repr(value)},
                ) from err
            low, high = rule.get("min"), rule.get("max")
            if (low is not None and value < low) or (high is not None and value > high):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="macro_arg_out_of_range",
                    translation_placeholders={
                        "name": name,
                        "low": str(low),
                        "high": str(high),
                        "value": str(value),
                    },
                )
        resolved[name] = value
    return resolved


def _resolve(value: Any, args: dict[str, Any]) -> Any:
    if isinstance(value, str) and (m := _TEMPLATE.match(value)):
        return args[m.group(1)]
    if isinstance(value, dict):
        return {k: _resolve(v, args) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, args) for v in value]
    return value


async def run_macro(
    hass: HomeAssistant, source: AmbilightSource, name: str, args: dict[str, Any] | None
) -> dict[str, Any]:
    macros = await hass.async_add_executor_job(_collect, hass, source)
    macro = macros.get(name)
    if macro is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="macro_not_found",
            translation_placeholders={"name": name},
        )
    resolved = _validate_args(macro.get("args") or {}, args or {})
    steps = _resolve(macro.get("steps") or [], resolved)
    result = await remote.send_keys(
        hass, source, steps, anchor=macro.get("anchor") == "home"
    )
    result["macro"] = name
    result["note"] = "Sent — the TV cannot report whether it took effect."
    return result
