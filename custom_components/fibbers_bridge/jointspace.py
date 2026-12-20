"""Raw JointSpace calls that bypass ha-philipsjs's feature gating.

Titan OS serves menuitems/ambilight endpoints it doesn't advertise, and the
library returns None for anything unadvertised (and folds every error into None).
We reuse its authenticated session but talk to the TV directly and keep the status.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from homeassistant.exceptions import HomeAssistantError

if TYPE_CHECKING:
    from .ambilight import AmbilightSource

_LOGGER = logging.getLogger(__name__)

# An awake TV answers well under a second; a sleeping one never does.
TIMEOUT = 8.0


class JointSpaceError(HomeAssistantError):
    """A non-2xx JointSpace response, or an unreachable TV (status None)."""

    def __init__(self, status: int | None, path: str, detail: str = "") -> None:
        self.status = status
        self.path = path
        msg = f"{path} -> {status if status is not None else 'unreachable'}"
        super().__init__(f"{msg}: {detail}" if detail else msg)


async def raw_request(
    source: AmbilightSource, method: str, path: str, body: Any | None = None
) -> Any:
    """The TV's response, whatever its status. Raises JointSpaceError if unreachable."""
    client = source.client
    try:
        await source.ensure_transport()
        # the library's URL builder keeps scheme/port/api version in step with pairing
        return await client.session.request(
            method, client._url(path), json=body, timeout=TIMEOUT
        )
    except Exception as err:  # noqa: BLE001 - httpx errors vary by failure mode
        source.drop_transport()
        raise JointSpaceError(None, path, str(err)) from err


async def request_json(
    source: AmbilightSource, method: str, path: str, body: Any | None = None
) -> Any:
    """Call the TV and return parsed JSON (None on empty body). Raises JointSpaceError."""
    resp = await raw_request(source, method, path, body)
    if resp.status_code // 100 != 2:
        raise JointSpaceError(resp.status_code, path)
    if not resp.content:
        return None
    try:
        return resp.json()
    except ValueError:
        return None
