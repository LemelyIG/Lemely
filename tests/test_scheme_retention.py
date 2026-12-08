"""Missing-pages retention of private mark schemes (owner decisions of 2026-12-04).

When the drain withdraws work, a private scheme copy (``upload_scheme_versions.scheme``) that no
live work uses any more is kept for thirty days and then erased by a scheduled job. The clock is
``unused_since`` (migration 0078): set when a version loses its last live reference, cleared
again when a rerun reuses it. A rerun reuses a cached scheme only on an exact source-hash match,
and never an erased one.

Every boundary is exercised with an injected ``now`` so "29 days" and "30 days" are exact, not a
race with the wall clock. The database is one throwaway per module, built from ``Base.metadata``.
"""

from __future__ import annotations

import queue
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from lemely.db import scheme_retention as retention
from lemely.db.base import Base
from lemely.db.models import import_all_models
from lemely.db.models.enums import Role
from lemely.db.models.missing_pages import (
    MarkingGeneration,
    ResultPublication,
    UploadSchemeVersion,
)
from tests.ci_gate import require_or_fail_in_ci
from tests.marking_fixtures import seed_upload, seed_user

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

import_all_models()

#: The moment a version stopped being used, in every test that needs one.
SINCE = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
#: When a test copy was stored unless the test says otherwise: long before any ``now`` it uses.
CREATED = SINCE - timedelta(days=60)
RETENTION = timedelta(days=30)
NEW_COPY_GRACE = timedelta(days=1)
SCHEME: dict[str, object] = {"questions": [{"id": "q1"}]}
#: The identity a copy is stored with; a reuse must match all of it (I4), not only the hash.
KIND = "corpus"
IDENTITY = "scan+crops+paper"


# --- plumbing -----------------------------------------------------------------


@pytest.fixture(scope="module")
def sm() -> Iterator[sessionmaker[Session]]:
    """One throwaway database for the module, built from the ORM."""
    from lemely.runtime.config import DatabaseSettings

    base_url = DatabaseSettings().url
    server_url = make_url(base_url).set(database="postgres")
    reachable = True
    try:
        probe = create_engine(server_url)
        with probe.connect():
            pass
        probe.dispose()
    except OperationalError:
        reachable = False
    require_or_fail_in_ci(reachable, "local Postgres not reachable")
    admin = create_engine(server_url, isolation_level="AUTOCOMMIT")
    dbname = f"lemely_ret_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))
    engine = create_engine(make_url(base_url).set(database=dbname))
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False, future=True)
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture(autouse=True)
def _clean(sm: sessionmaker[Session]) -> None:
    """Empty the feature tables: the job sweeps every version, so tests must not share rows."""
    with sm.begin() as session:
        session.execute(
            sa.text(
                "TRUNCATE publish_receipts, result_publications, marking_generations, "
                "upload_scheme_versions, feature_switches"
            )
        )


def _upload(sm: sessionmaker[Session]) -> uuid.UUID:
    return seed_upload(sm, seed_user(sm, Role.student))


def _version(
    sm: sessionmaker[Session],
    upload: uuid.UUID,
    *,
    number: int = 1,
    source_revision: str = "rev-1",
    source_kind: str = KIND,
    input_identity: str = IDENTITY,
    unused_since: datetime | None = SINCE,
    scheme: dict[str, object] | None = SCHEME,
    retired_at: datetime | None = None,
    created_at: datetime = CREATED,
) -> uuid.UUID:
    with sm.begin() as session:
        row = UploadSchemeVersion(
            upload_id=upload,
            version=number,
            source_kind=source_kind,
            source_revision=source_revision,
            input_identity=input_identity,
            scheme_sha256="a" * 64,
            # ``None`` is a real SQL NULL (an erased copy), not the JSON value ``null``.
            scheme=sa.null() if scheme is None else scheme,
            retired_at=retired_at,
            unused_since=unused_since,
            created_at=created_at,
        )
        session.add(row)
        session.flush()
        return row.id


def _generation(
    sm: sessionmaker[Session],
    upload: uuid.UUID,
    version: uuid.UUID,
    *,
    state: str,
    number: int = 1,
) -> uuid.UUID:
    """A valid partial generation of ``upload`` in ``state`` that points at ``version``."""
    now = datetime.now(UTC)
    values: dict[str, Any] = {
        "upload_id": upload,
        "run_attempt": 0,
        "generation": number,
        "lane": "main",
        "scope": "partial",
        "state": state,
        "claim_identity": "photos+paper",
        "consent_at": now,
        "main_epoch": 0,
        "mcq_epoch": 0,
        "lease_expires_at": now + timedelta(minutes=15),
        "format": "theory",
        "scheme_version_id": version,
    }
    if state in ("draft", "current", "replaced"):
        values.update(
            lease_token=uuid.uuid4(),
            lease_acquired_at=now,
            completeness_basis="known_missing",
            evidence_version="ev-1",
            report={"total": 40},
            report_sha256="b" * 64,
            input_revision="rev",
            resolved_inputs={"pages": 3},
            scope_snapshot={"missing": ["q4"]},
            awarded_marks=24,
            supplied_marks=40,
        )
    with sm.begin() as session:
        row = MarkingGeneration(**values)
        session.add(row)
        session.flush()
        return row.id


