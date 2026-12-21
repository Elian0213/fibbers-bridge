"""TouchLane: ordering, hold coalescing, time-boxing and the safety release."""

from __future__ import annotations

import asyncio

import pytest

from custom_components.fibbers_bridge.appletv import touch
from custom_components.fibbers_bridge.appletv.touch import TouchLane


class _FakeTouch:
    """Records phases; `gate` lets a test stall the 'connection' mid-gesture."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int, int]] = []
        self.gate: asyncio.Event | None = None
        self.fail_on: str | None = None

    async def send(self, mode: str, x: int, y: int) -> None:
        if self.gate is not None:
            await self.gate.wait()
        self.calls.append((mode, x, y))
        if mode == self.fail_on:
            raise RuntimeError("companion dropped")


async def test_phases_arrive_in_order() -> None:
    lane, tv = TouchLane(), _FakeTouch()
    await asyncio.gather(
        lane.touch(tv.send, "press", 100, 500),
        lane.touch(tv.send, "hold", 200, 500),
        lane.touch(tv.send, "release", 300, 500),
    )
    assert [c[0] for c in tv.calls] == ["press", "hold", "release"]


async def test_queued_holds_coalesce_to_the_latest_position() -> None:
    lane, tv = TouchLane(), _FakeTouch()
    await lane.touch(tv.send, "press", 0, 500)
    tv.gate = asyncio.Event()
    tasks = [
        asyncio.create_task(lane.touch(tv.send, "hold", x, 500))
        for x in (100, 200, 300, 400)
    ]
    await asyncio.sleep(0)
    tv.gate.set()
    await asyncio.gather(*tasks)
    holds = [c for c in tv.calls if c[0] == "hold"]
    # the first hold was already in flight; the other three collapse into one
    assert holds == [("hold", 100, 500), ("hold", 400, 500)]
    await lane.touch(tv.send, "release", 400, 500)


async def test_failed_hold_releases_the_touch() -> None:
    lane, tv = TouchLane(), _FakeTouch()
    await lane.touch(tv.send, "press", 0, 500)
    tv.fail_on = "hold"
    with pytest.raises(RuntimeError):
        await lane.touch(tv.send, "hold", 250, 500)
    assert tv.calls[-1] == ("release", 250, 500)
    # later holds of the dead gesture must not re-press the surface
    tv.fail_on = None
    await lane.touch(tv.send, "hold", 300, 500)
    assert tv.calls[-1] == ("release", 250, 500)


async def test_stalled_call_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(touch, "CALL_TIMEOUT_S", 0.01)
    lane, tv = TouchLane(), _FakeTouch()
    tv.gate = asyncio.Event()  # never set: the connection hangs
    with pytest.raises(TimeoutError):
        await lane.touch(tv.send, "press", 0, 500)


async def test_quiet_press_is_released_by_the_watchdog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(touch, "STALE_S", 0.01)
    lane, tv = TouchLane(), _FakeTouch()
    await lane.touch(tv.send, "press", 120, 480)
    await asyncio.sleep(0.05)
    assert tv.calls[-1] == ("release", 120, 480)


def _pyatv_swipe_xs(start: float, end: float, duration_ms: int, step_ms: float) -> list[float]:
    """pyatv 0.18 `CompanionAPI.swipe` interpolation, with a fixed send latency."""
    xs, x, now = [], start, 0.0
    while now < duration_ms:
        x = min(max(x + (end - x) * 16 / (duration_ms - now), 0), 1000)
        xs.append(x)
        now += step_ms
    return xs


def test_pyatv_swipe_overshoots_its_end_point() -> None:
    # why the lane builds its own stream: the last hold passes the end, so the
    # release at the end point drags the finger back the other way
    holds = _pyatv_swipe_xs(200, 900, 200, 18.5)
    assert max(holds) > 900


def _holds(tv: _FakeTouch) -> list[tuple[int, int]]:
    return [(x, y) for mode, x, y in tv.calls if mode == "hold"]


@pytest.mark.parametrize(
    ("start", "end", "duration"),
    [
        ((100, 500), (900, 500), 200),
        ((200, 500), (1000, 500), 200),
        ((0, 500), (1000, 500), 500),
        ((900, 500), (100, 500), 200),
        ((500, 100), (500, 900), 200),
        ((400, 800), (1000, 200), 300),
    ],
)
async def test_swipe_stream_stays_between_start_and_end(start, end, duration) -> None:
    lane, tv = TouchLane(), _FakeTouch()
    await lane.swipe(tv.send, *start, *end, duration)
    assert tv.calls[0] == ("press", *start)
    assert tv.calls[-1] == ("release", *end)
    holds = _holds(tv)
    assert holds
    for axis in (0, 1):
        lo, hi = sorted((start[axis], end[axis]))
        values = [h[axis] for h in holds]
        assert all(lo <= v <= hi for v in values)
        step = 1 if end[axis] >= start[axis] else -1
        assert all((b - a) * step >= 0 for a, b in zip(values, values[1:]))
    assert [c[0] for c in tv.calls[1:-1]] == ["hold"] * len(holds)


async def test_swipe_waits_a_step_between_press_and_first_hold() -> None:
    lane = TouchLane()
    loop = asyncio.get_running_loop()
    stamps: list[tuple[str, float]] = []

    async def send(mode: str, x: int, y: int) -> None:
        stamps.append((mode, loop.time()))

    await lane.swipe(send, 100, 500, 900, 500, 200)
    assert stamps[1][0] == "hold"
    assert stamps[1][1] - stamps[0][1] >= touch.STEP_S * 0.9


async def test_swipe_tracks_time_on_a_slow_connection() -> None:
    lane = TouchLane()
    calls: list[tuple[str, int, int]] = []

    async def send(mode: str, x: int, y: int) -> None:
        calls.append((mode, x, y))
        await asyncio.sleep(0.03)  # every call costs ~2 steps

    await lane.swipe(send, 100, 500, 900, 500, 200)
    xs = [x for mode, x, _ in calls if mode == "hold"]
    assert all(100 <= x <= 900 for x in xs)
    assert xs == sorted(xs)
    assert calls[-1] == ("release", 900, 500)


async def test_failed_swipe_releases_and_later_holds_do_not_repress() -> None:
    lane, tv = TouchLane(), _FakeTouch()
    tv.fail_on = "hold"
    with pytest.raises(RuntimeError):
        await lane.swipe(tv.send, 100, 500, 900, 500, 200)
    assert tv.calls[-1][0] == "release"
    tv.fail_on = None
    count = len(tv.calls)
    await lane.touch(tv.send, "hold", 300, 500)
    assert len(tv.calls) == count


async def test_touch_queued_behind_a_swipe_does_not_interleave() -> None:
    lane, tv = TouchLane(), _FakeTouch()
    swipe = asyncio.create_task(lane.swipe(tv.send, 100, 500, 900, 500, 100))
    await asyncio.sleep(0)
    await lane.touch(tv.send, "hold", 50, 50)
    await swipe
    assert tv.calls[-1] == ("release", 900, 500)
    assert ("hold", 50, 50) not in tv.calls


async def test_cancel_stops_a_pending_stale_release(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(touch, "STALE_S", 0.01)
    lane, tv = TouchLane(), _FakeTouch()
    await lane.touch(tv.send, "press", 120, 480)
    lane.cancel()
    await asyncio.sleep(0.05)
    assert tv.calls == [("press", 120, 480)]


async def test_cancel_stops_a_running_stale_release(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(touch, "STALE_S", 0.01)
    lane, tv = TouchLane(), _FakeTouch()
    await lane.touch(tv.send, "press", 120, 480)
    tv.gate = asyncio.Event()  # the release hangs
    await asyncio.sleep(0.03)
    lane.cancel()
    await asyncio.sleep(0)
    assert lane._release_task is None or lane._release_task.cancelled() or lane._release_task.done()
