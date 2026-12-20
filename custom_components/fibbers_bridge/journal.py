"""Pure probe-journal helpers — markdown export and macro extraction.

Kept free of Home Assistant so the rendering and promotion rules can be tested
without a running instance.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .keyseq import collapse_repeats, with_anchor


def _steps(entry: Mapping[str, Any]) -> list[Any]:
    # probe.fire stores {"keys": [...]}; older entries carry a single command/key
    stimulus = entry.get("stimulus") or {}
    if keys := stimulus.get("keys"):
        return list(keys)
    single = stimulus.get("command") or stimulus.get("key")
    return [single] if single else []


def _plain_keys(step: Any) -> list[str] | None:
    """A step as repeated key names, or None when it can't be collapsed (a select)."""
    if isinstance(step, str):
        return [step]
    if isinstance(step, Mapping) and set(step) <= {"key", "repeat"} and "key" in step:
        return [step["key"]] * max(1, int(step.get("repeat", 1)))
    return None


def macro_steps_from_entries(
    entries: Sequence[Mapping[str, Any]], *, anchor: bool = True
) -> list[Any]:
    """Collapse a run of remote-key entries into macro steps, anchored by default."""
    steps: list[Any] = []
    run: list[str] = []

    def flush() -> None:
        steps.extend(
            {"key": c["key"], "repeat": c["repeat"]} if c["repeat"] > 1 else c["key"]
            for c in collapse_repeats(run)
        )
        run.clear()

    for entry in entries:
        if entry.get("kind") != "remote_key":
            continue
        for step in _steps(entry):
            if (keys := _plain_keys(step)) is not None:
                run.extend(keys)
            else:
                flush()
                steps.append(step)
    flush()
    return with_anchor(steps) if anchor else steps


def _stimulus_text(entry: Mapping[str, Any]) -> str:
    stimulus = entry.get("stimulus") or {}
    if entry.get("kind") == "remote_key":
        keys = stimulus.get("keys") or ([stimulus["command"]] if stimulus.get("command") else [])
        return " ".join(str(k) for k in keys) or "—"
    if entry.get("kind") == "service":
        return f"{stimulus.get('domain', '?')}.{stimulus.get('service', '?')}"
    if entry.get("kind") == "http":
        return f"{stimulus.get('method', 'GET')} {stimulus.get('path', '')}".strip()
    return "—"


def to_markdown(notebook: Mapping[str, Any]) -> str:
    """Render a notebook as a markdown document: device table, then the entries."""
    lines = [f"# {notebook.get('name', 'Probe notebook')}", ""]

    device = notebook.get("device") or {}
    if device:
        lines.append("| | |")
        lines.append("| --- | --- |")
        for key, value in device.items():
            lines.append(f"| {key} | {value} |")
        lines.append("")

    lines.append("| Time | Kind | Stimulus | Outcome | Observation |")
    lines.append("| --- | --- | --- | --- | --- |")
    for entry in notebook.get("entries") or []:
        lines.append(
            "| {ts} | {kind} | {stimulus} | {outcome} | {observation} |".format(
                ts=str(entry.get("ts", "")).replace("|", "\\|"),
                kind=entry.get("kind", ""),
                stimulus=_stimulus_text(entry).replace("|", "\\|"),
                outcome=entry.get("outcome", "") or "",
                observation=str(entry.get("observation") or "").replace("|", "\\|"),
            )
        )
    return "\n".join(lines) + "\n"
