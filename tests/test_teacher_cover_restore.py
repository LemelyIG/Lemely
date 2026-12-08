"""Restoring a deleted paper applies the same cover-link rule as the marking job.

A paper may stay or become ``auto`` for a student only if no other live paper in its batch holds
that student or claims them (a ``weak`` paper left by two covers that read as one student). The
job enforces it in ``record_match``; a restore must too, because in a released batch a wrong
``auto`` link gives one student another student's marked work at once.

Real Postgres (throwaway database), the real repository, job and deletion service.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from lemely.db import deletion_repo as deletion_module
from lemely.db.deletion_repo import TeacherPaperDeletionService
from lemely.db.models.attempts import Attempt
from lemely.db.released_attempt import ReleasedAttemptRetryError
from tests.cover_link_fixtures import repo_for
from tests.marking_fixtures import pg_sessionmaker, seed_teacher_paper  # noqa: F401
from tests.test_teacher_cover_job import (
    AMIRA,
    OMAR,
    FakeExtractor,
    Teaching,
    _batch,
    _link,
    _paper,
    _teaching,
    run_job,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.teacher_paper_repo import TeacherPaperRepository

OMAR_SAAD = "Omar Saad"


def _live_attempts(sm: sessionmaker[Session]) -> list[Attempt]:
    """Every live student copy in this (throwaway) database."""
    with sm() as session:
        return list(session.scalars(select(Attempt).where(Attempt.deleted_at.is_(None))))


def _read_as_omar(
    sm: sessionmaker[Session],
    repo: TeacherPaperRepository,
    w: Teaching,
    monkeypatch: pytest.MonkeyPatch,
    batch: uuid.UUID,
) -> uuid.UUID:
    """A new paper in the batch whose cover reads as Omar, marked by the real job."""
    paper = _paper(sm, w.teacher, batch)
    run_job(sm, repo, paper, monkeypatch, extractor=FakeExtractor(OMAR))
    return paper


def _nobody_holds_a_copy(
    sm: sessionmaker[Session], repo: TeacherPaperRepository, *papers: uuid.UUID
) -> None:
    """No paper points at a student copy, and no student copy is live."""
    assert _live_attempts(sm) == []
    for paper in papers:
        row = repo.get(paper)
        assert row is not None
        assert row.result_attempt_id is None


@pytest.mark.parametrize("released", [False, True])
def test_restoring_an_auto_paper_next_to_two_weak_claims_does_not_link_it(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    released: bool,
) -> None:
    """Three covers read as Omar, so two or more are wrong: the restored one has no better claim."""
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    service = TeacherPaperDeletionService(sm)
    batch = _batch(sm, w.teacher, released=released)
    first = _read_as_omar(sm, repo, w, monkeypatch, batch)
    assert _link(repo, first) == ("auto", w.student[OMAR])
    assert len(_live_attempts(sm)) == (1 if released else 0)
    service.delete(str(w.teacher), str(first))
    second = _read_as_omar(sm, repo, w, monkeypatch, batch)
    third = _read_as_omar(sm, repo, w, monkeypatch, batch)
    assert _link(repo, second) == ("weak", None)
    assert _link(repo, third) == ("weak", None)

    service.restore(str(w.teacher), str(first))

    assert [_link(repo, p) for p in (first, second, third)] == [("weak", None)] * 3
    row = repo.get(first)
    assert row is not None
    candidates = row.link_candidates or []
    assert candidates[0]["studentId"] == str(w.student[OMAR])  # the read is kept for the teacher
    _nobody_holds_a_copy(sm, repo, first, second, third)


@pytest.mark.parametrize("released", [False, True])
def test_restoring_a_weak_claim_next_to_an_auto_holder_demotes_the_holder(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    released: bool,
) -> None:
    """The restored cover and the holder read as one student: neither stays linked."""
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    service = TeacherPaperDeletionService(sm)
    batch = _batch(sm, w.teacher, released=released)
    first = _read_as_omar(sm, repo, w, monkeypatch, batch)
    second = _read_as_omar(sm, repo, w, monkeypatch, batch)
    assert [_link(repo, p) for p in (first, second)] == [("weak", None)] * 2
    service.delete(str(w.teacher), str(first))
    service.delete(str(w.teacher), str(second))
    holder = _read_as_omar(sm, repo, w, monkeypatch, batch)
    assert _link(repo, holder) == ("auto", w.student[OMAR])
    assert len(_live_attempts(sm)) == (1 if released else 0)

    service.restore(str(w.teacher), str(first))

    assert [_link(repo, p) for p in (first, holder)] == [("weak", None)] * 2
    _nobody_holds_a_copy(sm, repo, first, holder)


@pytest.mark.parametrize("scenario", ["auto-paper", "weak-claim"])
def test_the_same_rule_holds_when_the_students_copy_cannot_be_written(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
) -> None:
    """A restore that falls back to no student copy still fixes the links, and keeps no copy."""
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    service = TeacherPaperDeletionService(sm)
    batch = _batch(sm, w.teacher, released=True)
    if scenario == "auto-paper":
        first = _read_as_omar(sm, repo, w, monkeypatch, batch)
        service.delete(str(w.teacher), str(first))
        others = [_read_as_omar(sm, repo, w, monkeypatch, batch) for _ in range(2)]
    else:
        first = _read_as_omar(sm, repo, w, monkeypatch, batch)
        second = _read_as_omar(sm, repo, w, monkeypatch, batch)
        service.delete(str(w.teacher), str(first))
        service.delete(str(w.teacher), str(second))
        others = [_read_as_omar(sm, repo, w, monkeypatch, batch)]
        assert _link(repo, others[0]) == ("auto", w.student[OMAR])

    def out_of_tries(*_a: object, **_k: object) -> bool:
        raise ReleasedAttemptRetryError("deadlock")

    monkeypatch.setattr(deletion_module, "sync_keeping_the_marking", out_of_tries)
    service.restore(str(w.teacher), str(first))

    assert [_link(repo, p) for p in (first, *others)] == [("weak", None)] * (1 + len(others))
    assert _live_attempts(sm) == []


def test_restoring_a_weak_claim_leaves_a_confirmed_holder_alone(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The teacher's own choice is never demoted, and keeps its student's copy."""
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    service = TeacherPaperDeletionService(sm)
    batch = _batch(sm, w.teacher, released=True)
    first = _read_as_omar(sm, repo, w, monkeypatch, batch)
    second = _read_as_omar(sm, repo, w, monkeypatch, batch)
    service.delete(str(w.teacher), str(first))
    service.delete(str(w.teacher), str(second))
    chosen = _paper(sm, w.teacher, batch)
    run_job(sm, repo, chosen, monkeypatch, extractor=FakeExtractor(AMIRA))
    repo.set_student(chosen, actor_id=w.teacher, student_id=w.student[OMAR])
    before = repo.get(chosen)
    assert before is not None
    assert len(_live_attempts(sm)) == 1

    service.restore(str(w.teacher), str(first))

    assert _link(repo, first) == ("weak", None)
    assert _link(repo, chosen) == ("confirmed", w.student[OMAR])
    after = repo.get(chosen)
    assert after is not None
    assert after.result_attempt_id == before.result_attempt_id
    assert [a.id for a in _live_attempts(sm)] == [before.result_attempt_id]


