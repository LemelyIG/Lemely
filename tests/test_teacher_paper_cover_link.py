"""Cover linking in TeacherPaperRepository: roster scoping, link writes, uploader-only."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from lemely.core.cover_match import MatchOutcome
from lemely.db.models.attempts import Attempt
from lemely.db.models.enums import AttemptOrigin
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch
from lemely.db.teacher_paper_repo import (
    BatchStudentTakenError,
    ResultsLinkError,
    StudentNotInClassesError,
)
from tests.cover_link_fixtures import repo_for, seed_world
from tests.marking_fixtures import pg_sessionmaker, seed_teacher_paper  # noqa: F401

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


def _batch(sm: sessionmaker[Session], owner: uuid.UUID) -> uuid.UUID:
    bid = uuid.uuid4()
    with sm.begin() as session:
        session.add(TeacherUploadBatch(id=bid, uploaded_by=owner))
    return bid


def _paper(
    sm: sessionmaker[Session], owner: uuid.UUID, batch: uuid.UUID | None = None
) -> uuid.UUID:
    return seed_teacher_paper(sm, owner, batch_id=batch)


def _auto(student: uuid.UUID, score: float = 0.95) -> MatchOutcome:
    return MatchOutcome("auto", student, ((student, score),), score, 0.5)


def test_cover_roster_is_the_uploaders_own_classes(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    w = seed_world(pg_sessionmaker)
    roster = repo_for(pg_sessionmaker).cover_roster(w.t1)
    assert {c.student_id for c in roster} == {w.amira, w.omar, w.yusuf}
    assert {c.display_name for c in roster} == {"Amira Hassan", "Omar Khaled", "Yusuf Ali"}


def test_cover_roster_deduplicates_a_student_in_two_classes(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    from lemely.db.models.orgs import ClassEnrollment, SchoolClass

    sm = pg_sessionmaker
    w = seed_world(sm)
    with sm.begin() as session:
        c4 = session.query(SchoolClass).filter_by(teacher_id=w.t1, name="C4").one()
        session.add(ClassEnrollment(class_id=c4.id, student_id=w.amira))
    roster = repo_for(sm).cover_roster(w.t1)
    assert sorted(c.student_id for c in roster) == sorted([w.amira, w.omar, w.yusuf])


def test_cover_roster_of_a_school_admin_is_not_the_school(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    w = seed_world(pg_sessionmaker)
    assert repo_for(pg_sessionmaker).cover_roster(w.a1) == []


def test_students_taught_by(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    w = seed_world(pg_sessionmaker)
    repo = repo_for(pg_sessionmaker)
    assert repo.students_taught_by(w.t1, {w.amira, w.zainab, w.layla}) == {w.amira}
    assert repo.students_taught_by(w.t1, set()) == set()


@pytest.mark.parametrize("who", ["zainab", "layla", "random"])
def test_set_student_refuses_a_student_outside_the_uploaders_classes(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    who: str,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1))
    target = uuid.uuid4() if who == "random" else getattr(w, who)
    repo = repo_for(sm)
    before = repo.get(paper)
    with pytest.raises(StudentNotInClassesError):
        repo.set_student(paper, actor_id=w.t1, student_id=target)
    assert repo.get(paper) == before


def test_set_student_by_a_school_admin_is_refused(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1))
    repo = repo_for(sm)
    with pytest.raises(StudentNotInClassesError):
        repo.set_student(paper, actor_id=w.a1, student_id=w.amira)
    row = repo.get(paper)
    assert row is not None
    assert row.student_id is None
    assert row.link_state is None


def test_set_student_confirms_and_none_declines(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1))
    repo = repo_for(sm)
    row = repo.set_student(paper, actor_id=w.t1, student_id=w.amira)
    assert (row.student_id, row.link_state) == (w.amira, "confirmed")
    row = repo.set_student(paper, actor_id=w.t1, student_id=None)
    assert (row.student_id, row.link_state) == (None, "declined")


def test_record_match_never_overwrites_the_teachers_choice(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    confirmed = _paper(sm, w.t1, _batch(sm, w.t1))
    repo.set_student(confirmed, actor_id=w.t1, student_id=w.amira)
    assert repo.record_match(confirmed, _auto(w.omar)) is False
    row = repo.get(confirmed)
    assert row is not None
    assert (row.student_id, row.link_state) == (w.amira, "confirmed")

    declined = _paper(sm, w.t1, _batch(sm, w.t1))
    repo.set_student(declined, actor_id=w.t1, student_id=None)
    assert repo.record_match(declined, _auto(w.omar)) is False
    row = repo.get(declined)
    assert row is not None
    assert (row.student_id, row.link_state) == (None, "declined")


def test_record_match_stores_ids_and_scores_only(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1))
    repo = repo_for(sm)
    assert repo.record_match(paper, _auto(w.amira)) is True
    with sm() as session:
        row = session.get(TeacherPaper, paper)
        assert row is not None
        assert row.link_candidates == [{"studentId": str(w.amira), "score": 0.95}]
        assert (row.link_state, row.student_id) == ("auto", w.amira)
        dumped = json.dumps(
            {
                c.name: str(getattr(row, c.name))
                for c in TeacherPaper.__table__.columns
                if c.name != "id"
            }
        )
    assert "Amira" not in dumped


def test_record_match_overwrites_a_failed_read_but_not_a_finished_one(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1))
    repo.mark_read_failed(paper)
    assert repo.get(paper).link_state == "read_failed"  # type: ignore[union-attr]
    assert repo.record_match(paper, _auto(w.amira)) is True
    assert repo.record_match(paper, _auto(w.omar)) is False
    row = repo.get(paper)
    assert row is not None
    assert row.student_id == w.amira


def test_mark_read_failed_only_when_unread(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1))
    repo.set_student(paper, actor_id=w.t1, student_id=w.amira)
    repo.mark_read_failed(paper)
    row = repo.get(paper)
    assert row is not None
    assert row.link_state == "confirmed"


def test_record_match_refuses_a_student_outside_the_uploaders_classes(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1))
    repo = repo_for(sm)
    with pytest.raises(StudentNotInClassesError):
        repo.record_match(paper, _auto(w.layla))
    row = repo.get(paper)
    assert row is not None
    assert (row.student_id, row.link_state) == (None, None)


def test_batch_outcomes_rebuilds_outcomes_for_unconfirmed_papers(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    batch = _batch(sm, w.t1)
    p1, p2, p3 = (_paper(sm, w.t1, batch) for _ in range(3))
    repo.record_match(p1, _auto(w.amira))
    repo.record_match(p2, MatchOutcome("weak", None, ((w.omar, 0.7),), 0.7, 0.0))
    repo.set_student(p3, actor_id=w.t1, student_id=w.yusuf)
    got = dict(repo.batch_outcomes(batch))
    assert set(got) == {p1, p2}
    assert got[p1].state == "auto"
    assert got[p1].student_id == w.amira
    assert got[p2].candidates == ((w.omar, 0.7),)


def test_two_papers_cannot_hold_one_student(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = _batch(sm, w.t1)
    p1, p2 = _paper(sm, w.t1, batch), _paper(sm, w.t1, batch)
    repo = repo_for(sm)
    repo.set_student(p1, actor_id=w.t1, student_id=w.amira)
    with pytest.raises(BatchStudentTakenError):
        repo.set_student(p2, actor_id=w.t1, student_id=w.amira)
    row = repo.get(p2)
    assert row is not None
    assert row.student_id is None


def test_record_match_demotes_an_auto_match_to_a_student_already_taken(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = _batch(sm, w.t1)
    p1, p2 = _paper(sm, w.t1, batch), _paper(sm, w.t1, batch)
    repo = repo_for(sm)
    repo.set_student(p1, actor_id=w.t1, student_id=w.amira)
    assert repo.record_match(p2, _auto(w.amira)) is True
    row = repo.get(p2)
    assert row is not None
    assert (row.student_id, row.link_state) == (None, "weak")


def _attempt(sm: sessionmaker[Session], student: uuid.UUID) -> uuid.UUID:
    attempt_id = uuid.uuid4()
    with sm.begin() as session:
        session.add(
            Attempt(
                id=attempt_id,
                user_id=student,
                subject_code="0625",
                paper_number=4,
                paper_variant=2,
                awarded_marks=30,
                maximum_marks=40,
                percentage=75.0,
                grade="B",
                recorded_at=datetime.now(UTC),
                origin=AttemptOrigin.past_paper,
            )
        )
    return attempt_id


def test_link_student_paper_refuses_a_student_of_another_school(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = _paper(sm, w.t1)
    repo = repo_for(sm)
    with pytest.raises(ResultsLinkError):
        repo.link_student_paper(paper, student_id=w.layla, attempt_id=_attempt(sm, w.layla))
    row = repo.get(paper)
    assert row is not None
    assert row.student_id is None
