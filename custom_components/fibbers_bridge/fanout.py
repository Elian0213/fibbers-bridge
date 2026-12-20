"""Websocket fan-out: senders per topic, where a None topic hears everything."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.core import callback

Sender = Callable[[dict[str, Any]], None]


class Fanout:
    def __init__(self) -> None:
        self._subs: set[tuple[str | None, Sender]] = set()

    def __len__(self) -> int:
        return len(self._subs)

    @callback
    def add(self, topic: str | None, send: Sender) -> Callable[[], None]:
        """Subscribe; returns the unsubscribe callback."""
        item = (topic, send)
        self._subs.add(item)
        return callback(lambda: self._subs.discard(item))

    @callback
    def send(self, topic: str, payload: dict[str, Any]) -> None:
        for item in list(self._subs):
            if item[0] not in (None, topic):
                continue
            try:
                item[1](payload)
            except Exception:  # noqa: BLE001 - a dead connection must not stop the rest
                self._subs.discard(item)
