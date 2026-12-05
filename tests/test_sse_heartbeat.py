"""bus_event_stream sends SSE comment heartbeats while a run is silent (redesign L6)."""

from __future__ import annotations

import threading
import time

import anyio
import pytest

from lemely.runtime.events import EventType, bus
from lemely.web import sse
from lemely.web.sse import SSE_DONE_FRAME, SSE_HEADERS, bus_event_stream


def test_heartbeat_while_silent_then_done() -> None:
    def run() -> None:
        time.sleep(0.12)
        bus.publish_done()

    async def collect() -> list[str]:
        return [
            frame
            async for frame in bus_event_stream(
                run, poll_seconds=0.01, heartbeat_seconds=0.03, run_id="hb-test"
            )
        ]

    frames = anyio.run(collect)
    assert ": ping\n\n" in frames
    assert frames[-1] == SSE_DONE_FRAME


def test_no_heartbeat_when_the_run_finishes_inside_the_interval() -> None:
    def run() -> None:
        bus.publish_done()

    async def collect() -> list[str]:
        return [
            frame
            async for frame in bus_event_stream(
                run, poll_seconds=0.01, heartbeat_seconds=60.0, run_id="hb-quick"
            )
        ]

    frames = anyio.run(collect)
    assert frames == [SSE_DONE_FRAME]


def test_hidden_events_do_not_postpone_the_heartbeat(monkeypatch: pytest.MonkeyPatch) -> None:
    """The deadline runs from the last frame the browser got, not the last bus event.

    A run that only publishes server-only events keeps the queue busy while the browser
    receives nothing; the heartbeat must still go out once ``heartbeat_seconds`` of the
    (fake, test-driven) clock have passed since the last frame sent.
    """
    clock = [0.0]
    monkeypatch.setattr(sse, "_monotonic", lambda: clock[0], raising=False)
    ping_seen = threading.Event()
    ping_during_traffic: list[bool] = []

    def run() -> None:
        try:
            # Hidden traffic arrives faster than the poll interval, so the queue is never
            # empty; the loop stops as soon as the browser has been pinged.
            for _ in range(400):
                clock[0] += 0.01
                bus.publish(EventType.BINDING_GATE_RESULT, verdict="held")
                if ping_seen.wait(0.005):
                    break
            ping_during_traffic.append(ping_seen.is_set())
        finally:
            bus.publish_done()

    async def collect() -> list[tuple[str, float]]:
        frames: list[tuple[str, float]] = []
        async for frame in bus_event_stream(
            run, poll_seconds=0.01, heartbeat_seconds=0.03, run_id="hb-hidden"
        ):
            frames.append((frame, clock[0]))
            if frame == ": ping\n\n":
                ping_seen.set()
        return frames

    frames = anyio.run(collect)
    assert ping_during_traffic == [True]
    assert [frame for frame, _ in frames] == [": ping\n\n", SSE_DONE_FRAME]
    # Never early: the first ping waited out the whole interval on the fake clock.
    assert frames[0][1] >= 0.03


def test_headers_disable_buffering() -> None:
    assert SSE_HEADERS["X-Accel-Buffering"] == "no"
    assert "no-transform" in SSE_HEADERS["Cache-Control"]
