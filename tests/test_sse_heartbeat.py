"""bus_event_stream sends SSE comment heartbeats while a run is silent (redesign L6)."""

from __future__ import annotations

import time

import anyio

from lemely.runtime.events import bus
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


def test_headers_disable_buffering() -> None:
    assert SSE_HEADERS["X-Accel-Buffering"] == "no"
    assert "no-transform" in SSE_HEADERS["Cache-Control"]
