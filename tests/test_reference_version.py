"""Every process cache of reference data follows ``reference_version``.

Two :class:`VersionedCache` objects stand for two Cloud Run instances; the clock is fake.
"""

from __future__ import annotations

import threading
from contextlib import nullcontext
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import OperationalError

from lemely.core.schemas import ExamMetadata
from lemely.io import grade_boundaries, paper_timing, reference_version, syllabus_topics
from lemely.io.grade_boundaries import GradeBoundaryStore
from lemely.io.reference_version import VersionedCache
from lemely.runtime.errors import EmptyGradeBoundaryStoreError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def _reset_process_caches() -> Iterator[None]:
    modules = (grade_boundaries, syllabus_topics, paper_timing)
    for module in modules:
        module.invalidate_reference_cache()
    yield
    for module in modules:
        module.invalidate_reference_cache()


def _add_threshold(sm: sessionmaker[Session], *, year: int, mark: int = 20) -> None:
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO component_thresholds (subject_code, session_month, session_year, "
                "paper_number, paper_variant, max_mark, thresholds, verified, source_url) VALUES "
                "('0625', 'may_june', :y, 1, 1, 40, jsonb_build_object('C', cast(:m AS int)), "
                "true, 'https://example.invalid/gt.pdf')"
            ),
            {"y": year, "m": mark},
        )


def _count(session: Session) -> int:
    return int(session.execute(sa.text("SELECT count(*) FROM component_thresholds")).scalar_one())