def _publication(
    sm: sessionmaker[Session],
    generation: uuid.UUID,
    upload: uuid.UUID,
    *,
    reason: str | None = None,
) -> None:
    """A publication of ``generation``: live unless it names a retire reason."""
    with sm.begin() as session:
        owner = session.execute(
            sa.text("SELECT user_id FROM uploads WHERE id = :u"), {"u": upload}
        ).scalar_one()
        session.add(
            ResultPublication(
                generation_id=generation,
                lane="main",
                scope="partial",
                upload_id=upload,
                kind="partial",
                student_id=owner,
                authority="owner_consent",
                approved_by=owner,
                idempotency_key=uuid.uuid4().hex,
                request_digest="d",
                retired_at=datetime.now(UTC) if reason else None,
                retire_reason=reason,
            )
        )


def _find(
    session: Session,
    upload: uuid.UUID,
    source_revision: str,
    *,
    source_kind: str = KIND,
    input_identity: str = IDENTITY,
) -> UploadSchemeVersion | None:
    """A reuse lookup that presents the stored identity unless a test changes one part of it."""
    return retention.find_reusable_scheme(
        session,
        upload,
        source_revision,
        source_kind=source_kind,
        input_identity=input_identity,
    )


def _row(sm: sessionmaker[Session], version: uuid.UUID) -> UploadSchemeVersion:
    with sm() as session:
        return session.execute(
            sa.select(UploadSchemeVersion).where(UploadSchemeVersion.id == version)
        ).scalar_one()


def _erase(sm: sessionmaker[Session], *, now: datetime, **kw: Any) -> int:
    """One run of the job in its own transaction, as the sweeper makes it."""
    with sm.begin() as session:
        return retention.erase_unused_schemes(session, now=now, **kw)


def _is_erased(row: UploadSchemeVersion) -> bool:
    return row.scheme is None and row.retired_at is not None


# --- the thirty days ----------------------------------------------------------


def test_the_retention_is_thirty_days() -> None:
    assert retention.RETENTION == RETENTION


@pytest.mark.parametrize(
    "age", [timedelta(0), timedelta(days=1), timedelta(days=29), RETENTION - timedelta(seconds=1)]
)
def test_a_scheme_unused_for_less_than_thirty_days_is_kept(
    sm: sessionmaker[Session], age: timedelta
) -> None:
    version = _version(sm, _upload(sm), unused_since=SINCE)

    assert _erase(sm, now=SINCE + age) == 0

    row = _row(sm, version)
    assert row.scheme == SCHEME
    assert row.retired_at is None
    assert row.unused_since == SINCE


@pytest.mark.parametrize(
    "age", [RETENTION, RETENTION + timedelta(seconds=1), timedelta(days=31), timedelta(days=400)]
)
def test_a_scheme_unused_for_thirty_days_or_more_is_erased(
    sm: sessionmaker[Session], age: timedelta
) -> None:
    version = _version(sm, _upload(sm), unused_since=SINCE)
    now = SINCE + age

    assert _erase(sm, now=now) == 1

    row = _row(sm, version)
    assert row.scheme is None
    assert row.retired_at == now
    # The row stays: it is the record that a copy existed and the target of ended generations.
    assert row.scheme_sha256 == "a" * 64
    assert row.source_revision == "rev-1"


def test_a_scheme_whose_clock_never_started_is_never_erased(sm: sessionmaker[Session]) -> None:
    """``unused_since`` is the only clock: a version nobody marked unused is not due."""
    version = _version(sm, _upload(sm), unused_since=None)

    assert _erase(sm, now=SINCE + timedelta(days=3650)) == 0

    assert _row(sm, version).scheme == SCHEME


def test_the_job_erases_only_what_is_due_and_leaves_the_rest(sm: sessionmaker[Session]) -> None:
    due = _version(sm, _upload(sm), unused_since=SINCE - timedelta(days=5))
    not_yet = _version(sm, _upload(sm), unused_since=SINCE + timedelta(days=5))
    now = SINCE + RETENTION

    assert _erase(sm, now=now) == 1

    assert _is_erased(_row(sm, due))
    assert _row(sm, not_yet).scheme == SCHEME


def test_a_batch_limit_caps_one_run_and_the_next_run_carries_on(sm: sessionmaker[Session]) -> None:
    versions = [_version(sm, _upload(sm), unused_since=SINCE) for _ in range(3)]
    now = SINCE + RETENTION

    assert _erase(sm, now=now, limit=2) == 2
    assert sum(_is_erased(_row(sm, v)) for v in versions) == 2
    assert _erase(sm, now=now, limit=2) == 1
    assert all(_is_erased(_row(sm, v)) for v in versions)


def test_in_use_rows_do_not_starve_later_due_rows(sm: sessionmaker[Session]) -> None:
    in_use = []
    for _ in range(2):
        upload = _upload(sm)
        version = _version(sm, upload, unused_since=SINCE - timedelta(days=1))
        _generation(sm, upload, version, state="claimed")
        in_use.append(version)
    eligible = _version(sm, _upload(sm), unused_since=SINCE)

    assert _erase(sm, now=SINCE + RETENTION, limit=2) == 1
    assert _is_erased(_row(sm, eligible))
    assert all(_row(sm, version).scheme == SCHEME for version in in_use)


