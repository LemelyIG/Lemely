"""Per-exam class analytics for the teacher papers screens (redesign L8).

Extends ``/api/classes/{class_id}/analytics`` with exam tiles, one exam's
spread / question averages / heatmap, every answer to one question, a CSV of
marks, and one student's paper for the review-queue layout.

Tenancy mirrors ``classes.class_analytics`` exactly: router-level staff
guard, then ``ClassService.get_class``/``roster`` (foreign class 403, unknown
404, malformed 422). The student-paper route uses ``_visible_students``, the
gate ``GET /teacher/students/{id}`` already uses.

Records come from the **unscoped** history store so an unshared paper stays
visible (marked ``unshared``), the same reason ``list_class_papers`` reads
unscoped; :func:`lemely.core.class_exams.summarise_exam` keeps it out of
every number.
"""

from __future__ import annotations

import csv
import io
from typing import Annotated, NoReturn
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

from lemely.core.class_exams import (
    HEATMAP_MIN_PAPERS,
    ExamIdentity,
    ExamPaper,
    ExamSummary,
    csv_rows,
    group_by_exam,
    identity_of,
    parse_exam_key,
    previous_in_subject,
    summarise_exam,
)
from lemely.core.history import HistoryStoreProtocol, grade_bearing
from lemely.core.schemas import student_safe_review_reason
from lemely.db.class_exclusion_repo import ClassExclusionRepository
from lemely.db.class_history import load_roster_histories
from lemely.db.class_repo import (
    ClassNotFoundError,
    ClassOwnershipError,
    ClassRow,
    ClassService,
    RosterEntry,
)
from lemely.db.exam_cells_repo import ExamCellsRepository
from lemely.db.models.enums import Role
from lemely.db.review_repo import visible_rosters
from lemely.web.deps import (
    AuthContext,
    get_class_exclusion_repository,
    get_class_service,
    get_exam_cells_repo,
    get_history_store,
    require_role,
)
from lemely.web.routers.classes import _class_subject_name, _raise_for
from lemely.web.routers.teacher import _visible_students
from lemely.web.schemas_class_exams import (
    ClassExamDTO,
    ClassExamListDTO,
    ClassExamTileDTO,
    ExamAnswerDTO,
    ExamQuestionAnswersDTO,
    ExamQuestionDTO,
    ExamStudentDTO,
    GradeCountDTO,
    HeatmapCellValueDTO,
    HeatmapRowDTO,
    StudentPaperDTO,
    StudentPaperQuestionDTO,
)

_STAFF_ROLES = (Role.teacher, Role.school_admin, Role.platform_admin)

router = APIRouter(prefix="/api", dependencies=[Depends(require_role(*_STAFF_ROLES))])

Auth = Annotated[AuthContext, Depends(require_role(*_STAFF_ROLES))]
Classes = Annotated[ClassService, Depends(get_class_service)]
History = Annotated[HistoryStoreProtocol, Depends(get_history_store)]
Exclusions = Annotated[ClassExclusionRepository, Depends(get_class_exclusion_repository)]
Cells = Annotated[ExamCellsRepository, Depends(get_exam_cells_repo)]


def _scope(
    service: ClassService, auth: AuthContext, class_id: str
) -> tuple[ClassRow, list[RosterEntry]]:
    try:
        row = service.get_class(auth.user_id, auth.role, class_id)
        roster = service.roster(auth.user_id, auth.role, class_id)
    except (ClassNotFoundError, ClassOwnershipError) as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return row, roster


def _papers(
    row: ClassRow,
    roster: list[RosterEntry],
    history: HistoryStoreProtocol,
    exclusions: ClassExclusionRepository,
) -> list[ExamPaper]:
    excluded = exclusions.excluded_attempt_ids(row.class_id)
    out: list[ExamPaper] = []
    for entry, student_history in load_roster_histories(history, roster):
        records = grade_bearing(student_history.records)
        for record in records:
            if record.attempt_id is None:
                continue
            out.append(
                ExamPaper(
                    student_id=str(entry.student_id),
                    display_name=entry.display_name,
                    record=record,
                    unshared=record.attempt_id in excluded,
                    previous_percentage=previous_in_subject(records, record),
                )
            )
    return out


def _title(identity: ExamIdentity) -> str:
    name = _class_subject_name(identity.subject_code) or identity.subject_code
    return f"{name} Paper {identity.paper_number}"


def _not_found(detail: str) -> NoReturn:
    raise HTTPException(status_code=404, detail=detail)


def _exam(
    exam_key: str,
    row: ClassRow,
    roster: list[RosterEntry],
    history: HistoryStoreProtocol,
    exclusions: ClassExclusionRepository,
    cells: ExamCellsRepository,
) -> ExamSummary:
    identity = parse_exam_key(exam_key)
    if identity is None:
        raise HTTPException(status_code=422, detail=f"Malformed exam key: {exam_key!r}")
    papers = group_by_exam(_papers(row, roster, history, exclusions)).get(identity.key, [])
    if not papers:
        _not_found(
            f"No marked papers for {identity.code_label} {identity.session_label} in this class"
        )
    by_attempt = cells.cells_for_attempts([p.attempt_id for p in papers])
    with_cells = [
        ExamPaper(
            student_id=p.student_id,
            display_name=p.display_name,
            record=p.record,
            unshared=p.unshared,
            cells=by_attempt.get(p.attempt_id, ()),
            previous_percentage=p.previous_percentage,
        )
        for p in papers
    ]
    return summarise_exam(identity, with_cells)


