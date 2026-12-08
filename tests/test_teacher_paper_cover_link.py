"""Cover linking in TeacherPaperRepository: roster scoping, link writes, uploader-only."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from lemely.core.cover_match import MatchOutcome, assign_batch
from lemely.db.class_repo import ClassService
from lemely.db.models.attempts import Attempt
from lemely.db.models.enums import AttemptOrigin
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch
from lemely.db.teacher_paper_repo import (
    BatchStudentTakenError,
    ResultsLinkError,
    StudentNotInClassesError,
    TeacherPaperDeletedError,
    TeacherPaperRepository,
    _enrolled_in_uploaders_classes,
)
from tests.cover_link_fixtures import repo_for, seed_world
from tests.marking_fixtures import (  # noqa: F401
    pg_sessionmaker,
    seed_teacher_paper,
    wait_for_lock_waiters,
)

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
    assert repo.record_match(confirmed, _auto(w.omar)) is None
    row = repo.get(confirmed)
    assert row is not None
    assert (row.student_id, row.link_state) == (w.amira, "confirmed")

    declined = _paper(sm, w.t1, _batch(sm, w.t1))
    repo.set_student(declined, actor_id=w.t1, student_id=None)
    assert repo.record_match(declined, _auto(w.omar)) is None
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
    assert repo.record_match(paper, _auto(w.amira)) == "auto"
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
    assert str(w.amira) in dumped
    assert "Amira" not in dumped
    assert "Hassan" not in dumped


def test_record_match_overwrites_a_failed_read_but_not_a_finished_one(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1))
    repo.mark_read_failed(paper)
    assert repo.get(paper).link_state == "read_failed"  # type: ignore[union-attr]
    assert repo.record_match(paper, _auto(w.amira)) == "auto"
    assert repo.record_match(paper, _auto(w.omar)) is None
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
    assert repo.record_match(p2, _auto(w.amira)) == "weak"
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


def test_record_match_returns_none_for_a_confirmed_paper_even_with_a_foreign_student(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1))
    repo = repo_for(sm)
    repo.set_student(paper, actor_id=w.t1, student_id=w.amira)
    assert repo.record_match(paper, _auto(w.layla)) is None


def test_a_paper_without_a_batch_is_never_matched_or_confirmed(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = _paper(sm, w.t1)
    repo = repo_for(sm)
    assert repo.record_match(paper, _auto(w.amira)) is None
    with pytest.raises(ResultsLinkError):
        repo.set_student(paper, actor_id=w.t1, student_id=w.amira)
    row = repo.get(paper)
    assert row is not None
    assert (row.student_id, row.link_state) == (None, None)


def test_a_deleted_paper_is_not_linked(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = seed_teacher_paper(sm, w.t1, batch_id=_batch(sm, w.t1), deleted_at=datetime.now(UTC))
    repo = repo_for(sm)
    assert repo.record_match(paper, _auto(w.amira)) is None
    with pytest.raises(TeacherPaperDeletedError):
        repo.set_student(paper, actor_id=w.t1, student_id=w.amira)


def _run_threads(*targets: object) -> list[BaseException | None]:
    errors: list[BaseException | None] = [None] * len(targets)
    barrier = threading.Barrier(len(targets))

    def runner(i: int, fn: object) -> None:
        barrier.wait()
        try:
            fn()  # type: ignore[operator]
        except BaseException as exc:
            errors[i] = exc

    threads = [threading.Thread(target=runner, args=(i, t)) for i, t in enumerate(targets)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    return errors


def test_concurrent_confirms_of_one_student_never_surface_a_database_error(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = _batch(sm, w.t1)
    papers = [_paper(sm, w.t1, batch) for _ in range(4)]
    repo = repo_for(sm)
    errors = _run_threads(
        *[lambda p=p: repo.set_student(p, actor_id=w.t1, student_id=w.amira) for p in papers]
    )
    assert sum(e is None for e in errors) == 1
    assert all(e is None or isinstance(e, BatchStudentTakenError) for e in errors)


def test_a_match_racing_a_confirm_ends_with_one_holder_and_no_database_error(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = _batch(sm, w.t1)
    p1, p2 = _paper(sm, w.t1, batch), _paper(sm, w.t1, batch)
    repo = repo_for(sm)
    errors = _run_threads(
        lambda: repo.record_match(p1, _auto(w.amira)),
        lambda: repo.set_student(p2, actor_id=w.t1, student_id=w.amira),
    )
    assert all(e is None or isinstance(e, BatchStudentTakenError) for e in errors)
    holders = [r for r in (repo.get(p1), repo.get(p2)) if r is not None and r.student_id == w.amira]
    assert len(holders) == 1


def test_two_racing_matches_for_one_student_leave_neither_auto(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = _batch(sm, w.t1)
    p1, p2 = _paper(sm, w.t1, batch), _paper(sm, w.t1, batch)
    repo = repo_for(sm)
    errors = _run_threads(
        lambda: repo.record_match(p1, _auto(w.amira)),
        lambda: repo.record_match(p2, _auto(w.amira)),
    )
    assert errors == [None, None]
    # Two covers read as one student, so one is wrong and nothing says which: neither stays linked.
    states = sorted(r.link_state or "" for r in (repo.get(p1), repo.get(p2)) if r is not None)
    assert states == ["weak", "weak"]
    assert [r.student_id for r in (repo.get(p1), repo.get(p2)) if r is not None] == [None, None]


def _weak_paper(
    sm: sessionmaker[Session],
    owner: uuid.UUID,
    batch: uuid.UUID,
    *candidates: tuple[uuid.UUID, float],
    deleted: bool = False,
) -> uuid.UUID:
    """A paper left ``weak`` with these candidates, best first (as ``record_match`` stores them)."""
    return seed_teacher_paper(
        sm,
        owner,
        batch_id=batch,
        link_state="weak",
        link_candidates=[{"studentId": str(sid), "score": score} for sid, score in candidates],
        deleted_at=datetime.now(UTC) if deleted else None,
    )


def test_a_weak_paper_blocks_an_auto_match_only_when_it_names_that_student_first_and_confidently(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """A third cover of one student finds nobody holding them, only the weak papers they left.

    Those claim the student when their top candidate is that student at ``CONFIDENT`` or more.
    An unclear read, a read that names someone else first, and a deleted paper claim nothing.
    """
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    own = w.t1

    def stored_for_new_paper(
        *sibling_candidates: tuple[uuid.UUID, float], deleted: bool = False
    ) -> str | None:
        batch = _batch(sm, own)
        _weak_paper(sm, own, batch, *sibling_candidates, deleted=deleted)
        return repo.record_match(_paper(sm, own, batch), _auto(w.omar))

    assert stored_for_new_paper((w.omar, 0.95), (w.amira, 0.7)) == "weak"
    assert stored_for_new_paper((w.omar, 0.90)) == "weak"  # exactly CONFIDENT still claims
    assert stored_for_new_paper((w.omar, 0.75), (w.amira, 0.7)) == "auto"  # not confident
    assert stored_for_new_paper((w.amira, 0.97), (w.omar, 0.95)) == "auto"  # Omar is second
    assert stored_for_new_paper((w.amira, 0.95)) == "auto"  # it names someone else
    assert stored_for_new_paper((w.omar, 0.95), deleted=True) == "auto"  # the paper is gone
    assert stored_for_new_paper() == "auto"  # a batch with nothing weak
    # The read must also have been clear: a close second candidate is an honestly unclear read.
    assert stored_for_new_paper((w.omar, 0.95), (w.amira, 0.85)) == "weak"  # exactly MARGIN claims
    assert stored_for_new_paper((w.omar, 0.95), (w.amira, 0.86)) == "auto"  # just under: no claim
    assert stored_for_new_paper((w.omar, 0.95), (w.amira, 0.95)) == "auto"  # a tie: no claim


@pytest.mark.parametrize("state", ["declined", "no_match", "no_name"])
def test_only_a_weak_paper_claims_a_student_whatever_candidates_another_state_keeps(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    state: str,
) -> None:
    """A teacher who declined a weak paper left its candidates in place; it claims nothing."""
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    batch = _batch(sm, w.t1)
    seed_teacher_paper(
        sm,
        w.t1,
        batch_id=batch,
        link_state=state,
        link_candidates=[{"studentId": str(w.omar), "score": 0.95}],
    )
    assert repo.record_match(_paper(sm, w.t1, batch), _auto(w.omar)) == "auto"


@pytest.mark.parametrize("unclear_first", [True, False])
def test_an_unclear_weak_read_and_an_auto_read_of_one_student_end_the_same_in_either_order(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    unclear_first: bool,
) -> None:
    """A weak read with a close second candidate is not a second cover of the student.

    It claims nothing, so the auto read stays linked whichever job stores first.
    """
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    batch = _batch(sm, w.t1)
    unclear, clear = _paper(sm, w.t1, batch), _paper(sm, w.t1, batch)
    weak = MatchOutcome("weak", None, ((w.omar, 0.95), (w.amira, 0.90)), 0.95, 0.05)
    writes = [(unclear, weak), (clear, _auto(w.omar))]
    for paper, outcome in writes if unclear_first else reversed(writes):
        repo.record_match(paper, outcome)
    rows = {p: repo.get(p) for p in (unclear, clear)}
    assert (rows[clear].student_id, rows[clear].link_state) == (w.omar, "auto")  # type: ignore[union-attr]
    assert (rows[unclear].student_id, rows[unclear].link_state) == (None, "weak")  # type: ignore[union-attr]


def test_the_teacher_can_still_confirm_a_student_that_weak_papers_claim(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """A weak claim only stops a background match; the teacher's own choice is never refused."""
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    batch = _batch(sm, w.t1)
    _weak_paper(sm, w.t1, batch, (w.omar, 0.95))
    _weak_paper(sm, w.t1, batch, (w.omar, 0.95))
    paper = _paper(sm, w.t1, batch)
    row = repo.set_student(paper, actor_id=w.t1, student_id=w.omar)
    assert (row.student_id, row.link_state) == (w.omar, "confirmed")