def test_a_limit_below_one_is_refused(sm: sessionmaker[Session]) -> None:
    with pytest.raises(ValueError, match="limit"), sm.begin() as session:
        retention.erase_unused_schemes(session, now=SINCE, limit=0)


# --- anything live keeps a scheme ----------------------------------------------


@pytest.mark.parametrize("state", ["claimed", "draft", "current", "replaced"])
def test_a_scheme_a_live_generation_uses_is_kept_however_old_the_clock(
    sm: sessionmaker[Session], state: str
) -> None:
    upload = _upload(sm)
    version = _version(sm, upload, unused_since=SINCE)
    _generation(sm, upload, version, state=state)

    assert _erase(sm, now=SINCE + timedelta(days=400)) == 0

    assert _row(sm, version).scheme == SCHEME


@pytest.mark.parametrize("reason", [None, "delete"])
def test_a_scheme_behind_a_live_or_restorable_publication_is_kept(
    sm: sessionmaker[Session], reason: str | None
) -> None:
    """A publication not retired, or retired only by a delete (restorable), still stands."""
    upload = _upload(sm)
    version = _version(sm, upload, unused_since=SINCE)
    generation = _generation(sm, upload, version, state="withdrawn")
    _publication(sm, generation, upload, reason=reason)

    assert _erase(sm, now=SINCE + timedelta(days=400)) == 0

    assert _row(sm, version).scheme == SCHEME


@pytest.mark.parametrize("state", ["withdrawn", "superseded", "failed", "held"])
def test_a_scheme_only_ended_work_points_at_is_erased(
    sm: sessionmaker[Session], state: str
) -> None:
    upload = _upload(sm)
    version = _version(sm, upload, unused_since=SINCE)
    generation = _generation(sm, upload, version, state=state)
    _publication(sm, generation, upload, reason="shutdown")

    assert _erase(sm, now=SINCE + RETENTION) == 1

    assert _is_erased(_row(sm, version))
    # The ended generation still points at its (now empty) copy and is untouched.
    with sm() as session:
        assert (
            session.execute(
                sa.select(MarkingGeneration.scheme_version_id).where(
                    MarkingGeneration.id == generation
                )
            ).scalar_one()
            == version
        )


def test_one_live_generation_among_ended_ones_keeps_the_shared_scheme(
    sm: sessionmaker[Session],
) -> None:
    upload = _upload(sm)
    version = _version(sm, upload, unused_since=SINCE)
    _generation(sm, upload, version, state="withdrawn", number=1)
    _generation(sm, upload, version, state="current", number=2)

    assert _erase(sm, now=SINCE + RETENTION) == 0

    assert _row(sm, version).scheme == SCHEME


@pytest.mark.parametrize("via", ["generation", "publication"])
def test_the_erase_checks_use_again_once_it_holds_the_rows(
    sm: sessionmaker[Session], via: str
) -> None:
    """A reference that commits between the erase's two statements keeps the copy.
    The foreign key's KEY SHARE does not conflict with the lock step one holds, so the second
    statement must look at the references again: a copy whose clock is due, or was started wrongly,
    is never erased while something live uses it.
    """
    upload = _upload(sm)
    version = _version(sm, upload, unused_since=SINCE)
    params: dict[str, object] = {"now": SINCE + RETENTION, "age": RETENTION}
    with sm() as session:
        held = session.execute(retention._LOCK_DUE, {**params, "limit": 10})
        ids = held.scalars().all()
        assert ids == [version]
        # Committed from another connection while this one holds the row.
        if via == "generation":
            _generation(sm, upload, version, state="current")
        else:
            generation = _generation(sm, upload, version, state="withdrawn")
            _publication(sm, generation, upload)
        erased = session.execute(retention._ERASE, {**params, "ids": ids})
        assert erased.all() == []
        session.rollback()
    assert _row(sm, version).scheme == SCHEME
    assert _row(sm, version).retired_at is None


# --- idempotence ---------------------------------------------------------------


def test_running_the_job_twice_changes_nothing_the_second_time(sm: sessionmaker[Session]) -> None:
    version = _version(sm, _upload(sm), unused_since=SINCE)
    now = SINCE + RETENTION

    assert _erase(sm, now=now) == 1
    first = _row(sm, version)
    assert _erase(sm, now=now + timedelta(days=1)) == 0
    second = _row(sm, version)

    assert _is_erased(second)
    assert (second.scheme, second.retired_at, second.unused_since) == (
        first.scheme,
        first.retired_at,
        first.unused_since,
    )


def test_an_already_retired_version_keeps_its_retirement_time(sm: sessionmaker[Session]) -> None:
    """``retired_at`` is ``COALESCE``d: an earlier retirement is never moved."""
    retired = SINCE - timedelta(days=2)
    version = _version(sm, _upload(sm), unused_since=SINCE, retired_at=retired)

    assert _erase(sm, now=SINCE + RETENTION) == 1

    row = _row(sm, version)
    assert row.scheme is None
    assert row.retired_at == retired


def test_the_job_never_commits_for_the_caller(sm: sessionmaker[Session]) -> None:
    """It works in the caller's session: a rollback undoes the erase."""
    version = _version(sm, _upload(sm), unused_since=SINCE)
    with sm() as session:
        assert retention.erase_unused_schemes(session, now=SINCE + RETENTION) == 1
        session.rollback()

    assert _row(sm, version).scheme == SCHEME


# --- reuse on an exact hash match ------------------------------------------------


