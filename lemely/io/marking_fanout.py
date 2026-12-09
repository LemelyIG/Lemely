"""Run a paper's independent marking groups side by side (flow step S1).

``correct_paper`` marks one leaf per model call. Only leaves that share a parent depend on each
other (each is told its earlier siblings' marks), and with ECF substitution on, the leaves of one
top-level question. Every other pair of leaves is independent, so the paper's groups can run
``gemini.marking_concurrency`` at a time while the leaves inside a group keep their order.

Two things make the overlap safe and cheap:

* :class:`CacheWarmGate` lets the first call per prompt prefix finish before any other call with
  that prefix starts. The provider writes a prompt cache entry as the first response arrives, so
  calls sent together would each pay the write instead of reading one entry. The first call goes
  alone, then the rest fan out.
* :func:`run_groups` runs each group in a copied context (the run's cost scope, paid-call guard
  and run id are context variables), stops handing out work once any group has failed, and
  raises that failure once the groups still in flight have finished.

No import from the rest of Lemely: the module knows nothing about marking.
"""

from __future__ import annotations

import contextlib
import contextvars
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Final

from lemely.runtime.errors import PauseInterruptedError, RunStopError

if TYPE_CHECKING:
    from collections.abc import Callable, Hashable, Iterator, Sequence

#: A waiter gives up on a first call that has not finished by now and goes ahead (a stuck first
#: call must not hold the whole paper). A request has its own timeout well inside this.
CACHE_WARM_MAX_WAIT_SECONDS: Final = 300.0


class CacheWarmGate:
    """The first call per key runs alone; later calls with that key wait for it to finish.

    ``key`` names the cached prefix: calls with different prefixes do not wait on each other.
    The first caller is whoever reaches the gate first. It always releases the others when its
    call ends, however it ends, so one failed call never strands the paper.
    """

    def __init__(self, *, max_wait_seconds: float = CACHE_WARM_MAX_WAIT_SECONDS) -> None:
        self._max_wait = max_wait_seconds
        self._lock = threading.Lock()
        self._warmed: dict[Hashable, threading.Event] = {}

    @contextlib.contextmanager
    def around_call(self, key: Hashable) -> Iterator[None]:
        """Wrap one model call: the first per ``key`` runs alone, the rest wait for it."""
        with self._lock:
            event = self._warmed.get(key)
            first = event is None
            if event is None:
                event = self._warmed[key] = threading.Event()
        if not first:
            event.wait(self._max_wait)
            yield
            return
        try:
            yield
        finally:
            event.set()


def run_groups[T](
    groups: Sequence[T],
    work: Callable[[T, threading.Event], None],
    *,
    concurrency: int,
) -> None:
    """Run ``work(group, stop)`` for every group, ``concurrency`` at a time.

    ``stop`` is set as soon as any group raises; ``work`` checks it before starting each unit
    of paid work and returns early. Every group still in flight finishes, then the failure is
    raised: a :class:`~lemely.runtime.errors.RunStopError` in preference to any other (it is the
    whole run's stop signal), otherwise the failure of the group that comes first in ``groups``.
    A wait for the provider's rate limit that ``stop`` cut short
    (:class:`~lemely.runtime.errors.PauseInterruptedError`) only echoes the failure that set it,
    so it is reported only when no group failed for any other reason.

    With ``concurrency`` of 1, or one group, the groups run here and now, in order, on the
    calling thread: no thread is started and ``work`` sees what it saw before there was a pool.
    """
    stop = threading.Event()
    if concurrency <= 1 or len(groups) <= 1:
        for group in groups:
            work(group, stop)
        return

    failures: dict[int, BaseException] = {}

    def guarded(position: int, group: T) -> None:
        try:
            work(group, stop)
        except BaseException as exc:  # re-raised on the caller's thread below
            stop.set()
            failures[position] = exc

    with ThreadPoolExecutor(
        max_workers=min(concurrency, len(groups)), thread_name_prefix="marking"
    ) as pool:
        try:
            for position, group in enumerate(groups):
                pool.submit(contextvars.copy_context().run, guarded, position, group)
        except BaseException:
            # No thread could be started, or the caller was interrupted: the groups already
            # running must not mark on, spend and be thrown away. Set before the pool's exit
            # waits for them.
            stop.set()
            raise

    if failures:
        # A wait cut short by `stop` only echoes the failure that set it: that one is reported.
        causes = {
            p: exc for p, exc in failures.items() if not isinstance(exc, PauseInterruptedError)
        }
        reported = causes or failures
        stops = sorted(p for p, exc in reported.items() if isinstance(exc, RunStopError))
        raise reported[stops[0] if stops else min(reported)]