def _grade_counts(summary: ExamSummary) -> list[GradeCountDTO]:
    return [GradeCountDTO(grade=g, count=c) for g, c in summary.grade_counts]


@router.get("/classes/{class_id}/analytics/exams", response_model=ClassExamListDTO)
def list_class_exams(
    class_id: str,
    auth: Auth,
    service: Classes,
    history: History,
    exclusions: Exclusions,
    cells: Cells,
) -> ClassExamListDTO:
    """Exam tiles for one class, newest first (frame E3)."""
    row, roster = _scope(service, auth, class_id)
    groups = group_by_exam(_papers(row, roster, history, exclusions))
    reviews = cells.open_review_counts(
        [p.attempt_id for ps in groups.values() for p in ps if not p.unshared]
    )
    tiles: list[ClassExamTileDTO] = []
    for papers in groups.values():
        identity = identity_of(papers[0].record)
        summary = summarise_exam(identity, papers)
        tiles.append(
            ClassExamTileDTO(
                examKey=identity.key,
                title=_title(identity),
                code=identity.code_label,
                session=identity.session_label,
                paperCount=summary.paper_count,
                unsharedCount=summary.unshared_count,
                average=summary.average,
                gradeCounts=_grade_counts(summary),
                answersToReview=sum(reviews.get(p.attempt_id, 0) for p in papers if not p.unshared),
                latestRecordedAt=max(p.record.recorded_at for p in papers),
            )
        )
    tiles.sort(key=lambda t: t.latestRecordedAt, reverse=True)
    return ClassExamListDTO(
        classId=str(row.class_id), className=row.name, studentCount=len(roster), exams=tiles
    )


@router.get("/classes/{class_id}/analytics/exams/{exam_key}", response_model=ClassExamDTO)
def get_class_exam(
    class_id: str,
    exam_key: str,
    auth: Auth,
    service: Classes,
    history: History,
    exclusions: Exclusions,
    cells: Cells,
) -> ClassExamDTO:
    """One exam: spread, question averages, students, heatmap (X5/X6/F_X7)."""
    row, roster = _scope(service, auth, class_id)
    summary = _exam(exam_key, row, roster, history, exclusions, cells)
    shared_ids = [p.attempt_id for p in summary.students if not p.unshared]
    reviews = cells.open_review_counts(shared_ids)
    identity = summary.identity
    return ClassExamDTO(
        classId=str(row.class_id),
        className=row.name,
        studentCount=len(roster),
        examKey=identity.key,
        title=_title(identity),
        code=identity.code_label,
        session=identity.session_label,
        paperCount=summary.paper_count,
        unsharedCount=summary.unshared_count,
        average=summary.average,
        highest=summary.highest,
        lowest=summary.lowest,
        gradeCounts=_grade_counts(summary),
        heatmapReady=summary.heatmap_ready,
        heatmapMinPapers=HEATMAP_MIN_PAPERS,
        answersToReview=sum(reviews.values()),
        questions=[
            ExamQuestionDTO(
                questionId=q.question_id,
                topic=q.topic,
                maximumMarks=q.maximum,
                averagePercent=q.average_percent,
                blankCount=q.blank_count,
                notCounted=q.not_counted,
            )
            for q in summary.questions
        ],
        students=[
            ExamStudentDTO(
                studentId=p.student_id,
                displayName=p.display_name,
                attemptId=p.attempt_id,
                awardedMarks=p.record.awarded_marks,
                maximumMarks=p.record.maximum_marks,
                percentage=p.record.percentage,
                grade=p.record.grade,
                deltaPercent=p.delta,
                unshared=p.unshared,
                recordedAt=p.record.recorded_at,
            )
            for p in summary.students
        ],
        heatmap=[
            HeatmapRowDTO(
                studentId=p.student_id,
                attemptId=p.attempt_id,
                cells=[
                    HeatmapCellValueDTO(
                        questionId=c.question_id,
                        awarded=c.awarded,
                        maximum=c.maximum,
                        questionResultId=c.question_result_id,
                        notCounted=c.not_counted,
                    )
                    for c in p.cells
                ],
            )
            for p in summary.students
            if p.cells
        ],
    )


