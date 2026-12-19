"""DTOs for marking progress, the paper check, PDFs and recent uploads (redesign L6)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from lemely.core.exam_codes import EXAM_SUBJECT_CODE_RE, SessionMonthLabel
from lemely.web.schemas import ApiModel

TileStateLiteral = Literal["waiting", "done", "missing", "stopped"]
StageLiteral = Literal["queued", "scheme", "extract", "mark", "done", "no_scheme", "refused"]
SessionMonthLiteral = SessionMonthLabel

#: The most pages one saved set of crops may describe; a crop's ``page`` is 1..this.
MAX_PAGES = 60


class TileQuestionDTO(BaseModel):
    """One question on the marking board. L12 fills ``blank``; L6 leaves it ``None``."""

    id: str
    state: TileStateLiteral
    blank: bool | None = None


class PaperFoundDTO(BaseModel):
    subjectCode: str
    subjectName: str | None
    paperNumber: int
    variant: int
    sessionMonth: str
    sessionYear: int | None
    code: str  # "0580/42"


LinkStateLiteral = Literal[
    "reading",
    "auto",
    "confirmed",
    "declined",
    "weak",
    "no_match",
    "no_name",
    "no_roster",
    "read_failed",
]


class LinkedStudentDTO(BaseModel):
    studentId: str
    displayName: str


class LinkDTO(BaseModel):
    """Which student a batch paper is linked to; ``student`` only while they are in a class."""

    state: LinkStateLiteral
    student: LinkedStudentDTO | None = None


class MarkingProgressDTO(BaseModel):
    paperId: str
    status: Literal["pending", "processing", "complete", "failed"]
    stage: StageLiteral | None
    lost: bool
    questions: list[TileQuestionDTO]
    done: int
    total: int | None
    etaSeconds: int | None
    paper: PaperFoundDTO | None
    error: str | None
    missingPages: list[int]
    link: LinkDTO | None = None  # the uploader's own batch paper only
    attemptId: str | None = None  # a student's finished run: the result it opened


class DetectResultDTO(BaseModel):
    paper: PaperFoundDTO | None
    schemeSource: Literal["own", "official", "none", "unknown"]
    #: Set when the paper is outside the subject's window (too old, or no public scheme yet):
    #: the sentence to show instead of "no mark scheme", and the run is refused if started.
    refusal: str | None = None


class PaperChoiceDTO(ApiModel):
    #: Cambridge's four digits or a Pearson code (4MA1, 4WM): the codes ``ExamMetadata`` stores.
    subjectCode: str = Field(pattern=rf"^(?:{EXAM_SUBJECT_CODE_RE.pattern})$")
    paperNumber: int = Field(ge=1, le=9)
    variant: int = Field(ge=1, le=9)
    sessionMonth: SessionMonthLiteral
    sessionYear: int | None = Field(default=None, ge=2000, le=2100)


class PageCropDTO(BaseModel):
    """A saved crop: four corners as fractions of the photo (TL, TR, BR, BL) plus rotation."""

    page: int = Field(ge=1, le=MAX_PAGES)
    corners: list[tuple[float, float]] = Field(min_length=4, max_length=4)
    rotation: Literal[0, 90, 180, 270] = 0

    @field_validator("corners")
    @classmethod
    def _inside_photo(cls, value: list[tuple[float, float]]) -> list[tuple[float, float]]:
        for x, y in value:
            if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                raise ValueError("corners must be fractions between 0 and 1")
        return value


class UploadResultsDTO(BaseModel):
    """Where a marked upload's results live: a class exam, or one student's paper."""

    kind: Literal["class_exam", "student_paper"]
    classId: str | None
    examKey: str | None
    studentId: str | None
    attemptId: str | None


class ClassResultDTO(BaseModel):
    classId: str
    className: str
    examKey: str
    papers: int


class RecentUploadDTO(BaseModel):
    paperId: str
    title: str
    code: str | None
    uploadedAt: datetime
    papers: int
    kind: Literal["queued", "marking", "marked", "stopped", "no_scheme", "refused"]
    done: int | None
    total: int | None
    toReview: int | None
    namesNeedYou: int | None  # L12 fills this for class sets
    readyToRelease: int | None = None  # finished and linked papers; the uploader's own batch only
    uploaderName: str | None = None  # set only on a colleague's paper, for a school admin
    results: UploadResultsDTO | None = None  # the uploader's own marked paper only
    batchId: str | None = None  # None only for a paper uploaded before batches
    link: LinkDTO | None = None  # a single-paper batch, for the uploader only
    released: bool | None = None  # the uploader's own batch only
    notShown: bool = False  # a released, linked, finished paper the student cannot see yet
    classResults: list[ClassResultDTO] = []  # the uploader's released batch only


class RecentUploadsDTO(BaseModel):
    uploads: list[RecentUploadDTO]


class StudentOptionDTO(BaseModel):
    studentId: str
    displayName: str
    className: str
    suggested: bool


class StudentOptionsDTO(BaseModel):
    """A paper's link and the roster to choose from: suggestions first, then the rest by name."""

    link: LinkDTO
    options: list[StudentOptionDTO]


class SetStudentBody(ApiModel):
    """The teacher's choice: a student, or ``null`` to decline linking."""

    studentId: str | None

    @field_validator("studentId")
    @classmethod
    def _is_a_uuid(cls, value: str | None) -> str | None:
        if value is not None:
            uuid.UUID(value)  # a malformed id is a 422
        return value


class BatchCreatedDTO(BaseModel):
    batchId: str


class BatchPaperDTO(BaseModel):
    paperId: str
    status: Literal["pending", "processing", "complete", "failed"]
    link: LinkDTO | None
    released: bool  # the student can see this paper's marking
    notShown: bool  # it should be visible but the copy was never written


class BatchDTO(BaseModel):
    batchId: str
    released: bool
    releasedAt: str | None
    papers: list[BatchPaperDTO]
    namesNeedYou: int
    readyToRelease: int
    classResults: list[ClassResultDTO]  # the uploader's released batch only, else []