def test_a_matching_hash_reuses_the_cached_scheme(sm: sessionmaker[Session]) -> None:
    upload = _upload(sm)
    version = _version(sm, upload, source_revision="abc123", unused_since=None)

    with sm.begin() as session:
        found = _find(session, upload, "abc123")
        assert found is not None
        assert found.id == version
        assert found.scheme == SCHEME


def test_a_different_hash_gives_no_scheme(sm: sessionmaker[Session]) -> None:
    upload = _upload(sm)
    _version(sm, upload, source_revision="abc123")

    with sm.begin() as session:
        assert _find(session, upload, "abc124") is None
        # An exact match: neither a prefix, nor another case, nor padding matches.
        assert _find(session, upload, "abc12") is None
        assert _find(session, upload, "ABC123") is None
        assert _find(session, upload, "abc123 ") is None
        assert _find(session, upload, "") is None


def test_another_uploads_scheme_is_never_reused(sm: sessionmaker[Session]) -> None:
    mine, theirs = _upload(sm), _upload(sm)
    _version(sm, theirs, source_revision="abc123")

    with sm.begin() as session:
        assert _find(session, mine, "abc123") is None


def test_an_erased_scheme_is_never_returned(sm: sessionmaker[Session]) -> None:
    upload = _upload(sm)
    _version(sm, upload, source_revision="abc123", unused_since=SINCE)
    assert _erase(sm, now=SINCE + RETENTION) == 1

    with sm.begin() as session:
        assert _find(session, upload, "abc123") is None


def test_the_newest_unerased_match_wins(sm: sessionmaker[Session]) -> None:
    upload = _upload(sm)
    _version(
        sm,
        upload,
        number=1,
        source_revision="abc123",
        unused_since=None,
        scheme=None,
        retired_at=SINCE,
    )  # erased
    older = _version(
        sm, upload, number=2, source_revision="abc123", unused_since=None, retired_at=SINCE
    )
    newer = _version(sm, upload, number=3, source_revision="abc123", unused_since=None)

    with sm.begin() as session:
        found = _find(session, upload, "abc123")
        assert found is not None
        assert found.id == newer
        assert found.id != older


def test_reuse_needs_the_same_source_kind(sm: sessionmaker[Session]) -> None:
    """The same hash under another kind of source is another scheme (review I4)."""
    upload = _upload(sm)
    version = _version(sm, upload, source_revision="abc123", source_kind="model_parse")
    with sm.begin() as session:
        assert _find(session, upload, "abc123", source_kind="corpus") is None
        assert _find(session, upload, "abc123", source_kind="sibling_upload") is None
        found = _find(session, upload, "abc123", source_kind="model_parse")
        assert found is not None
        assert found.id == version


def test_reuse_needs_the_same_input_identity(sm: sessionmaker[Session]) -> None:
    """The same hash built from other inputs may be another scheme (review I4)."""
    upload = _upload(sm)
    version = _version(sm, upload, source_revision="abc123", input_identity="scan+crops+paper")
    with sm.begin() as session:
        assert _find(session, upload, "abc123", input_identity="scan+crops+paper2") is None
        assert _find(session, upload, "abc123", input_identity="SCAN+CROPS+PAPER") is None
        assert _find(session, upload, "abc123", input_identity="scan+crops+paper ") is None
        found = _find(session, upload, "abc123", input_identity="scan+crops+paper")
        assert found is not None
        assert found.id == version


def test_an_empty_kind_or_identity_matches_nothing(sm: sessionmaker[Session]) -> None:
    """An empty hash matches nothing; so does an empty kind or identity, even a stored empty one."""
    upload = _upload(sm)
    _version(sm, upload, source_revision="abc123", input_identity="")
    with sm.begin() as session:
        assert _find(session, upload, "abc123", input_identity="") is None
        assert _find(session, upload, "abc123", source_kind="") is None


def test_a_retired_copy_is_never_reused_even_with_its_scheme_still_held(
    sm: sessionmaker[Session],
) -> None:
    """A retired copy was withdrawn from use: only an unretired one is a cache hit (review I4)."""
    upload = _upload(sm)
    retired = _version(sm, upload, number=1, source_revision="abc123", retired_at=SINCE)
    with sm.begin() as session:
        assert _find(session, upload, "abc123") is None
    live = _version(sm, upload, number=2, source_revision="abc123", unused_since=None)
    with sm.begin() as session:
        found = _find(session, upload, "abc123")
        assert found is not None
        assert found.id == live
        assert found.id != retired


def test_reusing_a_scheme_clears_its_clock(sm: sessionmaker[Session]) -> None:
    upload = _upload(sm)
    version = _version(sm, upload, source_revision="abc123", unused_since=SINCE)

    with sm.begin() as session:
        assert _find(session, upload, "abc123") is not None

    assert _row(sm, version).unused_since is None
    # With its clock cleared the job leaves it alone however much time passes.
    assert _erase(sm, now=SINCE + timedelta(days=400)) == 0
    assert _row(sm, version).scheme == SCHEME


