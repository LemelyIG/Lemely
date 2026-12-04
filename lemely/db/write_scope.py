"""One write, either in the caller's transaction or in its own (lane L11)."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker


@contextmanager
def write_scope(maker: sessionmaker[Session], session: Session | None = None) -> Iterator[Session]:
    """Yield ``session`` as is (its owner commits or rolls back), else a new transaction.

    Lets a service method write on its own for one caller and as one step of a larger
    transaction for another, which is how one request changes several preference tables
    atomically: either every table changes or none does.
    """
    if session is not None:
        yield session
        return
    with maker.begin() as own:
        yield own
