"""The reference loaders must hit the database once per process, not per call.

`get_taxonomy` is called once per classified question. A cache miss per call
would turn `question_bank_repo.backfill_topics` from one file parse into one
round trip per row, which is the regression this test exists to prevent.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import event

import lemely.io.paper_timing as paper_timing
import lemely.io.syllabus_topics as syllabus_topics

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker


@pytest.fixture
def queries(
    migrated_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> Iterator[list[str]]:
    """Every statement the engine runs, with ``get_taxonomy`` reading through the cache."""
    monkeypatch.setattr(syllabus_topics, "get_sessionmaker", lambda: migrated_sessionmaker)
    engine = migrated_sessionmaker.kw["bind"]
    seen: list[str] = []

    def count(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    syllabus_topics.invalidate_reference_cache()
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", count)
        syllabus_topics.invalidate_reference_cache()


@contextmanager
def _adds(queries: list[str]) -> Iterator[list[int]]:
    before = len(queries)
    added: list[int] = []
    yield added
    added.append(len(queries) - before)


def test_taxonomy_is_cached_after_the_first_load(queries: list[str]) -> None:
    with _adds(queries) as first:
        taxonomy = syllabus_topics.get_taxonomy("0625")
    assert taxonomy is not None
    assert first[0] > 0
    with _adds(queries) as repeats:
        for _ in range(20):
            syllabus_topics.get_taxonomy("0625")
    assert repeats == [0], "every call after the first must be served from cache"


def test_invalidate_forces_a_reload(queries: list[str]) -> None:
    syllabus_topics.get_taxonomy("0625")
    syllabus_topics.invalidate_reference_cache()
    with _adds(queries) as reload:
        assert syllabus_topics.get_taxonomy("0625") is not None
    assert reload[0] > 0


def test_a_callers_session_never_fills_the_cache(
    migrated_sessionmaker: sessionmaker[Session], queries: list[str]
) -> None:
    with migrated_sessionmaker() as s:
        assert syllabus_topics.get_taxonomy("0625", session=s) is not None
    with _adds(queries) as later:
        assert syllabus_topics.get_taxonomy("0625") is not None
    assert later[0] > 0, "a session= call must not leave a cached value behind"


def test_paper_timings_still_exclude_practicals_by_default(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    paper_timing.invalidate_reference_cache()
    with migrated_sessionmaker() as s:
        assert set(paper_timing.get_paper_timings("0625", session=s)) == {1, 2, 3, 4}
        assert set(paper_timing.get_paper_timings("0625", include_practical=True, session=s)) == {
            1,
            2,
            3,
            4,
            5,
            6,
        }
        assert paper_timing.get_paper_timings("9999", session=s) == {}
