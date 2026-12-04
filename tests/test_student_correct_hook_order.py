"""Where the parents' email hook sits in ``POST /student/correct``, and what that order buys.

The marking run is a bus worker thread: a frame published to the bus reaches the student at once,
and whatever runs after it waits behind the frame only for the closing ``[DONE]``. The parents'
email hook takes per-parent advisory locks (a school-wide announcement fan-out can hold them), so
it must run **after** the ``complete`` frame is published, or a slow fan-out holds the student's
result. It must also be handed the upload and the stored attempt, not one id for both.

Two kinds of test, and what each proves:

* The two ``ast`` tests read ``student.py`` and check **placement and arguments only**: the call
  sits after the ``complete`` publish and is given the upload and the stored attempt. They do not
  show what the route does at run time.
* The stream tests run the real ``bus_event_stream`` around a stub ``run`` that mirrors the route's
  tail (publish ``complete``, run the hook, ``publish_done`` in ``finally``). They prove the
  mechanism the order relies on: a slow hook does not hold the ``complete`` frame, and a client that
  disconnects right after it does not stop the hook. They are not a route-level proof.

The end-to-end wiring lives in ``tests/test_student_correct.py`` and needs a migrated database; this
file needs none, so it runs anywhere.
"""

from __future__ import annotations

import ast
import asyncio
import threading
import time
from collections.abc import Callable
from pathlib import Path

from lemely.runtime.events import EventType, bus
from lemely.web.sse import bus_event_stream

SOURCE = Path(__file__).resolve().parents[1] / "lemely" / "web" / "routers" / "student.py"
HOOK = "_email_parents_of_marked_paper"


def _run_worker() -> ast.FunctionDef:
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    route = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "student_correct"
    )
    return next(
        node for node in ast.walk(route) if isinstance(node, ast.FunctionDef) and node.name == "run"
    )


def _calls(worker: ast.FunctionDef, callee: str) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(worker)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == callee
    ]


def _complete_frames(worker: ast.FunctionDef) -> list[ast.Call]:
    return [
        call
        for call in _calls(worker, "bus.publish")
        if any(
            keyword.arg == "phase"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value == "complete"
            for keyword in call.keywords
        )
    ]


def _keyword(call: ast.Call, name: str) -> str:
    return next(ast.unparse(keyword.value) for keyword in call.keywords if keyword.arg == name)


def test_the_parents_hook_runs_after_the_complete_frame_is_published() -> None:
    worker = _run_worker()
    hooks = _calls(worker, HOOK)
    frames = _complete_frames(worker)

    assert len(hooks) == 1, "the marking run must call the parents' email hook exactly once"
    assert len(frames) == 1, "the marking run must publish exactly one complete frame"
    assert hooks[0].lineno > frames[0].lineno, (
        "the parents' email hook runs before the complete frame: a slow announcement fan-out "
        "would hold the student's result"
    )


def test_the_parents_hook_is_given_the_upload_and_the_stored_attempt() -> None:
    (hook,) = _calls(_run_worker(), HOOK)

    assert _keyword(hook, "upload_id") == "owned.id"
    assert _keyword(hook, "attempt_id") == "str(attempt_id)"


# ── The mechanism the order relies on ─────────────────────────────────────────

_WAIT = 10.0  # a bound on every wait, so a regression fails instead of hanging
_COMPLETE = '"phase": "complete"'


class _Hook:
    """A stand-in for the parents' email hook that blocks until released."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.calls = 0

    def __call__(self) -> None:
        self.calls += 1
        self.started.set()
        self.release.wait(_WAIT)
        self.finished.set()


def _route_tail(hook: Callable[[], None], *, hook_first: bool = False) -> Callable[[], None]:
    """A ``run`` shaped like the route's: ``complete`` frame, hook, ``publish_done`` last."""

    def run() -> None:
        try:
            if hook_first:
                hook()
            bus.publish(EventType.MARKING_PROGRESS, paper_id="p", phase="complete")
            if not hook_first:
                hook()
        finally:
            bus.publish_done()

    return run


def test_a_slow_hook_does_not_hold_the_complete_frame() -> None:
    hook = _Hook()

    async def scenario() -> list[str]:
        stream = bus_event_stream(_route_tail(hook), poll_seconds=0.02, run_id="hook-slow")
        first = await asyncio.wait_for(anext(stream), _WAIT)
        assert hook.started.is_set() or await asyncio.to_thread(hook.started.wait, _WAIT)
        assert not hook.finished.is_set(), "the frame only arrived once the hook was done"
        hook.release.set()
        rest = [frame async for frame in stream]
        return [first, *rest]

    frames = asyncio.run(asyncio.wait_for(scenario(), _WAIT * 2))

    assert _COMPLETE in frames[0]
    assert frames[-1] == "data: [DONE]\n\n"
    assert hook.calls == 1


def test_the_hook_before_the_complete_frame_would_hold_it() -> None:
    """The control: the other order does hold the frame, so the test above can go red."""
    hook = _Hook()

    async def scenario() -> bool:
        stream = bus_event_stream(
            _route_tail(hook, hook_first=True), poll_seconds=0.02, run_id="hook-first"
        )
        try:
            await asyncio.wait_for(anext(stream), 0.3)
        except TimeoutError:
            return True
        finally:
            hook.release.set()
        return False

    assert asyncio.run(asyncio.wait_for(scenario(), _WAIT * 2)), (
        "a frame arrived while the hook was still blocked"
    )


def test_a_client_that_leaves_after_the_complete_frame_does_not_stop_the_hook() -> None:
    hook = _Hook()
    done: list[str] = []

    def run() -> None:
        _route_tail(hook)()
        done.append("publish_done")

    async def scenario() -> str:
        stream = bus_event_stream(run, poll_seconds=0.02, run_id="hook-disconnect")
        first = await asyncio.wait_for(anext(stream), _WAIT)
        assert await asyncio.to_thread(hook.started.wait, _WAIT)
        # The disconnect: the hook is mid-run and nobody is listening any more.
        left = time.monotonic()
        await asyncio.wait_for(stream.aclose(), _WAIT)
        assert time.monotonic() - left < _WAIT / 2, "leaving waited for the slow hook to finish"
        assert not hook.finished.is_set()
        hook.release.set()
        return first

    first = asyncio.run(asyncio.wait_for(scenario(), _WAIT * 2))

    assert _COMPLETE in first
    assert hook.finished.wait(_WAIT), "closing the stream stopped the hook"
    assert hook.calls == 1, "the hook must run exactly once"
    deadline = threading.Event()
    for _ in range(int(_WAIT / 0.02)):
        if done:
            break
        deadline.wait(0.02)
    assert done == ["publish_done"], "the run's own tail did not complete after the disconnect"
