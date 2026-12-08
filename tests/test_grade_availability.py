"""June 2020 has no grade thresholds: the mark stands, the grade is absent, nothing raises.

Cambridge cancelled the June 2020 series. The boundary resolver falls back to other sessions'
boundaries when a session has none, which for this one would invent a grade, so the grade
path itself must refuse: at marking, when a teacher overrides a mark, and in what the result
screen is told.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.core.analytics import predict_grade
from lemely.core.grade_availability import NO_GRADE_JUNE_2020_COPY, no_grade_note
from lemely.core.schemas import (
    AccuracyReport,
    ConfidenceBand,
    CorrectedQuestion,
    CorrectionResult,
    ExamMetadata,
    WeaknessReport,
)
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.base import Base
from lemely.db.models import User
from lemely.db.models.attempts import Attempt, QuestionResult
from lemely.db.models.enums import AttemptOrigin, BoundarySource, Role
from lemely.db.review_repo import recompute_attempt_totals
from lemely.io.grade_boundaries import GradeBoundaryStore
from lemely.runtime.config import DatabaseSettings

if TYPE_CHECKING:
    from collections.abc import Iterator

    from lemely.core.history import PaperRecord  # noqa: F401


def _correction(*, month: str = "May/June", year: int | None = 2020) -> CorrectionResult:
    question = CorrectedQuestion(
        question_id="1",
        awarded_marks=3,
        maximum_marks=4,
        confidence=ConfidenceBand.HIGH,
        confidence_score=1.0,
        needs_teacher_review=False,
        student_answer="A",
        expected_answer="A",
        topic="Waves",
        marker_source="deterministic",
        matched_point_ids=[],
    )
    metadata = ExamMetadata(
        subject_code="0625",
        paper_number=2,
        paper_variant=1,
        session_month=month,  # type: ignore[arg-type]
        session_year=year,
    )
    return CorrectionResult(metadata=metadata, questions=[question])


_BOUNDARIES = {"A": 70.0, "B": 60.0, "C": 50.0}


class TestNoGradeNote:
    def test_june_2020_has_the_sentence(self) -> None:
        assert no_grade_note("May/June", 2020) == NO_GRADE_JUNE_2020_COPY

    def test_the_sentence_is_the_owner_proposed_copy(self) -> None:
        # Awaiting owner approval: this pins the proposed wording so a change is deliberate.
        assert NO_GRADE_JUNE_2020_COPY == (
            "No grade thresholds were published for June 2020, "
            "so we show your mark without a grade."
        )

    @pytest.mark.parametrize(
        ("month", "year"),
        [
            ("Feb/Mar", 2020),
            ("Oct/Nov", 2020),
            ("May/June", 2019),
            ("May/June", 2021),
            ("Specimen", 2020),
            ("May/June", None),
            (None, 2020),
            (None, None),
        ],
    )
    def test_every_other_session_has_none(self, month: str | None, year: int | None) -> None:
        assert no_grade_note(month, year) is None


class TestPredictGrade:
    def test_a_june_2020_paper_keeps_its_mark_and_has_no_grade(self) -> None:
        prediction = predict_grade(
            _correction(), boundaries=_BOUNDARIES, boundary_source="subject_default"
        )
        assert prediction.grade == ""
        assert (prediction.awarded_marks, prediction.maximum_marks) == (3, 4)
        assert prediction.percentage == 75.0

    def test_the_same_marks_in_another_session_are_graded(self) -> None:
        prediction = predict_grade(
            _correction(year=2021), boundaries=_BOUNDARIES, boundary_source="subject_default"
        )
        assert prediction.grade == "A"

    def test_a_paper_with_no_session_year_is_graded_as_before(self) -> None:
        prediction = predict_grade(_correction(year=None), boundaries=_BOUNDARIES)
        assert prediction.grade == "A"


def _server_reachable(url: str) -> bool:
    engine = create_engine(make_url(url).set(database="postgres"))
    try:
        with engine.connect():
            return True
    except OperationalError:
        return False
    finally:
        engine.dispose()


@pytest.fixture
def pg_sessionmaker() -> Iterator[sessionmaker[Session]]:
    base_url = DatabaseSettings().url
    if not _server_reachable(base_url):
        pytest.skip("local Postgres not reachable")
    admin = create_engine(make_url(base_url).set(database="postgres"), isolation_level="AUTOCOMMIT")
    dbname = f"lemely_ga_{uuid.uuid4().hex[:12]}"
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


def _persist(sm: sessionmaker[Session], *, year: int) -> uuid.UUID:
    user_id = uuid.uuid4()
    with sm.begin() as session:
        session.add(User(id=user_id, email=f"{user_id}@example.com", role=Role.student))
    correction = _correction(year=year)
    report = AccuracyReport(
        correction=correction,
        weaknesses=WeaknessReport(weak_areas=[]),
        grade_prediction=predict_grade(
            correction, boundaries=_BOUNDARIES, boundary_source="subject_default"
        ),
    )
    return AttemptRepository(sm).persist_correction(user_id=str(user_id), report=report)


def test_a_june_2020_attempt_is_stored_with_its_mark_and_no_grade(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    attempt_id = _persist(pg_sessionmaker, year=2020)
    with pg_sessionmaker() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt is not None
        assert (attempt.awarded_marks, attempt.maximum_marks) == (3, 4)
        assert attempt.percentage == 75.0
        assert attempt.grade is None
        assert attempt.predicted_grade is None
        assert attempt.boundary_source is None
        assert attempt.origin == AttemptOrigin.past_paper


def test_another_session_is_stored_with_its_grade_and_source(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    attempt_id = _persist(pg_sessionmaker, year=2021)
    with pg_sessionmaker() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt is not None
        assert attempt.grade == "A"
        assert attempt.boundary_source == BoundarySource.subject_default


class _ExplodingStore(GradeBoundaryStore):
    """A store that must never be asked: a no-grade session needs no boundaries."""

    def __init__(self) -> None:
        pass

    def resolve(self, metadata):  # type: ignore[no-untyped-def,override]
        raise AssertionError("the boundaries of a no-grade session were requested")


class _FixedStore(GradeBoundaryStore):
    def __init__(self) -> None:
        pass

    def resolve(self, metadata):  # type: ignore[no-untyped-def,override]
        return {"A": 70.0, "B": 60.0, "C": 50.0}, "exact"


def _results(session: Session, attempt: Attempt) -> list[QuestionResult]:
    return list(
        session.scalars(select(QuestionResult).where(QuestionResult.attempt_id == attempt.id))
    )


def test_a_teacher_override_does_not_give_a_june_2020_paper_a_grade(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    attempt_id = _persist(pg_sessionmaker, year=2020)
    with pg_sessionmaker.begin() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt is not None
        results = _results(session, attempt)
        results[0].teacher_awarded_marks = 4
        recompute_attempt_totals(session, attempt, results, boundary_store=_ExplodingStore())
    with pg_sessionmaker() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt is not None
        assert attempt.awarded_marks == 4
        assert attempt.percentage == 100.0
        assert attempt.grade is None
        assert attempt.predicted_grade is None
        assert attempt.boundary_source is None


def test_a_teacher_override_still_regrades_every_other_session(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    attempt_id = _persist(pg_sessionmaker, year=2021)
    with pg_sessionmaker.begin() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt is not None
        results = _results(session, attempt)
        results[0].teacher_awarded_marks = 2
        recompute_attempt_totals(session, attempt, results, boundary_store=_FixedStore())
    with pg_sessionmaker() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt is not None
        assert attempt.percentage == 50.0
        assert attempt.grade == "C"
        assert attempt.boundary_source == BoundarySource.exact
