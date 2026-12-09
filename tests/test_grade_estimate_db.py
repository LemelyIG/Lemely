"""A missing series is graded from its neighbours end to end, and never raises.

Marking, storing, a teacher override and the result screen all resolve boundaries through
:class:`~lemely.io.grade_boundaries.GradeBoundaryStore`. For June 2020 (no thresholds were
published) the store interpolates, falling back to the paper's other variants and then to the
average of every Cambridge paper; where none of those may apply (a tiered syllabus whose own
tier has no neighbour) the mark stands with no grade.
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
from lemely.db.models.enums import AttemptOrigin, BoundarySource, ExamBoard, Role, SessionMonth
from lemely.db.models.thresholds import ComponentThreshold
from lemely.db.review_repo import recompute_attempt_totals
from lemely.io.grade_boundaries import GradeBoundaryStore, invalidate_reference_cache
from lemely.runtime.config import DatabaseSettings

if TYPE_CHECKING:
    from collections.abc import Iterator


def _correction(*, subject: str = "0625", year: int = 2020) -> CorrectionResult:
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
        subject_code=subject,
        paper_number=2,
        paper_variant=1,
        session_month="May/June",
        session_year=year,
    )
    return CorrectionResult(metadata=metadata, questions=[question])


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


@pytest.fixture(autouse=True)
def _fresh_reference_cache() -> Iterator[None]:
    """The store reads through a process cache; each test seeds its own database."""
    invalidate_reference_cache()
    yield
    invalidate_reference_cache()


#: A syllabus of another board, whose ``paper_variant`` is a tier (Pearson's Foundation and
#: Higher), under a code ``ExamMetadata`` accepts.
TIERED = "9998"


def _seed_thresholds(
    sm: sessionmaker[Session],
    subject: str,
    years: list[int],
    *,
    variant: int = 1,
    board: ExamBoard = ExamBoard.caie,
) -> None:
    """Published June series of paper 2 of a syllabus: the boundary rises 4 points a year."""
    with sm.begin() as session:
        for year in years:
            base = 40 + 4 * (year - 2019)
            session.add(
                ComponentThreshold(
                    board=board,
                    subject_code=subject,
                    session_month=SessionMonth.may_june,
                    session_year=year,
                    paper_number=2,
                    paper_variant=variant,
                    max_mark=100,
                    thresholds={"A": base + 30, "B": base + 15, "C": base},
                    verified=True,
                    source_url="https://example.invalid/fixture",
                )
            )


def _seed_tiered_without_this_tier(sm: sessionmaker[Session]) -> None:
    """Cambridge rows (so the store loads) and a tiered syllabus with only its other tier."""
    _seed_thresholds(sm, "0625", [2019, 2021])
    _seed_thresholds(sm, TIERED, [2019, 2021], variant=2, board=ExamBoard.edexcel)


def _store(sm: sessionmaker[Session]) -> GradeBoundaryStore:
    return GradeBoundaryStore(sm)


def _report(
    store: GradeBoundaryStore, *, subject: str = "0625", year: int = 2020
) -> AccuracyReport:
    correction = _correction(subject=subject, year=year)
    boundaries, source = store.resolve(correction.metadata)
    return AccuracyReport(
        correction=correction,
        weaknesses=WeaknessReport(weak_areas=[]),
        grade_prediction=predict_grade(correction, boundaries=boundaries, boundary_source=source),
    )


def _persist(sm: sessionmaker[Session], report: AccuracyReport) -> uuid.UUID:
    user_id = uuid.uuid4()
    with sm.begin() as session:
        session.add(User(id=user_id, email=f"{user_id}@example.com", role=Role.student))
    return AttemptRepository(sm).persist_correction(user_id=str(user_id), report=report)


def _attempt(sm: sessionmaker[Session], attempt_id: uuid.UUID) -> Attempt:
    with sm() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt is not None
        return attempt


# --- the store -------------------------------------------------------------------------


def test_june_2020_is_resolved_between_its_neighbours(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_thresholds(pg_sessionmaker, "0625", [2019, 2021])
    boundaries, source = _store(pg_sessionmaker).resolve(_correction().metadata)
    assert source == "interpolated"
    # 2019: C 40, 2021: C 48 -> 44 at the midpoint, and A, B likewise.
    assert boundaries == {"A": 74.0, "B": 59.0, "C": 44.0}


def test_a_series_with_neighbours_on_one_side_only_resolves_to_that_side(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_thresholds(pg_sessionmaker, "0625", [2019, 2021])
    boundaries, source = _store(pg_sessionmaker).resolve(_correction(year=2026).metadata)
    assert source == "interpolated"
    assert boundaries == {"A": 78.0, "B": 63.0, "C": 48.0}


def test_a_published_series_is_still_exact(pg_sessionmaker: sessionmaker[Session]) -> None:
    _seed_thresholds(pg_sessionmaker, "0625", [2019, 2020, 2021])
    boundaries, source = _store(pg_sessionmaker).resolve(_correction().metadata)
    assert (source, boundaries["C"]) == ("exact", 44.0)


def test_another_variants_series_stands_in_for_one_nobody_published(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    # Variant 3 published 2019 and 2021; variant 1, the paper marked, never did.
    _seed_thresholds(pg_sessionmaker, "0625", [2019, 2021], variant=3)
    boundaries, source = _store(pg_sessionmaker).resolve(_correction().metadata)
    assert source == "interpolated"
    assert boundaries == {"A": 74.0, "B": 59.0, "C": 44.0}


def test_a_paper_nothing_else_answers_for_gets_the_average_of_every_paper(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_thresholds(pg_sessionmaker, "0625", [2019, 2021])
    # 0580 has no rows of its own and no variant to lean on: the old global default, so a
    # live subject never loses the grade it had.
    boundaries, source = _store(pg_sessionmaker).resolve(
        _correction(subject="0580", year=2020).metadata
    )
    assert source == "global_default"
    assert boundaries == {"A": 74.0, "B": 59.0, "C": 44.0}


def test_no_neighbour_in_its_own_tier_resolves_to_nothing_and_does_not_raise(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_thresholds(pg_sessionmaker, "0625", [2019, 2021])
    # A tiered syllabus: variant 2 (Higher) has rows, variant 1 (Foundation) has none. Neither
    # the other tier nor another board's average is borrowed.
    _seed_thresholds(pg_sessionmaker, TIERED, [2019, 2021], variant=2, board=ExamBoard.edexcel)
    boundaries, source = _store(pg_sessionmaker).resolve(
        _correction(subject=TIERED, year=2020).metadata
    )
    assert (boundaries, source) == ({}, "unavailable")


# --- marking and storing ---------------------------------------------------------------


def test_a_june_2020_paper_is_graded_and_flagged_as_estimated(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_thresholds(pg_sessionmaker, "0625", [2019, 2021])
    prediction = _report(_store(pg_sessionmaker)).grade_prediction
    assert prediction.percentage == 75.0
    assert prediction.grade == "A"  # 75 >= the interpolated 74
    assert prediction.estimated is True
    assert prediction.boundary_source == "interpolated"


def test_a_published_series_is_not_flagged_as_estimated(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_thresholds(pg_sessionmaker, "0625", [2019, 2020, 2021])
    prediction = _report(_store(pg_sessionmaker)).grade_prediction
    assert prediction.estimated is False
    assert prediction.boundary_source == "exact"


def test_no_neighbour_shows_the_mark_without_a_grade(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_tiered_without_this_tier(pg_sessionmaker)
    prediction = _report(_store(pg_sessionmaker), subject=TIERED).grade_prediction
    assert (prediction.awarded_marks, prediction.maximum_marks) == (3, 4)
    assert prediction.percentage == 75.0
    assert prediction.grade == ""
    assert prediction.estimated is False


def test_an_estimated_attempt_is_stored_with_its_grade_and_a_non_exact_source(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_thresholds(pg_sessionmaker, "0625", [2019, 2021])
    attempt = _attempt(pg_sessionmaker, _persist(pg_sessionmaker, _report(_store(pg_sessionmaker))))
    assert attempt.grade == "A"
    assert attempt.predicted_grade == "A"
    # attempts.boundary_source has no value of its own for an estimate yet (that needs a
    # migration); it is stored as the non-exact value it has always meant "estimated" by.
    assert attempt.boundary_source == BoundarySource.subject_default
    assert attempt.origin == AttemptOrigin.past_paper


def test_an_attempt_with_no_neighbour_is_stored_with_its_mark_and_no_grade(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_tiered_without_this_tier(pg_sessionmaker)
    report = _report(_store(pg_sessionmaker), subject=TIERED)
    attempt = _attempt(pg_sessionmaker, _persist(pg_sessionmaker, report))
    assert (attempt.awarded_marks, attempt.maximum_marks, attempt.percentage) == (3, 4, 75.0)
    assert attempt.grade is None
    assert attempt.predicted_grade is None
    assert attempt.boundary_source is None


# --- a teacher override ----------------------------------------------------------------


def _override(sm: sessionmaker[Session], attempt_id: uuid.UUID, store: GradeBoundaryStore) -> None:
    with sm.begin() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt is not None
        results = list(
            session.scalars(select(QuestionResult).where(QuestionResult.attempt_id == attempt.id))
        )
        results[0].teacher_awarded_marks = 2
        recompute_attempt_totals(session, attempt, results, boundary_store=store)


def test_an_override_regrades_an_estimated_paper_from_the_same_estimate(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_thresholds(pg_sessionmaker, "0625", [2019, 2021])
    store = _store(pg_sessionmaker)
    attempt_id = _persist(pg_sessionmaker, _report(store))
    _override(pg_sessionmaker, attempt_id, store)
    attempt = _attempt(pg_sessionmaker, attempt_id)
    assert attempt.percentage == 50.0
    assert attempt.grade == "C"  # 50 clears the interpolated C (44), not B (59)
    assert attempt.boundary_source == BoundarySource.subject_default


def test_an_override_leaves_a_paper_with_no_neighbour_without_a_grade(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_tiered_without_this_tier(pg_sessionmaker)
    store = _store(pg_sessionmaker)
    attempt_id = _persist(pg_sessionmaker, _report(store, subject=TIERED))
    _override(pg_sessionmaker, attempt_id, store)
    attempt = _attempt(pg_sessionmaker, attempt_id)
    assert (attempt.awarded_marks, attempt.percentage) == (2, 50.0)
    assert attempt.grade is None
    assert attempt.predicted_grade is None
    assert attempt.boundary_source is None


def test_an_override_never_invents_a_grade_when_the_metadata_cannot_be_rebuilt(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """An ungraded attempt whose metadata no longer validates stays ungraded after a recompute."""
    _seed_tiered_without_this_tier(pg_sessionmaker)
    store = _store(pg_sessionmaker)
    attempt_id = _persist(pg_sessionmaker, _report(store, subject=TIERED))
    with pg_sessionmaker.begin() as session:
        broken = session.get(Attempt, attempt_id)
        assert broken is not None
        broken.subject_code = ""  # ExamMetadata rejects this
    _override(pg_sessionmaker, attempt_id, store)
    attempt = _attempt(pg_sessionmaker, attempt_id)
    assert (attempt.awarded_marks, attempt.percentage) == (2, 50.0)
    assert attempt.grade is None
    assert attempt.predicted_grade is None
    assert attempt.boundary_source is None


def test_a_graded_attempt_whose_metadata_cannot_be_rebuilt_keeps_its_stored_source(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_thresholds(pg_sessionmaker, "0625", [2019, 2021])
    store = _store(pg_sessionmaker)
    attempt_id = _persist(pg_sessionmaker, _report(store))
    with pg_sessionmaker.begin() as session:
        broken = session.get(Attempt, attempt_id)
        assert broken is not None
        broken.subject_code = ""
    _override(pg_sessionmaker, attempt_id, store)
    attempt = _attempt(pg_sessionmaker, attempt_id)
    assert attempt.grade is not None
    assert attempt.boundary_source == BoundarySource.subject_default
