"""``TeacherPaperRepository`` guards of the bulk upload (cover linking, Task 7 fixes).

``create(batch_id=...)`` re-checks the batch under a ``FOR SHARE`` lock: the route's earlier
``get_for_upload`` check is only a courtesy, and a release (or the retention purge) can land
between that check and the insert. These tests reach the repository directly, so they fail when
one of the three in-lock guards is removed (the owner check, the released check, the lock itself).
``recent_groups`` must also survive a paper that vanishes between its two statements.

Real Postgres (throwaway database), the real repositories.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from lemely.db.models.enums import Role
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch
from lemely.db.upload_batch_repo import (
    BatchNotFoundError,
    BatchReleasedError,
    UploadBatchRepository,
)
from tests.cover_link_fixtures import repo_for, seed_world
from tests.marking_fixtures import pg_sessionmaker  # noqa: F401

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.teacher_paper_repo import TeacherPaperRepository


def _create(repo: TeacherPaperRepository, owner: uuid.UUID, batch: uuid.UUID | None) -> uuid.UUID:
    pid = uuid.uuid4()
    return repo.create(
        paper_id=pid,
        uploaded_by=owner,
        storage_path=f"teacher/{owner}/{pid.hex}/scan.pdf",
        scheme_storage_path=None,
        original_filename="scan.pdf",
        content_type="application/pdf",
        byte_size=4,
        batch_id=batch,
    )


def _papers_in(sm: sessionmaker[Session], batch: uuid.UUID) -> int:
    with sm() as session:
        return int(
            session.scalar(
                sa.select(sa.func.count(TeacherPaper.id)).where(TeacherPaper.batch_id == batch)
            )
            or 0
        )


def _engine(sm: sessionmaker[Session]) -> Engine:
    engine = sm.kw["bind"]
    assert isinstance(engine, sa.engine.Engine)
    return engine


# -- the guards of create(batch_id=...) -----------------------------------------------------------


def test_create_adds_a_paper_to_the_uploaders_open_batch(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = UploadBatchRepository(sm).create(uploaded_by=w.t1, scheme_storage_path=None)

    _create(repo_for(sm), w.t1, batch)

    assert _papers_in(sm, batch) == 1


def test_create_refuses_a_released_batch_and_inserts_nothing(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    batches = UploadBatchRepository(sm)
    batch = batches.create(uploaded_by=w.t1, scheme_storage_path=None)
    batches.release(batch, actor_id=w.t1)

    with pytest.raises(BatchReleasedError):
        _create(repo_for(sm), w.t1, batch)

    assert _papers_in(sm, batch) == 0


def test_create_refuses_a_batch_that_is_not_the_uploaders_or_does_not_exist(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = UploadBatchRepository(sm).create(uploaded_by=w.t1, scheme_storage_path=None)
    repo = repo_for(sm)

    for intruder in (w.t2, w.a1, w.t3):  # a colleague, the school admin, another school
        with pytest.raises(BatchNotFoundError):
            _create(repo, intruder, batch)
    with pytest.raises(BatchNotFoundError):
        _create(repo, w.t1, uuid.uuid4())

    assert _papers_in(sm, batch) == 0


def test_a_release_cannot_land_between_the_batch_check_and_the_insert(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """``FOR SHARE`` keeps a release out until the paper is in, so none joins a released batch.

    The hook runs inside ``create``'s own flush, after it read the batch (open) and before its
    INSERT, on another connection that gives up waiting after 300 ms. Without the lock the
    release goes through at that point and the paper lands in a batch that is already released.
    """
    sm = pg_sessionmaker
    w = seed_world(sm)
    batches = UploadBatchRepository(sm)
    batch = batches.create(uploaded_by=w.t1, scheme_storage_path=None)
    outcome: list[str] = []

    def release_meanwhile(*_args: object) -> None:
        try:
            with sm.begin() as other:
                other.execute(sa.text("SET LOCAL lock_timeout = '300ms'"))
                other.execute(
                    sa.update(TeacherUploadBatch)
                    .where(TeacherUploadBatch.id == batch)
                    .values(released_at=datetime.now(UTC), released_by=w.t1)
                )
        except OperationalError:
            outcome.append("blocked")  # create holds the batch row until its paper is in
        else:
            outcome.append("released")

    event.listen(TeacherPaper, "before_insert", release_meanwhile)
    try:
        _create(repo_for(sm), w.t1, batch)
    finally:
        event.remove(TeacherPaper, "before_insert", release_meanwhile)

    assert outcome == ["blocked"]
    assert _papers_in(sm, batch) == 1
    view = batches.get_visible(batch, w.t1, Role.teacher)
    assert view is not None
    assert view.released_at is None  # the release that was refused the lock did not happen

    # Once the paper is in, the release goes through, and the next upload is refused.
    assert batches.release(batch, actor_id=w.t1).released_at is not None
    with pytest.raises(BatchReleasedError):
        _create(repo_for(sm), w.t1, batch)


# -- recent_groups under a concurrent delete -------------------------------------------------------


def test_recent_groups_skips_a_group_whose_paper_vanishes_between_its_two_statements(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """A paper hard-deleted (a purge pass) after the group list was read must not raise."""
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    kept_batch = UploadBatchRepository(sm).create(uploaded_by=w.t1, scheme_storage_path=None)
    kept = _create(repo, w.t1, kept_batch)
    gone_batch = UploadBatchRepository(sm).create(uploaded_by=w.t1, scheme_storage_path=None)
    gone = _create(repo, w.t1, gone_batch)
    armed = [False]
    fired: list[str] = []
    engine = _engine(sm)

    def vanish(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        lowered = statement.lower()
        if "group by" in lowered:
            armed[0] = True  # the group list is being read
        elif armed[0] and lowered.lstrip().startswith("select teacher_papers."):
            armed[0] = False  # the papers of those groups are about to be read
            with sm.begin() as other:
                other.execute(sa.delete(TeacherPaper).where(TeacherPaper.id == gone))
            fired.append("deleted")

    event.listen(engine, "before_cursor_execute", vanish)
    try:
        groups = repo.recent_groups(viewer_id=w.t1, viewer_role=Role.teacher, limit=10)
    finally:
        event.remove(engine, "before_cursor_execute", vanish)

    assert fired == ["deleted"]  # the race was really exercised
    assert [g.batch_id for g in groups] == [kept_batch]
    assert [p.id for p in groups[0].papers] == [kept]