@router.get(
    "/classes/{class_id}/analytics/exams/{exam_key}/questions/{question_id}",
    response_model=ExamQuestionAnswersDTO,
)
def get_exam_question_answers(
    class_id: str,
    exam_key: str,
    question_id: str,
    auth: Auth,
    service: Classes,
    history: History,
    exclusions: Exclusions,
    cells: Cells,
) -> ExamQuestionAnswersDTO:
    """Every shared answer to one question, lowest mark first, blanks first."""
    row, roster = _scope(service, auth, class_id)
    summary = _exam(exam_key, row, roster, history, exclusions, cells)
    stat = next((q for q in summary.questions if q.question_id == question_id), None)
    if stat is None:
        _not_found(f"No question {question_id!r} in this exam")
    shared = [p for p in summary.students if not p.unshared]
    answers = cells.answers_for_question([p.attempt_id for p in shared], question_id)
    rows = [
        ExamAnswerDTO(
            studentId=p.student_id,
            displayName=p.display_name,
            attemptId=p.attempt_id,
            questionResultId=a.question_result_id,
            awarded=a.awarded,
            maximum=a.maximum,
            studentAnswer=a.student_answer,
            reviewItemId=a.review_item_id,
        )
        for p in shared
        if (a := answers.get(p.attempt_id)) is not None
    ]
    rows.sort(key=lambda r: (-1 if r.awarded is None else r.awarded, r.displayName))
    return ExamQuestionAnswersDTO(
        examKey=summary.identity.key,
        questionId=question_id,
        topic=stat.topic,
        maximumMarks=stat.maximum,
        averagePercent=stat.average_percent,
        notCounted=stat.not_counted,
        answers=rows,
    )


def _content_disposition(class_name: str, identity: ExamIdentity) -> str:
    """Attachment header safe for any class name.

    Starlette encodes header values as latin-1, so a non-Latin class name
    (Arabic, say) must not appear raw. Send an ASCII ``filename`` fallback plus
    the RFC 5987 ``filename*`` carrying the full UTF-8 name.
    """
    raw = f"{class_name} {identity.code_label} {identity.session_label}"
    full = "".join(ch if ch.isalnum() or ch in " -_" else "-" for ch in raw).strip()
    ascii_only = "".join(ch for ch in full if ch.isascii())
    fallback = " ".join(ascii_only.split()) or "marks"
    return (
        f"attachment; filename=\"{fallback}.csv\"; filename*=UTF-8''{quote(full + '.csv', safe='')}"
    )


@router.get("/classes/{class_id}/analytics/exams/{exam_key}/marks.csv")
def download_exam_marks(
    class_id: str,
    exam_key: str,
    auth: Auth,
    service: Classes,
    history: History,
    exclusions: Exclusions,
    cells: Cells,
) -> Response:
    """Marks per question for every student in the exam, as CSV."""
    row, roster = _scope(service, auth, class_id)
    summary = _exam(exam_key, row, roster, history, exclusions, cells)
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\n").writerows(csv_rows(summary))
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": _content_disposition(row.name, summary.identity)},
    )


@router.get("/teacher/students/{student_id}/papers/{attempt_id}", response_model=StudentPaperDTO)
def get_student_paper(
    student_id: str, attempt_id: str, auth: Auth, service: Classes, history: History, cells: Cells
) -> StudentPaperDTO:
    """One student's paper for the review-queue layout (frame O1).

    ``reviewReason`` never carries an integrity finding, for any teacher: the review queue is
    where those are shown.
    """
    try:
        visible = _visible_students(service, auth)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    entry = visible.get(student_id)
    if entry is None:
        try:
            exists = service.user_exists(student_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not exists:
            _not_found(f"Unknown student: {student_id}")
        raise HTTPException(
            status_code=403, detail=f"Student {student_id} is not in any of the caller's classes"
        )
    record = next((r for r in history.load(student_id).records if r.attempt_id == attempt_id), None)
    if record is None:
        _not_found(f"No paper {attempt_id} for this student")
    identity = identity_of(record)
    questions = cells.paper_questions(attempt_id)
    # The paper itself stays open to the teacher, unshared or not (it is listed
    # as ``unshared`` on the exam screens). Its review items are a different
    # matter: the queue hides them once the paper is unshared from every one of
    # the caller's classes that rosters the student, so the count does too and
    # never asks for work the queue won't list (#394).
    _, student_classes = visible_rosters(service, auth.user_id, auth.role)
    hidden = attempt_id in cells.unshared_from_all(
        [attempt_id], student_classes.get(entry.student_id, set())
    )
    return StudentPaperDTO(
        studentId=student_id,
        displayName=entry.display_name,
        attemptId=attempt_id,
        title=_title(identity),
        code=identity.code_label,
        session=identity.session_label,
        awardedMarks=record.awarded_marks,
        maximumMarks=record.maximum_marks,
        percentage=record.percentage,
        grade=record.grade,
        recordedAt=record.recorded_at,
        answersToReview=0 if hidden else sum(1 for q in questions if q.review_item_id is not None),
        questions=[
            StudentPaperQuestionDTO(
                questionResultId=q.question_result_id,
                questionId=q.question_id,
                topic=q.topic,
                awarded=q.awarded,
                maximum=q.maximum,
                marksLost=0 if q.not_counted else q.maximum - (q.awarded or 0),
                notCounted=q.not_counted,
                reviewReason=student_safe_review_reason(q.review_reason),
                reviewItemId=q.review_item_id,
                studentAnswer=q.student_answer,
                expectedAnswer=q.expected_answer,
                feedback=q.feedback,
            )
            for q in questions
        ],
    )
