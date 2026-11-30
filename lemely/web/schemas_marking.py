"""DTOs for marking progress, the paper check, PDFs and recent uploads (redesign L6)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from lemely.web.schemas_invites import ApiModel

TileStateLiteral = Literal["waiting", "done", "missing", "stopped"]
StageLiteral = Literal["queued", "scheme", "extract", "mark", "done", "no_scheme"]
SessionMonthLiteral = Literal["May/June", "Oct/Nov", "Feb/Mar", "Specimen"]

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


class DetectResultDTO(BaseModel):
    paper: PaperFoundDTO | None
    schemeSource: Literal["own", "official", "none", "unknown"]


class PaperChoiceDTO(ApiModel):
    subjectCode: str = Field(pattern=r"^\d{4}$")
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


class RecentUploadDTO(BaseModel):
    paperId: str
    title: str
    code: str | None
    uploadedAt: datetime
    papers: int
    kind: Literal["queued", "marking", "marked", "stopped", "no_scheme"]
    done: int | None
    total: int | None
    toReview: int | None
    namesNeedYou: int | None  # L12 fills this for class sets
    uploaderName: str | None = None  # set only on a colleague's paper, for a school admin
    results: UploadResultsDTO | None = None  # the uploader's own marked paper only


class RecentUploadsDTO(BaseModel):
    uploads: list[RecentUploadDTO]
