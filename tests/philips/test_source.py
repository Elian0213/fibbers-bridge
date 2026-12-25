"""AmbilightSource: settings-structure cache and transport pinning."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.fibbers_bridge.philips import jointspace
from custom_components.fibbers_bridge.philips.ambilight import AmbilightSource
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant


def _source(hass: HomeAssistant, client) -> AmbilightSource:
    with patch(
        "custom_components.fibbers_bridge.philips.ambilight._build_client", return_value=client
    ):
        return AmbilightSource(hass, "e", {CONF_HOST: "192.0.2.50"})


def _client(request) -> MagicMock:
    client = MagicMock()
    client.setTransport = AsyncMock()
    client.session.request = request
    client._url = lambda path: f"https://192.0.2.50:1926/6/{path}"
    return client


def _response(status: int, body: dict | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.content = b"{}" if body is not None else b""
    resp.json = lambda: body
    return resp


async def test_failed_refresh_keeps_the_cached_structure(hass: HomeAssistant) -> None:
    responses = [_response(200, {"node": {"node_id": 1}}), _response(500)]
    source = _source(hass, _client(AsyncMock(side_effect=responses)))
    first = await source.settings_structure()
    assert await source.settings_structure(refresh=True) == first


async def test_unreachable_tv_repins_the_transport(hass: HomeAssistant) -> None:
    request = AsyncMock(side_effect=[OSError("down"), _response(200, {})])
    client = _client(request)
    source = _source(hass, client)
    with pytest.raises(jointspace.JointSpaceError):
        await jointspace.request_json(source, "GET", "system")
    await jointspace.request_json(source, "GET", "system")
    assert client.setTransport.await_count == 2
