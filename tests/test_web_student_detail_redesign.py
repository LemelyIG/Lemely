"""StudentDetail fields the redesigned screen reads (L8)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from lemely.core.history import PaperRecord, StudentHistory
from lemely.core.schemas import ExamMetadata
from lemely.db.class_repo import RosterEntry
from lemely.web.routers.teacher import _student_detail_dto
from lemely.web.student_detail_view import project_for_tutor


class _Boundaries:
    def resolve(self, metadata: ExamMetadata) -> tuple[dict[str, float], str]:
        return {"A*": 85.0, "A": 72.0, "B": 60.0, "C": 48.0}, "exact"


def _rec(pct: float, grade: str, days_ago: int, attempt: str, subject: str = "0580") -> PaperRecord:
    return PaperRecord(
        student_id="s",
        metadata=ExamMetadata(
            subject_code=subject,
            paper_number=4,
            paper_variant=2,
            session_month="May/June",
            session_year=2025,
        ),
        awarded_marks=round(pct * 0.8),
        maximum_marks=80,
        percentage=pct,
        grade=grade,
        weak_areas=[],
        recorded_at=(datetime.now(UTC) - timedelta(days=days_ago)).isoformat(),
        attempt_id=attempt,
    )


def _dto():
    history = StudentHistory(
        student_id="s",
        records=[
            _rec(48, "C", 90, "a1"),
            _rec(63, "B", 2, "a2"),
            _rec(50, "C", 10, "p1", subject="0625"),
        ],
    )
    history.records.sort(key=lambda r: r.recorded_at)
    entry = RosterEntry(student_id=uuid.uuid4(), display_name="Omar Saleh")
    return _student_detail_dto(
        entry,
        history,
        now=datetime.now(UTC),
        acks={},
        boundaries=_Boundaries(),
        open_reviews={"a2": 2},
    )


def test_subjects_carry_name_previous_grade_and_line() -> None:
    dto = _dto()
    maths = next(s for s in dto.subjects if s.subjectCode == "0580")
    assert maths.predictedGrade == "B"
    assert maths.previousGrade == "C"
    assert maths.gradeLinePercent == 60.0
    assert maths.subjectName
    physics = next(s for s in dto.subjects if s.subjectCode == "0625")
    assert physics.previousGrade is None


def test_attempts_and_trend_carry_ids_sessions_subjects() -> None:
    dto = _dto()
    newest = dto.attempts[0]
    assert newest.attemptId == "a2"
    assert newest.sessionMonth == "May/June"
    assert newest.sessionYear == 2025
    assert newest.openReviews == 2
    assert {p.subjectCode for p in dto.trend} == {"0580", "0625"}


def test_tutor_projection_strips_teacher_only_fields() -> None:
    projected = project_for_tutor(_dto(), zone="Africa/Cairo", now=datetime.now(UTC))
    assert all(a.attemptId is None and a.openReviews == 0 for a in projected.attempts)
    assert all(s.gradeLinePercent is None for s in projected.subjects)
    assert any(s.gradeLinePercent is not None for s in _dto().subjects)  # non-vacuous
