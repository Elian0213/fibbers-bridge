"""Pure probe-journal helpers — markdown export and macro extraction.

Kept free of Home Assistant so the rendering and promotion rules can be tested
without a running instance.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..philips.keyseq import collapse_repeats, with_anchor


def entry_keys(entry: Mapping[str, Any]) -> list[Any]:
    """The keys an entry sent: a remote_key fire, or remote.send_command fired as a service."""
    stimulus = entry.get("stimulus") or {}
    if entry.get("kind") == "remote_key":
        return list(stimulus.get("keys") or [])
    if entry.get("kind") == "service" and (
        stimulus.get("domain"), stimulus.get("service")
    ) == ("remote", "send_command"):
        command = (stimulus.get("data") or {}).get("command")
        return [command] if isinstance(command, str) else list(command or [])
    return []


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
    """Collapse the keys a run of entries sent into macro steps, anchored by default."""
    steps: list[Any] = []
    run: list[str] = []

    def flush() -> None:
        steps.extend(
            {"key": c["key"], "repeat": c["repeat"]} if c["repeat"] > 1 else c["key"]
            for c in collapse_repeats(run)
        )
        run.clear()

    for entry in entries:
        for step in entry_keys(entry):
            if (keys := _plain_keys(step)) is not None:
                run.extend(keys)
            else:
                flush()
                steps.append(step)
    flush()
    return with_anchor(steps) if anchor else steps


def _stimulus_text(entry: Mapping[str, Any]) -> str:
    stimulus = entry.get("stimulus") or {}
    keys = " ".join(str(k) for k in entry_keys(entry))
    if entry.get("kind") == "remote_key":
        return keys or "—"
    if entry.get("kind") == "service":
        return f"{stimulus.get('domain', '?')}.{stimulus.get('service', '?')} {keys}".strip()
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