class _Counted:
    """A loader that counts its calls."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, session: Session) -> int:
        self.calls += 1
        return _count(session)


class _Down:
    """A sessionmaker whose database can be taken down."""

    def __init__(self, sm: sessionmaker[Session]) -> None:
        self._sm = sm
        self.down = False

    def __call__(self) -> Session:
        if self.down:
            raise OperationalError("connect", None, Exception("down"))
        return self._sm()


def test_other_instance_sees_a_publish_after_30s(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    clock = _Clock()
    load = _Counted()
    publisher = VersionedCache(_count, clock=clock)
    other = VersionedCache(load, clock=clock)
    assert other.get(migrated_sessionmaker) == 0
    _add_threshold(migrated_sessionmaker, year=2050)
    publisher.invalidate()
    assert publisher.get(migrated_sessionmaker) == 1
    clock.now += 29
    assert other.get(migrated_sessionmaker) == 0
    clock.now += 1
    assert other.get(migrated_sessionmaker) == 1
    assert load.calls == 2


def test_an_unchanged_version_does_not_reload(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    clock = _Clock()
    load = _Counted()
    cache = VersionedCache(load, clock=clock)
    for _ in range(5):
        cache.get(migrated_sessionmaker)
        clock.now += 31
    assert load.calls == 1


def test_commit_during_load_reloads(migrated_sessionmaker: sessionmaker[Session]) -> None:
    clock = _Clock()
    years = iter(range(2050, 2051))

    def load(session: Session) -> int:
        count = _count(session)
        for year in years:  # a publish commits after this load has read the rows
            _add_threshold(migrated_sessionmaker, year=year)
        return count

    cache = VersionedCache(load, clock=clock)
    assert cache.get(migrated_sessionmaker) == 0
    clock.now += 30
    assert cache.get(migrated_sessionmaker) == 1


def test_a_slow_load_is_checked_30s_after_it_started(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    clock = _Clock()

    def load(session: Session) -> int:
        count = _count(session)
        clock.now += 30
        return count

    cache = VersionedCache(load, clock=clock)
    assert cache.get(migrated_sessionmaker) == 0
    _add_threshold(migrated_sessionmaker, year=2050)
    assert cache.get(migrated_sessionmaker) == 1


def test_invalidate_during_load_is_not_overwritten(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    clock = _Clock()
    values = iter(("stale", "fresh"))

    def load(_session: Session) -> str:
        value = next(values)
        if value == "stale":
            cache.invalidate()
        return value

    cache: VersionedCache[str] = VersionedCache(load, clock=clock)
    cache.get(migrated_sessionmaker)
    assert cache.get(migrated_sessionmaker) == "fresh"
    assert cache.get(migrated_sessionmaker) == "fresh"


def test_a_slower_older_load_does_not_replace_a_newer_one(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    started, release = threading.Event(), threading.Event()
    calls = iter((True, False))

    def load(session: Session) -> int:
        count = _count(session)
        if next(calls):
            started.set()
            assert release.wait(30)
        return count

    cache = VersionedCache(load, clock=_Clock())
    slow = threading.Thread(target=cache.get, args=(migrated_sessionmaker,))
    slow.start()
    assert started.wait(30)
    _add_threshold(migrated_sessionmaker, year=2050)
    assert cache.get(migrated_sessionmaker) == 1
    release.set()
    slow.join(30)
    assert cache.get(migrated_sessionmaker) == 1


def test_only_one_thread_checks_and_the_others_do_not_wait(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """Callers may already hold a pooled connection: they must not queue behind a reload."""
    clock = _Clock()
    started, release = threading.Event(), threading.Event()
    calls: list[int] = []

    def load(session: Session) -> int:
        calls.append(1)
        if len(calls) == 2:
            started.set()
            assert release.wait(30)
        return _count(session)

    cache = VersionedCache(load, clock=clock)
    assert cache.get(migrated_sessionmaker) == 0
    _add_threshold(migrated_sessionmaker, year=2050)
    clock.now += 30
    checker = threading.Thread(target=cache.get, args=(migrated_sessionmaker,))
    checker.start()
    assert started.wait(30)
    assert cache.get(migrated_sessionmaker) == 0
    release.set()
    checker.join(30)
    assert cache.get(migrated_sessionmaker) == 1
    assert len(calls) == 2


def test_version_read_failure_keeps_last_value(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    clock = _Clock()
    load = _Counted()
    database = _Down(migrated_sessionmaker)
    cache = VersionedCache(load, clock=clock)
    assert cache.get(database) == 0
    _add_threshold(migrated_sessionmaker, year=2050)
    database.down = True
    clock.now += 30
    assert cache.get(database) == 0
    database.down = False
    clock.now += 29
    assert cache.get(database) == 0  # tried again at the next check, not on every call
    clock.now += 1
    assert cache.get(database) == 1


def test_version_read_failure_without_a_value_raises(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    database = _Down(migrated_sessionmaker)
    database.down = True
    cache = VersionedCache(_count, clock=_Clock())
    with pytest.raises(OperationalError):
        cache.get(database)
    database.down = False
    assert cache.get(database) == 0


def test_a_failed_reload_of_a_stale_value_raises_until_it_succeeds(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """The loader read the moved rows and rejected them: the old value is not served again."""
    clock = _Clock()
    broken = False

    def load(session: Session) -> int:
        if broken:
            raise ValueError("bad row")
        return _count(session)

    cache = VersionedCache(load, clock=clock)
    assert cache.get(migrated_sessionmaker) == 0
    _add_threshold(migrated_sessionmaker, year=2050)
    broken = True
    clock.now += 30
    for _ in range(2):
        with pytest.raises(ValueError, match="bad row"):
            cache.get(migrated_sessionmaker)
    broken = False
    assert cache.get(migrated_sessionmaker) == 1


def test_a_database_error_during_a_reload_serves_the_last_value(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """Grading writes ``mark_schemes``, so the version moves often; a pool timeout then must not
    fail a paper the model has already marked. The reload is tried again at the next check."""
    clock = _Clock()
    broken = False
    calls = 0

    def load(session: Session) -> int:
        nonlocal calls
        calls += 1
        if broken:
            raise OperationalError("SELECT", None, Exception("pool exhausted"))
        return _count(session)

    cache = VersionedCache(load, clock=clock)
    assert cache.get(migrated_sessionmaker) == 0
    _add_threshold(migrated_sessionmaker, year=2050)
    broken = True
    clock.now += 30
    assert cache.get(migrated_sessionmaker) == 0
    clock.now += 29
    assert cache.get(migrated_sessionmaker) == 0
    assert calls == 2  # not retried on every call
    broken = False
    clock.now += 1
    assert cache.get(migrated_sessionmaker) == 1


def test_a_value_whose_reload_failed_is_dropped(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """After a loader error the stale value is gone, so a database outage cannot bring it back."""
    clock = _Clock()
    broken = False

    def load(session: Session) -> int:
        if broken:
            raise ValueError("bad row")
        return _count(session)

    database = _Down(migrated_sessionmaker)
    cache = VersionedCache(load, clock=clock)
    assert cache.get(database) == 0
    _add_threshold(migrated_sessionmaker, year=2050)
    broken = True
    clock.now += 30
    with pytest.raises(ValueError, match="bad row"):
        cache.get(database)
    database.down = True
    with pytest.raises(OperationalError):
        cache.get(database)


def test_a_missing_version_row_still_loads(migrated_sessionmaker: sessionmaker[Session]) -> None:
    clock = _Clock()
    with migrated_sessionmaker.begin() as s:
        s.execute(sa.text("DELETE FROM reference_version"))
    cache = VersionedCache(_count, clock=clock)
    assert cache.get(migrated_sessionmaker) == 0
    _add_threshold(migrated_sessionmaker, year=2050)  # the trigger puts the row back
    clock.now += 30
    assert cache.get(migrated_sessionmaker) == 1


def test_an_open_session_can_be_the_source(migrated_sessionmaker: sessionmaker[Session]) -> None:
    cache = VersionedCache(_count, clock=_Clock())
    with migrated_sessionmaker() as session:
        assert cache.get(lambda: nullcontext(session)) == 0
        assert session.is_active


# ── The three modules ────────────────────────────────────────────────────────


_PAPER_1 = ExamMetadata(
    subject_code="0625",
    session_month="May/June",
    session_year=2050,
    paper_number=1,
    paper_variant=1,
)


def test_empty_boundaries_still_refuse(
    migrated_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _Clock()
    monkeypatch.setattr(
        grade_boundaries, "_cache", VersionedCache(grade_boundaries._load, clock=clock)
    )
    with pytest.raises(EmptyGradeBoundaryStoreError):
        GradeBoundaryStore(sessionmaker=migrated_sessionmaker)
    _add_threshold(migrated_sessionmaker, year=2050)
    store = GradeBoundaryStore(sessionmaker=migrated_sessionmaker)
    assert store.resolve(_PAPER_1) == ({"C": 50.0}, "exact")
    with migrated_sessionmaker.begin() as s:
        s.execute(sa.text("DELETE FROM component_thresholds"))
    clock.now += 30
    for _ in range(2):  # the last good value is known to be wrong: never served again
        with pytest.raises(EmptyGradeBoundaryStoreError):
            store.resolve(_PAPER_1)


def _write_boundaries(s: Session) -> None:
    s.execute(sa.text("UPDATE component_thresholds SET thresholds = '{\"C\": 30}'"))


def _write_topics(s: Session) -> None:
    s.execute(sa.text("UPDATE subject_topics SET name = 'Renamed' WHERE subject_code = '0625'"))


def _write_timings(s: Session) -> None:
    s.execute(
        sa.text("UPDATE syllabus_papers SET duration_minutes = 7 WHERE subject_code = '0625'")
    )


@pytest.mark.parametrize("module", ["grade_boundaries", "syllabus_topics", "paper_timing"])
def test_script_write_invalidates(
    migrated_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, module: str
) -> None:
    """Another process writes plain SQL and never calls ``invalidate_reference_cache()``."""
    sm = migrated_sessionmaker
    clock = _Clock()
    loader = {
        "grade_boundaries": grade_boundaries,
        "syllabus_topics": syllabus_topics,
        "paper_timing": paper_timing,
    }[module]
    monkeypatch.setattr(loader, "_cache", VersionedCache(loader._load, clock=clock))
    if module == "grade_boundaries":
        _add_threshold(sm, year=2050)
        # One store object, held for the life of the process as the repositories hold it.
        store = GradeBoundaryStore(sessionmaker=sm)

        def read() -> object:
            return store.resolve(_PAPER_1)[0]["C"]

        before, after, write = 50.0, 75.0, _write_boundaries
    elif module == "syllabus_topics":
        monkeypatch.setattr(syllabus_topics, "get_sessionmaker", lambda: sm)

        def read() -> object:
            taxonomy = syllabus_topics.get_taxonomy("0625")
            assert taxonomy is not None
            return taxonomy.topics[0].name == "Renamed"

        before, after, write = False, True, _write_topics
    else:
        monkeypatch.setattr(paper_timing, "get_sessionmaker", lambda: sm)

        def read() -> object:
            return paper_timing.get_paper_timings("0625")[1].duration_minutes == 7

        before, after, write = False, True, _write_timings

    assert read() == before
    with sm.begin() as s:
        write(s)
    clock.now += 29
    assert read() == before
    clock.now += 1
    assert read() == after


@pytest.mark.parametrize("module", ["syllabus_topics", "paper_timing"])
def test_a_callers_session_is_read_but_never_cached(
    migrated_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, module: str
) -> None:
    """The caller's transaction may hold writes it rolls back, and its failures are its own."""
    sm = migrated_sessionmaker
    if module == "syllabus_topics":
        monkeypatch.setattr(syllabus_topics, "get_sessionmaker", lambda: sm)

        def read(session: Session | None) -> bool:
            taxonomy = syllabus_topics.get_taxonomy("0625", session=session)
            assert taxonomy is not None
            return taxonomy.topics[0].name == "Renamed"

        write = _write_topics
    else:
        monkeypatch.setattr(paper_timing, "get_sessionmaker", lambda: sm)

        def read(session: Session | None) -> bool:
            return paper_timing.get_paper_timings("0625", session=session)[1].duration_minutes == 7

        write = _write_timings

    def version_read_that_aborts(session: Session) -> int:
        session.execute(sa.text("SELECT 1/0"))
        raise AssertionError("unreachable")

    with sm() as caller:
        write(caller)
        with monkeypatch.context() as patch:
            patch.setattr(reference_version, "_read_version", version_read_that_aborts)
            assert read(caller) is True
        assert caller.execute(sa.text("SELECT 1")).scalar_one() == 1  # still usable
        caller.rollback()
    assert read(None) is False


def test_invalidate_reference_cache_still_reloads_at_once(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    _add_threshold(sm, year=2050)
    store = GradeBoundaryStore(sessionmaker=sm)
    assert (store.exact_key_count, store.subject_default_count) == (1, 1)
    _add_threshold(sm, year=2051)
    grade_boundaries.invalidate_reference_cache()
    assert store.exact_key_count == 2
