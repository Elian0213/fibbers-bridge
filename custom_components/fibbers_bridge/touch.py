"""Per-device sequencing for Apple TV native touch.

Every websocket message runs in its own task, and nothing used to order them:
overlapping `atv_swipe` calls interleaved their press/hold/release streams, a
stalled Companion connection piled holds up behind it at ~30 Hz, and a failure
mid-gesture left the touch pressed on the Apple TV. A `TouchLane` per device fixes
all three:

- one lock, so phases reach pyatv in arrival order (asyncio.Lock is FIFO, and the
  handlers reach `run` without awaiting anything first, so arrival = acquire order);
- hold coalescing: while a hold is already queued, a newer one only updates the
  coordinates the queued one will send — only the latest finger position matters;
- a timeout on every pyatv call, and a best-effort release when a press/hold
  fails or a pressed touch goes quiet for `STALE_S`.

Swipes are streamed here rather than via pyatv's `touch.swipe`: it sends the first
hold right after the press and overshoots the end on its last step, so the release
drags back (pyatv #2914).

Pure asyncio, no Home Assistant or pyatv imports, so it is unit-testable alone.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging

_LOGGER = logging.getLogger(__name__)

CALL_TIMEOUT_S = 3.0
STALE_S = 5.0
STEP_S = 0.016  # pyatv's TOUCHPAD_DELAY_MS

# send(mode, x, y): perform one touch phase against the live pyatv object.
Sender = Callable[[str, int, int], Awaitable[None]]


class TouchLane:
    """Serialises one Apple TV's touch traffic. See the module docstring."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._hold_queued = False
        self._latest = (500, 500)
        self._pressed = False
        self._watchdog: asyncio.TimerHandle | None = None
        self._release_task: asyncio.Task[None] | None = None

    async def touch(self, send: Sender, mode: str, x: int, y: int) -> None:
        """Apply one press/hold/release phase, in order, coalescing queued holds."""
        self._latest = (x, y)
        if mode == "hold":
            if self._hold_queued:
                return  # the hold already waiting will pick up these coordinates
            self._hold_queued = True
        async with self._lock:
            if mode == "hold":
                self._hold_queued = False
                if not self._pressed:
                    return  # released (or failed) while queued — never re-press
                x, y = self._latest
            try:
                async with asyncio.timeout(CALL_TIMEOUT_S):
                    await send(mode, x, y)
            except Exception:
                if mode == "release":
                    self._set_pressed(False, send)
                else:  # a failed press may still have landed on the TV
                    await self._safety_release(send)
                raise
            self._set_pressed(mode != "release", send)

    async def swipe(
        self, send: Sender, sx: int, sy: int, ex: int, ey: int, duration_ms: int
    ) -> None:
        """Stream press → holds → release along the start-end segment."""
        async with self._lock:
            self._latest = (sx, sy)
            loop = asyncio.get_running_loop()
            try:
                async with asyncio.timeout(duration_ms / 1000 + CALL_TIMEOUT_S):
                    await self._send(send, "press", sx, sy)
                    self._set_pressed(True, send)
                    begin = loop.time()
                    span = duration_ms / 1000
                    while True:
                        await asyncio.sleep(STEP_S)
                        frac = (loop.time() - begin) / span
                        if frac >= 1:
                            break
                        point = _lerp(sx, ex, frac), _lerp(sy, ey, frac)
                        self._latest = point
                        await self._send(send, "hold", *point)
                    self._latest = (ex, ey)
                    await self._send(send, "release", ex, ey)
                    self._set_pressed(False, send)
            except BaseException:
                await self._safety_release(send)
                raise

    async def exclusive(self, call: Callable[[], Awaitable[None]]) -> None:
        """Run one self-contained call (a click, a key press) with the lane held."""
        async with self._lock:
            async with asyncio.timeout(CALL_TIMEOUT_S):
                await call()

    def cancel(self) -> None:
        """Drop the watchdog and any stale release in flight (Home Assistant stop)."""
        self._drop_watchdog()
        if self._release_task is not None:
            self._release_task.cancel()
            self._release_task = None

    def _drop_watchdog(self) -> None:
        if self._watchdog is not None:
            self._watchdog.cancel()
            self._watchdog = None

    @staticmethod
    async def _send(send: Sender, mode: str, x: int, y: int) -> None:
        async with asyncio.timeout(CALL_TIMEOUT_S):
            await send(mode, x, y)

    def _set_pressed(self, pressed: bool, send: Sender) -> None:
        self._pressed = pressed
        self._drop_watchdog()
        if pressed:
            self._watchdog = asyncio.get_running_loop().call_later(
                STALE_S, self._start_stale_release, send
            )

    def _start_stale_release(self, send: Sender) -> None:
        self._watchdog = None
        if self._pressed:
            self._release_task = asyncio.get_running_loop().create_task(
                self._stale_release(send)
            )

    async def _stale_release(self, send: Sender) -> None:
        _LOGGER.debug("Fibbers Bridge: releasing a touch left pressed for %ss", STALE_S)
        try:
            async with self._lock:
                if self._pressed:
                    await self._safety_release(send)
        finally:
            self._release_task = None

    async def _safety_release(self, send: Sender) -> None:
        self._set_pressed(False, send)
        x, y = self._latest
        try:
            async with asyncio.timeout(CALL_TIMEOUT_S):
                await send("release", x, y)
        except Exception:  # noqa: BLE001 - best effort; the original error wins
            _LOGGER.debug("Fibbers Bridge: safety release failed", exc_info=True)


def _lerp(a: int, b: int, frac: float) -> int:
    return round(a + (b - a) * min(max(frac, 0.0), 1.0))


def lane_for(store: dict, device_id: str) -> TouchLane:
    """The device's lane, created on first use under `store["touch_lanes"]`."""
    lanes: dict[str, TouchLane] = store.setdefault("touch_lanes", {})
    lane = lanes.get(device_id)
    if lane is None:
        lane = lanes[device_id] = TouchLane()
    return lane