def test_a_weak_claim_in_another_batch_does_not_block(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    _weak_paper(sm, w.t1, _batch(sm, w.t1), (w.omar, 0.95))
    paper = _paper(sm, w.t1, _batch(sm, w.t1))
    assert repo.record_match(paper, _auto(w.omar)) == "auto"


def test_the_unique_index_is_a_backstop_for_both_writers(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = _batch(sm, w.t1)
    p1, p2, p3 = (_paper(sm, w.t1, batch) for _ in range(3))
    repo = repo_for(sm)
    repo.set_student(p1, actor_id=w.t1, student_id=w.amira)
    # Hide the holder from both writers' pre-checks, so only the unique index can refuse.
    monkeypatch.setattr(TeacherPaperRepository, "_held_in_batch", staticmethod(lambda *a: False))
    monkeypatch.setattr(TeacherPaperRepository, "_taken_in_batch", staticmethod(lambda *a: False))
    with pytest.raises(BatchStudentTakenError):
        repo.set_student(p2, actor_id=w.t1, student_id=w.amira)
    assert repo.record_match(p3, _auto(w.amira)) == "weak"
    row = repo.get(p3)
    assert row is not None
    assert (row.student_id, row.link_state) == (None, "weak")


def _hold_paper_lock(sm: sessionmaker[Session], paper: uuid.UUID) -> Session:
    session = sm()
    session.execute(text("SELECT id FROM teacher_papers WHERE id = :i FOR UPDATE"), {"i": paper})
    return session


def test_link_student_paper_checks_enrolment_under_the_paper_lock(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = _paper(sm, w.t1)
    attempt = _attempt(sm, w.amira)
    holder = _hold_paper_lock(sm, paper)
    repo = repo_for(sm)
    outcome: list[BaseException | None] = []

    def link() -> None:
        try:
            repo.link_student_paper(paper, student_id=w.amira, attempt_id=attempt)
            outcome.append(None)
        except BaseException as exc:
            outcome.append(exc)

    thread = threading.Thread(target=link)
    thread.start()
    thread.join(1.0)
    assert thread.is_alive(), "link_student_paper did not wait for the paper lock"
    holder.execute(text("DELETE FROM class_enrollments WHERE student_id = :s"), {"s": w.amira})
    holder.commit()
    holder.close()
    thread.join(20)
    assert isinstance(outcome[0], ResultsLinkError)
    row = repo.get(paper)
    assert row is not None
    assert row.student_id is None


def _hold_batch_lock(sm: sessionmaker[Session], batch: uuid.UUID) -> Session:
    session = sm()
    session.execute(
        text("SELECT id FROM teacher_upload_batches WHERE id = :i FOR UPDATE"), {"i": batch}
    )
    return session


@pytest.mark.parametrize("writer", ["record_match", "set_student"])
def test_batch_writers_wait_for_the_batch_lock(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    writer: str,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = _batch(sm, w.t1)
    paper = _paper(sm, w.t1, batch)
    holder = _hold_batch_lock(sm, batch)
    repo = repo_for(sm)
    done = threading.Event()

    def write() -> None:
        if writer == "record_match":
            repo.record_match(paper, _auto(w.amira))
        else:
            repo.set_student(paper, actor_id=w.t1, student_id=w.amira)
        done.set()

    thread = threading.Thread(target=write)
    thread.start()
    try:
        assert not done.wait(1.0), f"{writer} did not wait for the batch lock"
    finally:
        holder.rollback()
        holder.close()
        thread.join(20)
    assert done.is_set()


def test_set_student_refuses_a_stranger_before_taking_any_lock(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1))
    holder = _hold_paper_lock(sm, paper)
    repo = repo_for(sm)
    outcome: list[BaseException | None] = []

    def attempt() -> None:
        try:
            repo.set_student(paper, actor_id=w.t2, student_id=w.zainab)
            outcome.append(None)
        except StudentNotInClassesError as exc:
            outcome.append(exc)

    thread = threading.Thread(target=attempt)
    thread.start()
    thread.join(5)
    finished = not thread.is_alive()
    holder.rollback()
    holder.close()
    thread.join(10)
    assert finished, "a non-uploader waited on the paper lock"
    assert isinstance(outcome[0], StudentNotInClassesError)


def test_the_enrolment_check_blocks_an_unenrol_until_the_write_commits(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    with sm() as checker, sm() as other:
        assert _enrolled_in_uploaders_classes(checker, w.t1, {w.amira}, lock=True) == {w.amira}
        other.execute(text("SET lock_timeout = '300ms'"))
        with pytest.raises(OperationalError):
            other.execute(
                text("DELETE FROM class_enrollments WHERE student_id = :s"), {"s": w.amira}
            )


def test_class_deletion_locks_class_before_enrolments(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    errors: list[Exception] = []
    with sm() as holder:
        class_id = holder.execute(
            text("SELECT id FROM classes WHERE teacher_id = :teacher AND name = 'C1' FOR SHARE"),
            {"teacher": w.t1},
        ).scalar_one()

        def delete() -> None:
            try:
                ClassService(sm).delete_class(w.t1, class_id)
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=delete)
        thread.start()
        try:
            assert wait_for_lock_waiters(sm, 1), "class deletion did not wait for the class"
            with sm() as probe:
                probe.execute(text("SET LOCAL lock_timeout = '300ms'"))
                probe.execute(
                    text("SELECT id FROM class_enrollments WHERE class_id = :c FOR UPDATE"),
                    {"c": class_id},
                ).all()
        finally:
            holder.rollback()
            thread.join(20)
        assert not thread.is_alive()
        assert not errors


def test_enrolment_check_blocks_class_teacher_reassignment(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    with sm() as checker, sm() as other:
        assert _enrolled_in_uploaders_classes(checker, w.t1, {w.amira}, lock=True) == {w.amira}
        other.execute(text("SET lock_timeout = '300ms'"))
        with pytest.raises(OperationalError):
            other.execute(
                text("UPDATE classes SET teacher_id = :teacher WHERE name = 'C1'"),
                {"teacher": w.t2},
            )


def test_two_covers_read_as_one_student_end_up_both_weak(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = _batch(sm, w.t1)
    p1, p2 = _paper(sm, w.t1, batch), _paper(sm, w.t1, batch)
    repo = repo_for(sm)
    read = [_auto(w.amira, 0.97), _auto(w.amira, 0.95)]
    assert repo.record_match(p1, read[0]) == "auto"
    assert repo.record_match(p2, read[1]) == "weak"
    for paper, outcome in zip((p1, p2), assign_batch(read), strict=True):
        assert outcome.state == "weak"
        repo.record_match(paper, outcome)
    for paper in (p1, p2):
        row = repo.get(paper)
        assert row is not None
        assert (row.student_id, row.link_state) == (None, "weak")


def test_demoting_an_auto_sibling_leaves_a_confirmed_one_alone(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = _batch(sm, w.t1)
    p1, p2 = _paper(sm, w.t1, batch), _paper(sm, w.t1, batch)
    repo = repo_for(sm)
    repo.set_student(p1, actor_id=w.t1, student_id=w.amira)
    weak = MatchOutcome("weak", None, ((w.amira, 0.9),), 0.9, 0.0)
    assert repo.record_match(p1, weak) is None
    row = repo.get(p1)
    assert row is not None
    assert (row.student_id, row.link_state) == (w.amira, "confirmed")
    repo.set_student(p2, actor_id=w.t1, student_id=None)
    assert repo.record_match(p2, weak) is None


def test_a_weak_paper_is_never_promoted_back_to_auto(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1))
    repo = repo_for(sm)
    assert (
        repo.record_match(paper, MatchOutcome("weak", None, ((w.amira, 0.7),), 0.7, 0.0)) == "weak"
    )
    assert repo.record_match(paper, _auto(w.amira)) is None
    assert repo.record_match(_paper(sm, w.t1, _batch(sm, w.t1)), _auto(w.omar)) == "auto"
