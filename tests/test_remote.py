"""Key sequences to one TV run one at a time."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from homeassistant.core import HomeAssistant

from custom_components.fibbers_bridge import remote


class _Client:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def sendKey(self, key: str) -> None:
        await asyncio.sleep(0.005)
        self.sent.append(key)


def _source(client: _Client, host: str = "192.0.2.20") -> SimpleNamespace:
    async def ensure_transport() -> None:
        pass

    return SimpleNamespace(host=host, name="tv", client=client, ensure_transport=ensure_transport)


async def test_concurrent_sequences_do_not_interleave(hass: HomeAssistant) -> None:
    client = _Client()
    source = _source(client)
    await asyncio.gather(
        remote.send_keys(hass, source, ["A1", "A2", "A3"], delay_ms=0),
        remote.send_keys(hass, source, ["B1", "B2", "B3"], delay_ms=0),
    )
    assert client.sent in (
        ["A1", "A2", "A3", "B1", "B2", "B3"],
        ["B1", "B2", "B3", "A1", "A2", "A3"],
    )


async def test_different_tvs_run_in_parallel(hass: HomeAssistant) -> None:
    a, b = _Client(), _Client()
    b.sent = a.sent  # one shared log
    await asyncio.gather(
        remote.send_keys(hass, _source(a, "192.0.2.21"), ["A1", "A2"], delay_ms=50),
        remote.send_keys(hass, _source(b, "192.0.2.22"), ["B1"], delay_ms=0),
    )
    assert a.sent.index("B1") < a.sent.index("A2")