def test_reuse_clears_a_clock_started_after_the_session_loaded_the_row(
    sm: sessionmaker[Session],
) -> None:
    """A session already holding the row must see a clock another transaction started since.

    Without ``populate_existing`` the stale in-memory ``unused_since`` (None) survives the query,
    the reuse sees nothing to clear, and the job later erases the copy a new generation points at.
    """
    upload = _upload(sm)
    version = _version(sm, upload, source_revision="abc123", unused_since=None)

    with sm.begin() as session:
        held = session.get(UploadSchemeVersion, version)
        assert held is not None
        assert held.unused_since is None
        with sm.begin() as other:
            assert retention.mark_unused(other, [version]) == 1
        found = _find(session, upload, "abc123")
        assert found is held
        assert held.unused_since is None

    assert _row(sm, version).unused_since is None
    assert _erase(sm, now=datetime.now(UTC) + RETENTION + timedelta(days=1)) == 0
    assert _row(sm, version).scheme == SCHEME


def test_a_reuse_that_rolls_back_leaves_the_clock_running(sm: sessionmaker[Session]) -> None:
    upload = _upload(sm)
    version = _version(sm, upload, source_revision="abc123", unused_since=SINCE)

    with sm() as session:
        assert _find(session, upload, "abc123") is not None
        session.rollback()

    assert _row(sm, version).unused_since == SINCE
    assert _erase(sm, now=SINCE + RETENTION) == 1


def test_the_job_skips_a_scheme_a_reuse_holds_and_takes_it_later(
    sm: sessionmaker[Session],
) -> None:
    """A reuse in flight holds the version row: the job neither waits for it nor erases it."""
    upload = _upload(sm)
    version = _version(sm, upload, source_revision="abc123", unused_since=SINCE)
    now = SINCE + RETENTION

    with sm() as reuse:
        assert _find(reuse, upload, "abc123") is not None
        assert _erase(sm, now=now) == 0  # does not block, erases nothing
        assert _row(sm, version).scheme == SCHEME
        reuse.commit()  # the reuse wins: the clock is cleared

    assert _erase(sm, now=now) == 0
    assert _row(sm, version).scheme == SCHEME


def test_reuse_waiting_for_erase_returns_no_scheme(sm: sessionmaker[Session]) -> None:
    upload = _upload(sm)
    version = _version(sm, upload, source_revision="abc123", unused_since=SINCE)
    reuse_pid: queue.Queue[int] = queue.Queue()
    # Generous bounds: only a hang or a bug reaches them, never a slow runner. The reuse's own
    # statement timeout outlasts the probe so the probe, not the timeout, decides the outcome.
    probe_bound = 60.0

    def reuse() -> UploadSchemeVersion | None:
        with sm.begin() as session:
            session.execute(sa.text("SET LOCAL statement_timeout = '120s'"))
            reuse_pid.put(session.execute(sa.text("SELECT pg_backend_pid()")).scalar_one())
            return _find(session, upload, "abc123")

    with ThreadPoolExecutor(max_workers=1) as pool:
        with sm.begin() as eraser:
            assert retention.erase_unused_schemes(eraser, now=SINCE + RETENTION) == 1
            eraser_pid = eraser.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
            pending = pool.submit(reuse)
            pid = reuse_pid.get(timeout=probe_bound)
            blocked = False
            deadline = time.monotonic() + probe_bound
            with sm() as observer:
                # The lock probe: ask Postgres who blocks the reuse's backend, so the check
                # waits for the real condition instead of guessing how long a runner needs.
                while time.monotonic() < deadline and not pending.done():
                    blockers = observer.execute(
                        sa.text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}
                    ).scalar_one()
                    if eraser_pid in blockers:
                        blocked = True
                        break
                    time.sleep(0.01)
        result = pending.result(timeout=probe_bound)

    assert blocked, "reuse did not wait for the erase transaction"
    assert result is None
    assert _is_erased(_row(sm, version))


def test_the_job_erases_a_scheme_a_reuse_gave_up_on(sm: sessionmaker[Session]) -> None:
    upload = _upload(sm)
    version = _version(sm, upload, source_revision="abc123", unused_since=SINCE)
    now = SINCE + RETENTION

    with sm() as reuse:
        assert _find(reuse, upload, "abc123") is not None
        assert _erase(sm, now=now) == 0
        reuse.rollback()

    assert _erase(sm, now=now) == 1
    assert _is_erased(_row(sm, version))


# --- the backlog an admin can see -------------------------------------------------


def _backlog(sm: sessionmaker[Session], now: datetime) -> int:
    with sm() as session:
        return retention.erase_backlog(session, now=now)


def test_the_backlog_counts_a_scheme_more_than_a_day_past_due(sm: sessionmaker[Session]) -> None:
    _version(sm, _upload(sm), unused_since=SINCE)

    assert _backlog(sm, SINCE + RETENTION + timedelta(days=1, seconds=1)) == 1


def test_the_backlog_is_zero_while_the_job_is_keeping_up(sm: sessionmaker[Session]) -> None:
    """Due but not yet a day late is a job that has not run in the last instant, not a stall."""
    _version(sm, _upload(sm), unused_since=SINCE)

    assert _backlog(sm, SINCE + RETENTION) == 0
    assert _backlog(sm, SINCE + RETENTION + timedelta(days=1)) == 0


