"""One time limit for a whole release request (:data:`limits.RELEASE_REQUEST_SECONDS`).

A commit takes its deadline when it starts and passes it down: every loop
over rows, chunks, datasets or storage lookups checks it and stops with 503
``busy_retry`` once it has passed, and a transaction gives each statement only
what is left. :func:`now` is the one clock, so tests can move time.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

import sqlalchemy as sa

from lemely.reference_admin.errors import AdminError

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

__all__ = ["Deadline", "now"]


def now() -> float:
    """Monotonic seconds."""
    return time.monotonic()


@dataclass(frozen=True)
class Deadline:
    """A point in :func:`now` time after which the work gives up."""

    at: float

    @classmethod
    def after(cls, seconds: float) -> Deadline:
        return cls(now() + seconds)

    def left(self) -> float:
        return self.at - now()

    def check(self) -> None:
        """503 ``busy_retry`` once the deadline has passed."""
        if self.left() <= 0:
            raise AdminError("busy_retry", 503)

    def bound(self, session: Session) -> None:
        """:meth:`check`, then let the session's next statements run only until the deadline."""
        self.check()
        left_ms = max(1, int(self.left() * 1000))
        session.execute(sa.text(f"SET LOCAL statement_timeout = '{left_ms}ms'"))
