"""Pure per-exam grouping and stats for the teacher papers screens (L8)."""

from __future__ import annotations

from lemely.core.class_exams import (
    HEATMAP_MIN_PAPERS,
    ExamIdentity,
    ExamPaper,
    QuestionCell,
    csv_rows,
    group_by_exam,
    identity_of,
    natural_question_key,
    parse_exam_key,
    previous_in_subject,
    summarise_exam,
)
from lemely.core.history import PaperRecord
from lemely.core.schemas import ExamMetadata


def _record(
    pct: float,
    grade: str,
    *,
    attempt: str,
    student: str = "s1",
    recorded_at: str = "2025-06-10T10:00:00+00:00",
    paper: int = 4,
    variant: int = 2,
    month: str = "May/June",
    year: int | None = 2025,
    subject: str = "0580",
) -> PaperRecord:
    return PaperRecord(
        student_id=student,
        metadata=ExamMetadata(
            subject_code=subject,
            paper_number=paper,
            paper_variant=variant,
            session_month=month,
            session_year=year,
        ),
        awarded_marks=round(pct * 0.8),
        maximum_marks=80,
        percentage=pct,
        grade=grade,
        weak_areas=[],
        recorded_at=recorded_at,
        attempt_id=attempt,
    )


def _cell(qid: str, awarded: int | None, maximum: int, topic: str = "Algebra") -> QuestionCell:
    return QuestionCell(
        question_id=qid,
        topic=topic,
        awarded=awarded,
        maximum=maximum,
        question_result_id=f"qr-{qid}-{awarded}",
    )


def _paper(
    name: str,
    pct: float,
    grade: str,
    *,
    attempt: str,
    unshared: bool = False,
    cells: tuple[QuestionCell, ...] = (),
    previous: float | None = None,
    recorded_at: str = "2025-06-10T10:00:00+00:00",
) -> ExamPaper:
    return ExamPaper(
        student_id=name.lower(),
        display_name=name,
        record=_record(pct, grade, attempt=attempt, student=name.lower(), recorded_at=recorded_at),
        unshared=unshared,
        cells=cells,
        previous_percentage=previous,
    )


def test_exam_key_round_trips_and_labels() -> None:
    identity = identity_of(_record(60, "B", attempt="a1"))
    assert identity.key == "0580-42-mj-2025"
    assert identity.code_label == "0580/42"
    assert identity.session_label == "May/Jun 2025"
    assert parse_exam_key(identity.key) == identity


def test_exam_key_without_year_and_specimen() -> None:
    identity = identity_of(_record(60, "B", attempt="a1", month="Specimen", year=None))
    assert identity.key == "0580-42-sp-x"
    assert identity.session_label == "Specimen"
    assert parse_exam_key("0580-42-sp-x") == identity


def test_parse_exam_key_rejects_garbage() -> None:
    assert parse_exam_key("0580-42-xx-2025") is None
    assert parse_exam_key("../etc") is None
    assert parse_exam_key("0580-02-mj-2025") is None


def test_natural_question_order() -> None:
    ids = ["10", "2b", "1", "2a", "9"]
    assert sorted(ids, key=natural_question_key) == ["1", "2a", "2b", "9", "10"]


def test_previous_in_subject_skips_other_subjects_and_later_records() -> None:
    first = _record(48, "D", attempt="a1", recorded_at="2025-01-01T00:00:00+00:00")
    other = _record(90, "A*", attempt="a2", subject="0625", recorded_at="2025-02-01T00:00:00+00:00")
    current = _record(63, "B", attempt="a3", recorded_at="2025-06-01T00:00:00+00:00")
    later = _record(70, "A", attempt="a4", recorded_at="2025-09-01T00:00:00+00:00")
    assert previous_in_subject([first, other, current, later], current) == 48
    assert previous_in_subject([current], current) is None


def test_group_by_exam_keeps_latest_attempt_per_student() -> None:
    old = _paper("Omar", 40, "D", attempt="old", recorded_at="2025-06-01T00:00:00+00:00")
    new = _paper("Omar", 61, "B", attempt="new", recorded_at="2025-06-20T00:00:00+00:00")
    layla = _paper("Layla", 80, "A", attempt="l1")
    groups = group_by_exam([old, new, layla])
    assert list(groups) == ["0580-42-mj-2025"]
    assert {p.attempt_id for p in groups["0580-42-mj-2025"]} == {"new", "l1"}


