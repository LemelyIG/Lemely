"""B8 slice 2: the session-taking claims (design v17 §4.1, "Code that must change").

A feature main claim must commit the record claim and the new generation together, so each
record has a ``claim_run_in(session, ...)`` that the caller's transaction decides. A teacher
paper's ``claim_run`` is that body in a transaction of its own. A student upload's ordinary
``claim_run`` is develop's single token ``UPDATE``; ``upload_repo.claim_run_in`` sends the same
``UPDATE`` and adds the progress attempt a generation pins. These tests prove the promises: the
caller's transaction decides whether the claim lands, and an ordinary caller sends the database
what it did before.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from lemely.db import teacher_paper_repo, upload_repo
from lemely.db.attempt_repo import UploadDeletedError
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.marking import MarkingProgress
from lemely.db.models.missing_pages import MarkingGeneration
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.teacher_paper_repo import TeacherPaperRepository
from lemely.db.upload_repo import StudentUploadRepository
from tests.b8_s2_fixtures import index_of, recorded_sql
from tests.marking_fixtures import (  # noqa: F401
    pg_sessionmaker,
    seed_teacher_paper,
    seed_upload,
    seed_user,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

STALE = timedelta(minutes=20)


def _upload_status(sm: sessionmaker[Session], upload: uuid.UUID) -> UploadStatus:
    with sm() as session:
        return session.execute(select_status(Upload, upload)).scalar_one()


def select_status(model: type[Upload] | type[TeacherPaper], row_id: uuid.UUID) -> sa.Select[tuple]:
    return sa.select(model.status).where(model.id == row_id)


def _progress_attempt(sm: sessionmaker[Session], upload: uuid.UUID) -> int | None:
    with sm() as session:
        return session.execute(
            sa.select(MarkingProgress.attempt).where(MarkingProgress.paper_id == upload)
        ).scalar_one_or_none()


def _claimed_generation(**record: uuid.UUID | int | datetime) -> MarkingGeneration:
    """A valid claimed main generation for a record, the shape a feature claim inserts."""
    return MarkingGeneration(
        generation=1,
        lane="main",
        scope="partial",
        state="claimed",
        claim_identity="photos+paper",
        consent_at=datetime.now(UTC),
        main_epoch=0,
        mcq_epoch=0,
        lease_expires_at=datetime.now(UTC) + timedelta(minutes=15),
        **record,
    )


# --- upload ----------------------------------------------------------------------


def test_upload_claim_run_in_admits_inside_the_callers_transaction(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    upload = seed_upload(sm, seed_user(sm))
    with sm.begin() as session:
        assert upload_repo.claim_run_in(session, upload, stale_after=STALE) == 1
        with sm() as other:  # not committed yet: nobody else sees the claim
            assert other.execute(select_status(Upload, upload)).scalar_one() == UploadStatus.pending
    assert _upload_status(sm, upload) == UploadStatus.processing
    assert _progress_attempt(sm, upload) == 1


def test_upload_claim_run_in_lands_or_rolls_back_with_the_generation_beside_it(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """The point of the split: the record claim and the generation commit together or not at all."""
    sm = pg_sessionmaker
    upload = seed_upload(sm, seed_user(sm))

    class Boom(Exception):
        pass

    with pytest.raises(Boom), sm.begin() as session:
        attempt = upload_repo.claim_run_in(session, upload, stale_after=STALE)
        assert attempt is not None
        session.add(_claimed_generation(upload_id=upload, run_attempt=attempt))
        session.flush()
        raise Boom

    assert _upload_status(sm, upload) == UploadStatus.pending
    assert _progress_attempt(sm, upload) is None
    with sm() as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(MarkingGeneration)) == 0

    with sm.begin() as session:
        attempt = upload_repo.claim_run_in(session, upload, stale_after=STALE)
        assert attempt is not None
        session.add(_claimed_generation(upload_id=upload, run_attempt=attempt))
    assert _upload_status(sm, upload) == UploadStatus.processing
    with sm() as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(MarkingGeneration)) == 1


def test_upload_claim_run_in_keeps_the_refusals(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    owner = seed_user(sm)
    live = seed_upload(sm, owner)
    with sm.begin() as session:
        assert upload_repo.claim_run_in(session, live, stale_after=STALE) == 1
    with sm.begin() as session:  # a live run holds it
        assert upload_repo.claim_run_in(session, live, stale_after=STALE) is None
    with sm.begin() as session:  # past the stale window the run is lost and a retry takes over
        assert upload_repo.claim_run_in(session, live, stale_after=timedelta(0)) == 2
    gone = seed_upload(sm, owner)
    with sm.begin() as session:
        session.execute(sa.update(Upload).where(Upload.id == gone).values(deleted_at=sa.func.now()))
    with pytest.raises(UploadDeletedError), sm.begin() as session:
        upload_repo.claim_run_in(session, gone, stale_after=STALE)


def test_upload_claim_run_in_and_the_ordinary_claim_exclude_each_other(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """The ordinary token claim and the feature claim take the same upload row, one at a time.

    ``claim_run`` is develop's single token ``UPDATE`` and ``claim_run_in`` adds the progress
    attempt, so each is a live run to the other, and the feature claim stamps ``run_started_at``,
    the token every ordinary write of a run (``confirm_run``) is fenced by.
    """
    sm = pg_sessionmaker
    owner = seed_user(sm)
    first, second = seed_upload(sm, owner), seed_upload(sm, owner)
    repo = StudentUploadRepository(sm)
    with sm.begin() as session:
        assert upload_repo.claim_run_in(session, first, stale_after=STALE) == 1
    assert repo.claim_run(first, stale_after=STALE) is None  # the feature's run is live
    assert repo.claim_run(second, stale_after=STALE) is not None
    with sm.begin() as session:
        assert upload_repo.claim_run_in(session, second, stale_after=STALE) is None
    with sm() as session:
        stamp = session.execute(
            sa.select(Upload.run_started_at).where(Upload.id == first)
        ).scalar_one()
    assert stamp is not None
    assert repo.confirm_run(first, stamp) is True


def test_claim_run_in_sends_the_ordinary_claims_update_and_adds_the_progress_attempt(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """An ordinary caller is unchanged: ``claim_run`` is develop's row lock and one token ``UPDATE``.

    ``claim_run_in`` sends that same ``UPDATE`` (the same ``SET`` and ``WHERE``, stamped with the
    moment of admission; it returns the row id, where the ordinary claim returns the token) and
    adds the progress row's lock before it and the progress attempt after it.
    """
    sm = pg_sessionmaker
    owner = seed_user(sm)
    first, second = seed_upload(sm, owner), seed_upload(sm, owner)
    with recorded_sql(sm) as ordinary:
        assert StudentUploadRepository(sm).claim_run(first, stale_after=STALE) is not None
    with recorded_sql(sm) as split, sm.begin() as session:
        assert upload_repo.claim_run_in(session, second, stale_after=STALE) == 1
    # develop's claim reads the clock after the row lock (see ``StudentUploadRepository.claim_run``):
    # a lock, then one UPDATE, and neither touches the progress row.
    assert len(ordinary) == 2
    assert ordinary[0].startswith("select uploads.id") and " for no key update" in ordinary[0]
    assert ordinary[1].startswith("update uploads set")
    assert not any("marking_progress" in s for s in ordinary)
    claim = split[index_of(split, "update uploads set")]
    assert claim.split(" returning ")[0] == ordinary[1].split(" returning ")[0]


def test_claim_run_in_locks_the_progress_row_then_the_upload_then_takes_the_attempt(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """The v17 order of a student claim: progress row, upload row, then the attempt."""
    sm = pg_sessionmaker
    upload = seed_upload(sm, seed_user(sm))
    with recorded_sql(sm) as statements, sm.begin() as session:
        assert upload_repo.claim_run_in(session, upload, stale_after=STALE) == 1
    progress_lock = index_of(statements, "from marking_progress", "for update")
    upload_claim = index_of(statements, "update uploads set")
    attempt = max(i for i, s in enumerate(statements) if "marking_progress" in s)
    assert progress_lock < upload_claim < attempt


# --- teacher paper ---------------------------------------------------------------


def _teacher_repo(sm: sessionmaker[Session], stale: timedelta = timedelta(seconds=900)):
    return TeacherPaperRepository(sm, stale_after=stale)


def test_teacher_claim_run_in_admits_inside_the_callers_transaction(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    paper = seed_teacher_paper(sm, seed_user(sm, Role.teacher))
    with sm.begin() as session:
        assert teacher_paper_repo.claim_run_in(session, paper, stale_after=STALE) is True
        with sm() as other:
            assert (
                other.execute(select_status(TeacherPaper, paper)).scalar_one()
                == UploadStatus.pending
            )
    with sm() as session:
        row = session.get(TeacherPaper, paper)
        assert row is not None
        assert row.status == UploadStatus.processing
        assert row.run_started_at is not None
        assert row.stage == "detect"


def test_teacher_claim_run_in_lands_or_rolls_back_with_the_generation_beside_it(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    paper = seed_teacher_paper(sm, seed_user(sm, Role.teacher))

    class Boom(Exception):
        pass

    with pytest.raises(Boom), sm.begin() as session:
        assert teacher_paper_repo.claim_run_in(session, paper, stale_after=STALE)
        session.add(_claimed_generation(teacher_paper_id=paper, run_stamp=datetime.now(UTC)))
        session.flush()
        raise Boom

    with sm() as session:
        assert session.execute(select_status(TeacherPaper, paper)).scalar_one() == (
            UploadStatus.pending
        )
        assert session.scalar(sa.select(sa.func.count()).select_from(MarkingGeneration)) == 0

    with sm.begin() as session:
        assert teacher_paper_repo.claim_run_in(session, paper, stale_after=STALE)
        session.add(_claimed_generation(teacher_paper_id=paper, run_stamp=datetime.now(UTC)))
    with sm() as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(MarkingGeneration)) == 1
        assert session.execute(select_status(TeacherPaper, paper)).scalar_one() == (
            UploadStatus.processing
        )


def test_teacher_claim_run_in_keeps_the_refusals(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    owner = seed_user(sm, Role.teacher)
    paper = seed_teacher_paper(sm, owner)
    with sm.begin() as session:
        assert teacher_paper_repo.claim_run_in(session, paper, stale_after=STALE) is True
    with sm.begin() as session:  # processing and fresh: refused
        assert teacher_paper_repo.claim_run_in(session, paper, stale_after=STALE) is False
    with sm.begin() as session:  # past the window it is a dead run and reclaimable
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == paper)
            .values(updated_at=datetime.now(UTC) - timedelta(minutes=30))
        )
    with sm.begin() as session:
        assert teacher_paper_repo.claim_run_in(session, paper, stale_after=STALE) is True
    gone = seed_teacher_paper(sm, owner, deleted_at=datetime.now(UTC))
    with sm.begin() as session:
        assert teacher_paper_repo.claim_run_in(session, gone, stale_after=STALE) is False


def test_teacher_claim_run_sends_the_statements_claim_run_in_does(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    owner = seed_user(sm, Role.teacher)
    first, second = seed_teacher_paper(sm, owner), seed_teacher_paper(sm, owner)
    with recorded_sql(sm) as ordinary:
        assert _teacher_repo(sm, STALE).claim_run(first) is True
    with recorded_sql(sm) as split, sm.begin() as session:
        assert teacher_paper_repo.claim_run_in(session, second, stale_after=STALE) is True
    assert ordinary
    assert ordinary == split