def test_the_backlog_leaves_out_what_is_erased_marked_for_nothing_or_still_used(
    sm: sessionmaker[Session],
) -> None:
    late = SINCE + timedelta(days=400)
    erased = _version(sm, _upload(sm), unused_since=SINCE)
    assert _erase(sm, now=SINCE + RETENTION) == 1
    assert _is_erased(_row(sm, erased))
    _version(sm, _upload(sm), unused_since=None)  # clock never started
    used_upload = _upload(sm)
    used = _version(sm, used_upload, unused_since=SINCE)
    _generation(sm, used_upload, used, state="current")

    assert _backlog(sm, late) == 0


def test_the_backlog_falls_when_the_job_runs(sm: sessionmaker[Session]) -> None:
    for _ in range(2):
        _version(sm, _upload(sm), unused_since=SINCE)
    late = SINCE + RETENTION + timedelta(days=2)

    assert _backlog(sm, late) == 2
    assert _erase(sm, now=late) == 2
    assert _backlog(sm, late) == 0


# --- marking a version unused (what the drain calls) -------------------------------


def _mark(sm: sessionmaker[Session], *versions: uuid.UUID) -> int:
    with sm.begin() as session:
        return retention.mark_unused(session, versions)


def test_a_version_that_lost_its_last_reference_starts_its_clock(
    sm: sessionmaker[Session],
) -> None:
    upload = _upload(sm)
    version = _version(sm, upload, unused_since=None)
    _generation(sm, upload, version, state="withdrawn")
    before = datetime.now(UTC)

    assert _mark(sm, version) == 1

    stamped = _row(sm, version).unused_since
    assert stamped is not None
    assert before <= stamped <= datetime.now(UTC)


def test_a_version_something_live_still_uses_does_not_start_its_clock(
    sm: sessionmaker[Session],
) -> None:
    upload = _upload(sm)
    version = _version(sm, upload, unused_since=None)
    _generation(sm, upload, version, state="withdrawn", number=1)
    _generation(sm, upload, version, state="current", number=2)

    assert _mark(sm, version) == 0

    assert _row(sm, version).unused_since is None


def test_marking_never_moves_a_clock_that_is_already_running(sm: sessionmaker[Session]) -> None:
    version = _version(sm, _upload(sm), unused_since=SINCE)

    assert _mark(sm, version) == 0

    assert _row(sm, version).unused_since == SINCE


def test_an_erased_version_is_never_marked_again(sm: sessionmaker[Session]) -> None:
    version = _version(sm, _upload(sm), unused_since=SINCE)
    assert _erase(sm, now=SINCE + RETENTION) == 1
    with sm.begin() as session:
        session.execute(
            sa.text("UPDATE upload_scheme_versions SET unused_since = NULL WHERE id = :v"),
            {"v": version},
        )

    assert _mark(sm, version) == 0

    assert _row(sm, version).unused_since is None


def test_marking_nothing_is_a_no_op(sm: sessionmaker[Session]) -> None:
    assert _mark(sm) == 0


# --- keeping the clock in step with the references (review m1 and I2) -----------------
def _reconcile(sm: sessionmaker[Session], *, now: datetime, **kw: Any) -> retention.ClockRepairs:
    """One repair pass in its own transaction, as the sweeper makes it."""
    with sm.begin() as session:
        return retention.reconcile_clocks(session, now=now, **kw)


@pytest.mark.parametrize("state", ["claimed", "draft", "current", "replaced"])
def test_a_running_clock_on_a_scheme_a_live_generation_uses_is_cleared(
    sm: sessionmaker[Session], state: str
) -> None:
    """m1: a copy referenced while its clock runs must not keep that clock."""
    upload = _upload(sm)
    version = _version(sm, upload, unused_since=SINCE)
    _generation(sm, upload, version, state=state)
    assert _reconcile(sm, now=SINCE + timedelta(days=1)) == retention.ClockRepairs(1, 0)
    assert _row(sm, version).unused_since is None


@pytest.mark.parametrize("reason", [None, "delete"])
def test_a_running_clock_behind_a_live_or_restorable_publication_is_cleared(
    sm: sessionmaker[Session], reason: str | None
) -> None:
    upload = _upload(sm)
    version = _version(sm, upload, unused_since=SINCE)
    generation = _generation(sm, upload, version, state="withdrawn")
    _publication(sm, generation, upload, reason=reason)
    assert _reconcile(sm, now=SINCE + timedelta(days=1)).cleared == 1
    assert _row(sm, version).unused_since is None


def test_a_copy_that_was_in_use_gets_a_fresh_thirty_days_once_it_is_free_again(
    sm: sessionmaker[Session],
) -> None:
    """The m1 scenario: marked unused on day 0, pointed at again on day 1 by a writer that
    bypassed the reuse, its run drained on day 40. Without the repair the stale day-0 clock
    makes the copy due within a minute; with it, the copy gets thirty days from day 40.
    """
    upload = _upload(sm)
    version = _version(sm, upload, unused_since=SINCE)
    generation = _generation(sm, upload, version, state="current")
    assert _reconcile(sm, now=SINCE + timedelta(days=1)).cleared == 1
    with sm.begin() as session:  # the run ends (here: its row goes) and the ender marks the copy
        session.execute(sa.text("DELETE FROM marking_generations WHERE id = :g"), {"g": generation})
        assert retention.mark_unused(session, [version]) == 1
    freed = datetime.now(UTC)
    assert _erase(sm, now=freed + timedelta(days=29)) == 0
    assert _row(sm, version).scheme == SCHEME
    assert _erase(sm, now=freed + RETENTION + timedelta(minutes=1)) == 1
    assert _is_erased(_row(sm, version))


