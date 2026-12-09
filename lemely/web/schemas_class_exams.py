"""DTOs for the teacher papers screens: class exams, spread, heatmap (redesign L8)."""

from __future__ import annotations

from pydantic import Field

from lemely.web.schemas import ApiModel


class GradeCountDTO(ApiModel):
    grade: str
    count: int


class ClassExamTileDTO(ApiModel):
    """One exam tile (frame E3)."""

    examKey: str
    title: str
    code: str
    session: str
    paperCount: int
    unsharedCount: int
    average: int | None = None
    gradeCounts: list[GradeCountDTO] = Field(default_factory=list)
    answersToReview: int = 0
    latestRecordedAt: str


class ClassExamListDTO(ApiModel):
    classId: str
    className: str
    studentCount: int
    exams: list[ClassExamTileDTO] = Field(default_factory=list)


class ExamQuestionDTO(ApiModel):
    questionId: str
    topic: str | None = None
    maximumMarks: int
    averagePercent: int
    blankCount: int
    notCounted: bool = Field(default=False, exclude_if=lambda value: not value)
    """No shared paper counts this optional question, so ``averagePercent`` means nothing."""


class ExamStudentDTO(ApiModel):
    studentId: str
    displayName: str
    attemptId: str
    awardedMarks: int
    maximumMarks: int
    percentage: float
    grade: str
    deltaPercent: int | None = None
    unshared: bool
    recordedAt: str


class HeatmapCellValueDTO(ApiModel):
    questionId: str
    awarded: int | None = None
    maximum: int
    questionResultId: str
    notCounted: bool = Field(default=False, exclude_if=lambda value: not value)


class HeatmapRowDTO(ApiModel):
    studentId: str
    attemptId: str
    cells: list[HeatmapCellValueDTO] = Field(default_factory=list)


class ClassExamDTO(ApiModel):
    """The exam screen (X5, X6, F_X7, Z_exam_sparse)."""

    classId: str
    className: str
    studentCount: int
    examKey: str
    title: str
    code: str
    session: str
    paperCount: int
    unsharedCount: int
    average: int | None = None
    highest: int | None = None
    lowest: int | None = None
    gradeCounts: list[GradeCountDTO] = Field(default_factory=list)
    heatmapReady: bool
    heatmapMinPapers: int
    answersToReview: int = 0
    questions: list[ExamQuestionDTO] = Field(default_factory=list)
    students: list[ExamStudentDTO] = Field(default_factory=list)
    heatmap: list[HeatmapRowDTO] = Field(default_factory=list)


class ExamAnswerDTO(ApiModel):
    studentId: str
    displayName: str
    attemptId: str
    questionResultId: str
    awarded: int | None = None
    maximum: int
    studentAnswer: str | None = None
    reviewItemId: str | None = None


class ExamQuestionAnswersDTO(ApiModel):
    """Every shared answer to one question (tap a column / See answers)."""

    examKey: str
    questionId: str
    topic: str | None = None
    maximumMarks: int
    averagePercent: int
    notCounted: bool = Field(default=False, exclude_if=lambda value: not value)
    answers: list[ExamAnswerDTO] = Field(default_factory=list)


class StudentPaperQuestionDTO(ApiModel):
    questionResultId: str
    questionId: str
    notCounted: bool = Field(default=False, exclude_if=lambda value: not value)
    topic: str | None = None
    awarded: int | None = None
    maximum: int
    marksLost: int
    reviewReason: str | None = None
    reviewItemId: str | None = None
    studentAnswer: str | None = None
    expectedAnswer: str | None = None
    feedback: str | None = None


class StudentPaperDTO(ApiModel):
    """One student's paper in the review-queue layout (frame O1)."""

    studentId: str
    displayName: str
    attemptId: str
    title: str
    code: str
    session: str
    awardedMarks: int
    maximumMarks: int
    percentage: float
    grade: str
    recordedAt: str
    answersToReview: int
    questions: list[StudentPaperQuestionDTO] = Field(default_factory=list)
