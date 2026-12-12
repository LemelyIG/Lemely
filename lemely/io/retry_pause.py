"""One pause for every thread that meets the same provider rate limit (owner decision 97).

Parallel marking sends several calls at once, so one 429 reaches all of them together. A provider
that says ``Retry-After: 300`` means the whole account: a call sent sooner is refused again and
only makes the wait longer. :class:`SharedPause` keeps one "not before" time per key (the model),
set by whichever call is refused and read by every call on that key before each attempt, whether
it was refused or not. :func:`sleep_in_slices` is how a thread waits for it: in slices, so the run
can still stop it.

The pause is per client, so a client is the scope of one rate limit it has met; the web process
builds one for all users, because the provider's limit is the account's. It is per model, because
a provider's limits are: a 429 on one model says nothing about another. Nothing is kept past the
process, and an entry only ever moves later, never earlier.

No import from the rest of Lemely but its error types: the module knows nothing about marking.
"""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Final

from lemely.runtime.errors import PauseInterruptedError

if TYPE_CHECKING:
    from collections.abc import Callable

#: A waiting thread confirms its run's claim and looks at the stop flag this often. The claim check
#: is the run's heartbeat (``MARKING_RUN_STALE_AFTER`` measures silence), so a pause of any length
#: is never longer than this between two of them. ``tests/test_marking_run_window.py`` reads it.
PAUSE_CHECK_SECONDS: Final = 10.0


class SharedPause:
    """A "not before" time per key, shared by every thread that uses this object."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._not_before: dict[str, float] = {}

    def hold(self, key: str, seconds: float) -> float:
        """No attempt on ``key`` may start for ``seconds`` from now; returns the time it ends.

        A later end wins, an earlier one is ignored: two calls refused together with different
        hints wait for the longer, and one that was refused sooner never shortens the wait.
        """
        end = time.monotonic() + seconds
        with self._lock:
            held = self._not_before.get(key, 0.0)
            if end > held:
                self._not_before[key] = end
                return end
            return held

    def not_before(self, key: str) -> float:
        """The monotonic time ``key`` is held until; ``0.0`` when it never was."""
        with self._lock:
            return self._not_before.get(key, 0.0)


def sleep_in_slices(
    seconds: float,
    *,
    stop: threading.Event | None,
    check: Callable[[], None] | None,
) -> None:
    """Sleep ``seconds``, looking at ``stop`` and running ``check`` before each slice.

    With neither there is nothing to look at: one plain sleep, as before there was a pause.
    Otherwise the sleep is cut into slices of :data:`PAUSE_CHECK_SECONDS`. ``check`` is the
    paid-call guard (it confirms the run's claim and raises once the run was taken over) and
    ends the wait by raising. ``stop`` is the run's stop flag (a group of the run failed): the wait
    ends with :class:`~lemely.runtime.errors.PauseInterruptedError`, also after the last slice, so
    a thread that slept through it never goes on to send.
    """
    if stop is None and check is None:
        time.sleep(seconds)
        return
    left = seconds
    while left > 0:
        _raise_if_stopped(stop)
        if check is not None:
            check()
        nap = min(left, PAUSE_CHECK_SECONDS)
        time.sleep(nap)
        left -= nap
    _raise_if_stopped(stop)


def _raise_if_stopped(stop: threading.Event | None) -> None:
    if stop is not None and stop.is_set():
        raise PauseInterruptedError("The run stopped while a call waited for the provider")