def test_clearing_leaves_a_running_clock_nothing_uses_and_erased_rows_alone(
    sm: sessionmaker[Session],
) -> None:
    unused = _version(sm, _upload(sm), unused_since=SINCE)
    erased = _version(sm, _upload(sm), unused_since=SINCE, scheme=None, retired_at=SINCE)
    upload = _upload(sm)
    ended_only = _version(sm, upload, unused_since=SINCE)
    _generation(sm, upload, ended_only, state="failed")
    assert _reconcile(sm, now=SINCE + timedelta(days=1)) == retention.ClockRepairs(0, 0)
    assert _row(sm, unused).unused_since == SINCE
    assert _row(sm, ended_only).unused_since == SINCE
    row = _row(sm, erased)
    assert (row.unused_since, row.scheme, row.retired_at) == (SINCE, None, SINCE)


def test_clearing_skips_a_row_another_transaction_holds_and_takes_it_later(
    sm: sessionmaker[Session],
) -> None:
    upload = _upload(sm)
    version = _version(sm, upload, unused_since=SINCE)
    _generation(sm, upload, version, state="current")
    now = SINCE + timedelta(days=1)
    with sm() as holder:
        holder.execute(
            sa.text("SELECT id FROM upload_scheme_versions WHERE id = :v FOR NO KEY UPDATE"),
            {"v": version},
        )
        assert _reconcile(sm, now=now) == retention.ClockRepairs(0, 0)  # does not wait for it
        holder.rollback()
    assert _row(sm, version).unused_since == SINCE
    assert _reconcile(sm, now=now).cleared == 1
    assert _row(sm, version).unused_since is None


def test_clearing_is_bounded_by_the_limit_and_idempotent(sm: sessionmaker[Session]) -> None:
    versions = []
    for _ in range(3):
        upload = _upload(sm)
        version = _version(sm, upload, unused_since=SINCE)
        _generation(sm, upload, version, state="current")
        versions.append(version)
    now = SINCE + timedelta(days=1)
    assert _reconcile(sm, now=now, limit=2).cleared == 2
    assert _reconcile(sm, now=now, limit=2).cleared == 1
    assert _reconcile(sm, now=now, limit=2).cleared == 0
    assert all(_row(sm, v).unused_since is None for v in versions)


def test_a_copy_nothing_uses_and_nobody_clocked_gets_a_clock(sm: sessionmaker[Session]) -> None:
    """I2 safety net: an ender that forgot ``mark_unused`` must not keep a copy forever."""
    version = _version(sm, _upload(sm), unused_since=None)
    assert _reconcile(sm, now=SINCE) == retention.ClockRepairs(0, 1)
    assert _row(sm, version).unused_since == SINCE
    # Started, not erased: the thirty days run from the moment the job noticed.
    assert _erase(sm, now=SINCE + timedelta(days=29)) == 0
    assert _erase(sm, now=SINCE + RETENTION) == 1
    assert _is_erased(_row(sm, version))


def test_the_grace_for_a_new_copy_is_one_day() -> None:
    assert retention.NEW_COPY_GRACE == NEW_COPY_GRACE


def test_a_fresh_unreferenced_copy_gets_no_clock_until_its_grace_has_passed(
    sm: sessionmaker[Session],
) -> None:
    """A copy is unreferenced for a moment between its store and the first reference write; a
    clock started then could erase a copy the next write is about to use.
    """
    now = SINCE
    fresh = _version(sm, _upload(sm), unused_since=None, created_at=now - timedelta(hours=1))
    just_inside = _version(
        sm,
        _upload(sm),
        unused_since=None,
        created_at=now - retention.NEW_COPY_GRACE + timedelta(seconds=1),
    )
    assert _reconcile(sm, now=now) == retention.ClockRepairs(0, 0)
    assert _row(sm, fresh).unused_since is None
    assert _row(sm, just_inside).unused_since is None
    # At exactly the grace it is old enough; the thirty days then run from that pass.
    at_grace = _version(
        sm, _upload(sm), unused_since=None, created_at=now - retention.NEW_COPY_GRACE
    )
    assert _reconcile(sm, now=now) == retention.ClockRepairs(0, 1)
    assert _row(sm, at_grace).unused_since == now
    assert _row(sm, fresh).unused_since is None
    later = now + retention.NEW_COPY_GRACE
    assert _reconcile(sm, now=later) == retention.ClockRepairs(0, 2)
    assert _row(sm, fresh).unused_since == later


def test_a_fresh_copy_does_not_take_a_slot_from_an_older_one(sm: sessionmaker[Session]) -> None:
    now = SINCE
    _version(sm, _upload(sm), unused_since=None, created_at=now - timedelta(minutes=5))
    old = _version(sm, _upload(sm), unused_since=None, created_at=now - timedelta(days=9))
    assert _reconcile(sm, now=now, limit=1) == retention.ClockRepairs(0, 1)
    assert _row(sm, old).unused_since == now


@pytest.mark.parametrize("state", ["withdrawn", "superseded", "failed", "held"])
def test_a_copy_only_ended_work_points_at_gets_a_clock_when_its_ender_forgot(
    sm: sessionmaker[Session], state: str
) -> None:
    upload = _upload(sm)
    version = _version(sm, upload, unused_since=None)
    generation = _generation(sm, upload, version, state=state)
    _publication(sm, generation, upload, reason="shutdown")
    assert _reconcile(sm, now=SINCE).started == 1
    assert _row(sm, version).unused_since == SINCE