def test_summary_excludes_unshared_from_every_number_but_lists_them() -> None:
    q = (_cell("1", 3, 4), _cell("2", 0, 4))
    papers = [
        _paper("Layla", 80, "A", attempt="a", cells=q, previous=72),
        _paper("Omar", 50, "C", attempt="b", cells=(_cell("1", 1, 4), _cell("2", None, 4))),
        _paper(
            "Nour", 10, "U", attempt="c", unshared=True, cells=(_cell("1", 0, 4), _cell("2", 0, 4))
        ),
    ]
    summary = summarise_exam(identity_of(papers[0].record), papers)
    assert summary.paper_count == 2
    assert summary.unshared_count == 1
    assert summary.average == 65
    assert summary.highest == 80
    assert summary.lowest == 50
    counts = dict(summary.grade_counts)
    assert counts["A"] == 1 and counts["C"] == 1 and counts["U"] == 0
    assert [g for g, _ in summary.grade_counts] == ["A*", "A", "B", "C", "D", "E", "F", "G", "U"]
    q1, q2 = summary.questions
    assert (q1.question_id, q1.average_percent, q1.blank_count) == ("1", 50, 0)
    assert (q2.question_id, q2.average_percent, q2.blank_count, q2.answered_count) == ("2", 0, 1, 1)
    # lowest first, unshared last
    assert [s.display_name for s in summary.students] == ["Omar", "Layla", "Nour"]
    assert summary.students[1].delta == 8
    assert summary.students[0].delta is None


def test_heatmap_gate_counts_shared_papers_only() -> None:
    shared = [_paper(f"S{i}", 50, "C", attempt=f"a{i}") for i in range(HEATMAP_MIN_PAPERS - 1)]
    hidden = _paper("Hidden", 50, "C", attempt="h", unshared=True)
    identity = identity_of(shared[0].record)
    assert summarise_exam(identity, [*shared, hidden]).heatmap_ready is False
    extra = _paper("Extra", 50, "C", attempt="x")
    assert summarise_exam(identity, [*shared, extra]).heatmap_ready is True


def test_empty_summary_has_no_average() -> None:
    identity = ExamIdentity("0580", 4, 2, "May/June", 2025)
    summary = summarise_exam(identity, [])
    assert summary.average is None and summary.highest is None and summary.lowest is None
    assert summary.questions == ()


def test_csv_rows_guard_formula_injection_and_mark_blanks() -> None:
    papers = [
        _paper(
            "=HYPERLINK(1)", 50, "C", attempt="a", cells=(_cell("1", 2, 4), _cell("2", None, 4))
        ),
        _paper(
            "Nour", 10, "U", attempt="b", unshared=True, cells=(_cell("1", 0, 4), _cell("2", 0, 4))
        ),
    ]
    rows = csv_rows(summarise_exam(identity_of(papers[0].record), papers))
    assert rows[0] == [
        "Student",
        "Q1",
        "Q2",
        "Total",
        "Out of",
        "Percentage",
        "Grade",
        "Shared with class",
    ]
    assert rows[1] == ["'=HYPERLINK(1)", "2", "", "40", "80", "50", "C", "yes"]
    assert rows[2][-1] == "no"


def test_percent_halves_round_up_everywhere_like_the_web() -> None:
    """29/40 is 72.5 and 12.5 is a half: every whole percent rounds up, never to even."""
    q = (_cell("1", 29, 40),)
    papers = [
        _paper("Layla", 72.5, "B", attempt="a", cells=q, previous=60),
        _paper("Omar", 62.5, "C", attempt="b", cells=(_cell("1", 1, 8),)),
        _paper("Noor", 64.5, "C", attempt="c"),
    ]
    summary = summarise_exam(identity_of(papers[0].record), papers)
    assert summary.highest == 73
    assert summary.lowest == 63
    assert summary.average == 67  # mean 66.5: half up gives 67, banker's rounding would give 66
    assert summary.questions[0].average_percent == 63
    layla = next(s for s in summary.students if s.display_name == "Layla")
    assert layla.delta == 13
    rows = csv_rows(summary)
    assert {r[0]: r[-3] for r in rows[1:]} == {"Layla": "73", "Omar": "63", "Noor": "65"}