def test_restoring_an_auto_paper_next_to_an_unclear_weak_read_keeps_it_linked(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A weak read with a close second candidate is not a second cover of the student."""
    sm = pg_sessionmaker
    w = _teaching(sm, OMAR, OMAR_SAAD)
    repo = repo_for(sm)
    service = TeacherPaperDeletionService(sm)
    batch = _batch(sm, w.teacher, released=True)
    first = _read_as_omar(sm, repo, w, monkeypatch, batch)
    service.delete(str(w.teacher), str(first))
    seed_teacher_paper(
        sm,
        w.teacher,
        batch_id=batch,
        link_state="weak",
        link_candidates=[
            {"studentId": str(w.student[OMAR]), "score": 0.95},
            {"studentId": str(w.student[OMAR_SAAD]), "score": 0.90},
        ],
    )

    service.restore(str(w.teacher), str(first))

    assert _link(repo, first) == ("auto", w.student[OMAR])
    assert len(_live_attempts(sm)) == 1


def test_restoring_an_unclear_weak_read_next_to_an_auto_holder_leaves_the_holder_linked(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same two papers end the same way whichever one comes back last."""
    sm = pg_sessionmaker
    w = _teaching(sm, OMAR, OMAR_SAAD)
    repo = repo_for(sm)
    service = TeacherPaperDeletionService(sm)
    batch = _batch(sm, w.teacher, released=True)
    unclear = seed_teacher_paper(
        sm,
        w.teacher,
        batch_id=batch,
        link_state="weak",
        link_candidates=[
            {"studentId": str(w.student[OMAR]), "score": 0.95},
            {"studentId": str(w.student[OMAR_SAAD]), "score": 0.90},
        ],
    )
    service.delete(str(w.teacher), str(unclear))
    holder = _read_as_omar(sm, repo, w, monkeypatch, batch)
    assert _link(repo, holder) == ("auto", w.student[OMAR])

    service.restore(str(w.teacher), str(unclear))

    assert _link(repo, holder) == ("auto", w.student[OMAR])
    assert _link(repo, unclear)[0] == "weak"
    assert len(_live_attempts(sm)) == 1