def test_starting_leaves_in_use_copies_running_clocks_and_erased_rows_alone(
    sm: sessionmaker[Session],
) -> None:
    upload = _upload(sm)
    in_use = _version(sm, upload, unused_since=None)
    _generation(sm, upload, in_use, state="current")
    running = _version(sm, _upload(sm), unused_since=SINCE - timedelta(days=3))
    erased = _version(sm, _upload(sm), unused_since=None, scheme=None, retired_at=SINCE)
    assert _reconcile(sm, now=SINCE) == retention.ClockRepairs(0, 0)
    assert _row(sm, in_use).unused_since is None
    assert _row(sm, running).unused_since == SINCE - timedelta(days=3)
    assert _row(sm, erased).unused_since is None


def test_starting_skips_a_row_another_transaction_holds_and_takes_it_later(
    sm: sessionmaker[Session],
) -> None:
    """A reuse in flight holds its copy with the clock cleared and the generation unwritten."""
    version = _version(sm, _upload(sm), unused_since=None)
    with sm() as holder:
        holder.execute(
            sa.text("SELECT id FROM upload_scheme_versions WHERE id = :v FOR NO KEY UPDATE"),
            {"v": version},
        )
        assert _reconcile(sm, now=SINCE) == retention.ClockRepairs(0, 0)
        holder.rollback()
    assert _row(sm, version).unused_since is None
    assert _reconcile(sm, now=SINCE).started == 1


def test_starting_is_bounded_by_the_limit_and_idempotent(sm: sessionmaker[Session]) -> None:
    versions = [_version(sm, _upload(sm), unused_since=None) for _ in range(3)]
    assert _reconcile(sm, now=SINCE, limit=2).started == 2
    assert _reconcile(sm, now=SINCE + timedelta(days=1), limit=2).started == 1
    assert _reconcile(sm, now=SINCE + timedelta(days=2), limit=2).started == 0
    stamps = sorted(_row(sm, v).unused_since for v in versions)  # type: ignore[type-var]
    assert stamps == [SINCE, SINCE, SINCE + timedelta(days=1)]


def test_starting_checks_again_once_it_holds_the_rows(sm: sessionmaker[Session]) -> None:
    """A generation that commits between the two statements wins: the foreign key's KEY SHARE
    does not conflict with the lock the repair holds, so the second statement must look again.
    """
    upload = _upload(sm)
    version = _version(sm, upload, unused_since=None)
    with sm() as session:
        held = session.execute(
            retention._LOCK_UNCLOCKED,
            {"now": SINCE, "limit": 10, "grace": retention.NEW_COPY_GRACE},
        )
        ids = held.scalars().all()
        assert ids == [version]
        _generation(sm, upload, version, state="current")  # commits while the row is held
        started = session.execute(retention._START_CLOCKS, {"now": SINCE, "ids": ids})
        assert started.all() == []
        session.rollback()
    assert _row(sm, version).unused_since is None


def test_clearing_checks_again_once_it_holds_the_rows(sm: sessionmaker[Session]) -> None:
    """A reference that ends between the two statements leaves an honest running clock alone."""
    upload = _upload(sm)
    version = _version(sm, upload, unused_since=SINCE)
    generation = _generation(sm, upload, version, state="current")
    with sm() as session:
        held = session.execute(retention._LOCK_STALE_CLOCKS, {"limit": 10})
        ids = held.scalars().all()
        assert ids == [version]
        with sm.begin() as other:
            other.execute(
                sa.text("DELETE FROM marking_generations WHERE id = :g"), {"g": generation}
            )
        cleared = session.execute(retention._CLEAR_CLOCKS, {"ids": ids})
        assert cleared.all() == []
        session.rollback()
    assert _row(sm, version).unused_since == SINCE


def test_a_reuse_in_flight_beats_the_repair_whichever_goes_first(
    sm: sessionmaker[Session],
) -> None:
    """The reuse holds the copy with its clock cleared: the repair must not start one on it."""
    upload = _upload(sm)
    version = _version(sm, upload, source_revision="abc123", unused_since=SINCE)
    with sm() as reuse:
        assert _find(reuse, upload, "abc123") is not None
        assert _reconcile(sm, now=SINCE + timedelta(days=1)) == retention.ClockRepairs(0, 0)
        reuse.commit()
    assert _row(sm, version).unused_since is None


def test_the_repair_never_commits_for_the_caller(sm: sessionmaker[Session]) -> None:
    upload = _upload(sm)
    stale = _version(sm, upload, unused_since=SINCE)
    _generation(sm, upload, stale, state="current")
    unclocked = _version(sm, _upload(sm), unused_since=None)
    with sm() as session:
        assert retention.reconcile_clocks(session, now=SINCE) == retention.ClockRepairs(1, 1)
        session.rollback()
    assert _row(sm, stale).unused_since == SINCE
    assert _row(sm, unclocked).unused_since is None


def test_a_limit_below_one_is_refused_by_the_repair(sm: sessionmaker[Session]) -> None:
    with pytest.raises(ValueError, match="limit"), sm.begin() as session:
        retention.reconcile_clocks(session, now=SINCE, limit=0)
