"""What every area's actions share: the handler shape, the service table and the
websocket twin of a service."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from typing import Any, NamedTuple

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import (
    Context,
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.service import async_register_admin_service

from .const import DOMAIN

# (hass, data, context) -> response or None; errors are HomeAssistantError.
Handler = Callable[[HomeAssistant, dict[str, Any], Context], Awaitable[Any]]

NONE, ONLY, OPTIONAL = SupportsResponse.NONE, SupportsResponse.ONLY, SupportsResponse.OPTIONAL


class Service(NamedTuple):
    name: str
    handler: Handler
    schema: Any  # fields, or a vol.Schema
    response: SupportsResponse = NONE
    admin: bool = False


def register_services(hass: HomeAssistant, services: Iterable[Service]) -> None:
    for service in services:

        async def call(data: ServiceCall, handler: Handler = service.handler) -> ServiceResponse:
            return await handler(hass, dict(data.data), data.context)

        schema = (
            service.schema if isinstance(service.schema, vol.Schema) else vol.Schema(service.schema)
        )
        if service.admin:
            async_register_admin_service(
                hass, DOMAIN, service.name, call, schema=schema, supports_response=service.response
            )
        else:
            hass.services.async_register(
                DOMAIN, service.name, call, schema=schema, supports_response=service.response
            )


def ws_twin(name: str, fields: dict[Any, Any], handler: Handler, *, admin: bool = False) -> Any:
    """A websocket command running a service's handler: its result, or fibbers_bridge_error."""

    async def command(
        hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
    ) -> None:
        data = {k: v for k, v in msg.items() if k not in ("id", "type")}
        try:
            result = await handler(hass, data, connection.context(msg))
        except HomeAssistantError as err:
            connection.send_error(msg["id"], "fibbers_bridge_error", str(err))
            return
        connection.send_result(msg["id"], {"ok": True} if result is None else result)

    wrapped = websocket_api.async_response(command)
    if admin:
        wrapped = websocket_api.require_admin(wrapped)
    return websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/{name}", **fields})(
        wrapped
    )
