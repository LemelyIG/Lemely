"""Process caches of reference data that follow ``reference_version``.

Every commit that writes a watched table moves the one ``reference_version``
row (migration 0064's deferred triggers), whoever wrote it: the admin console,
a script, or plain SQL. A cache that remembers which version it loaded can
therefore tell, with one primary-key read, whether another process has changed
the data since. Without it, a boundary corrected on one Cloud Run instance
would keep grading students wrongly on every other one until it restarted.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError

from lemely.db.models.reference_admin import ReferenceVersion

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager

    from sqlalchemy.orm import Session


@dataclass(frozen=True)
class _Entry[T]:
    value: T
    version: int
    checked_at: float


def _read_version(session: Session) -> int:
    version = session.execute(
        sa.select(ReferenceVersion.version).where(ReferenceVersion.id == 1)
    ).scalar_one_or_none()
    # No row means nothing has been counted yet: the trigger inserts it on the next write.
    return 0 if version is None else version


class VersionedCache[T]:
    """One loaded value, checked against ``reference_version`` every ``ttl_seconds``.

    The version is read *before* the load, in the same session, and the value is
    stamped with it. A commit landing while the load runs then leaves the stamp
    behind the table, so the next check reloads; the other order could stamp old
    rows with the new version and never notice.

    While a value is held, one thread checks and the rest are served that value.
    They must not queue: a caller may already hold a pooled connection, and the
    checking thread needs one too. With no value there is nothing to serve, so
    each caller loads for itself.
    """

    def __init__(
        self,
        load: Callable[[Session], T],
        *,
        ttl_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._load = load
        self._ttl = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._entry: _Entry[T] | None = None
        self._generation = 0  # moves on invalidate()
        self._started = 0  # numbers the refreshes in the order they began
        self._settled = 0  # the newest refresh that has stored or dropped a value
        self._checker: object | None = None

    def get(self, sm: Callable[[], AbstractContextManager[Session]]) -> T:
        """The cached value, or a fresh one. ``sm`` is a sessionmaker.

        A database error (``SQLAlchemyError``) while checking or reloading serves
        the value held, whatever the version says, and the next check tries again.

        Raises:
            Exception: whatever the database or the loader raised when no value is
                held, and any non-database error from the loader (such as
                ``EmptyGradeBoundaryStoreError``), which also drops the value held.
        """
        token = object()
        with self._lock:
            entry = self._entry
            now = self._clock()
            if entry is not None:
                if now - entry.checked_at < self._ttl or self._checker is not None:
                    return entry.value
                self._checker = token
            self._started += 1
            ticket, generation = self._started, self._generation
        try:
            return self._refresh(sm, entry, now, ticket, generation)
        finally:
            with self._lock:
                if self._checker is token:
                    self._checker = None

    def invalidate(self) -> None:
        """Drop the value. A load already running will not put an older one back."""
        with self._lock:
            self._generation += 1
            self._entry = None
            self._checker = None

    def _refresh(
        self,
        sm: Callable[[], AbstractContextManager[Session]],
        entry: _Entry[T] | None,
        now: float,
        ticket: int,
        generation: int,
    ) -> T:
        try:
            with sm() as session:
                version = _read_version(session)
                if entry is None or version != entry.version:
                    value = self._load(session)
                else:
                    value = entry.value
        except SQLAlchemyError:
            if entry is None:
                raise
            # The database could not be read (pool timeout, dropped connection), even if the
            # version did move: any watched write moves it, a teacher's mark scheme included, and
            # failing a paper the model has already marked would be worse. The stored version is
            # unchanged, so the next check reloads.
            self._touch(entry, now)
            return entry.value
        except Exception:
            # The rows were read and are wrong (an empty boundary table, say): the old value is
            # not served again.
            if entry is not None:
                with self._lock:
                    if self._entry is entry:
                        self._entry = None
                        self._settled = ticket
            raise
        if entry is not None and version == entry.version:
            self._touch(entry, now)
            return value
        with self._lock:
            if generation == self._generation and ticket > self._settled:
                self._entry = _Entry(value, version, now)
                self._settled = ticket
        return value

    def _touch(self, entry: _Entry[T], now: float) -> None:
        with self._lock:
            if self._entry is entry:
                self._entry = replace(entry, checked_at=now)
