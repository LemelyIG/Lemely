"""API DTOs for ``/api/attempts/...`` (lane L7, S1 result).

No field carries an integrity flag, ``review_reason`` or a per-point verdict.
``schemeText`` is point wording only, and only on a low-confidence loss.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - pydantic needs the runtime type
from typing import Literal

from pydantic import Field, field_validator

from lemely.db.models.challenges import REASON_MAX_CHARS
from lemely.web.schemas import ApiModel

ChallengeStateWire = Literal["open", "kept", "changed"]
ChallengeBlockWire = Literal["already_sent", "no_loss", "pending_teacher", "limit", "no_reviewer"]


class ResultChallengeDTO(ApiModel):
    state: ChallengeStateWire
    sentAt: datetime


class ResultReviewerDTO(ApiModel):
    teacherName: str
    className: str


class ResultQuestionDTO(ApiModel):
    questionResultId: str
    questionId: str
    topic: str | None
    awardedMarks: int
    maxMarks: int
    lostMarks: int
    confidence: float
    feedback: str | None
    schemeText: str | None
    hasCrop: bool
    markerScored: bool
    pendingTeacher: bool
    selfReviewable: bool
    challenge: ResultChallengeDTO | None
    canChallenge: bool
    challengeBlock: ChallengeBlockWire | None
    confirmChallenge: bool
    minReasonChars: int
    needsSchemeTick: bool


class PaperResultDTO(ApiModel):
    attemptId: str
    viewer: Literal["student", "parent"]
    subjectCode: str | None
    subjectName: str | None
    paperNumber: int | None
    paperVariant: int | None
    sessionLabel: str | None
    awardedMarks: int
    maxMarks: int
    percentage: int
    grade: str | None
    #: The sentence shown in place of a grade when the session has none (June 2020).
    gradeNote: str | None
    boundaryEstimated: bool
    nextGrade: str | None
    marksToNextGrade: int | None
    deltaVsLast: int | None
    isFirstPaper: bool
    recordedAt: datetime
    questions: list[ResultQuestionDTO]
    challengeLimit: int
    challengesUsed: int
    reviewer: ResultReviewerDTO | None


class ChallengeRequestDTO(ApiModel):
    reason: str = Field(min_length=1, max_length=REASON_MAX_CHARS)
    comparedWithScheme: bool = False

    @field_validator("reason")
    @classmethod
    def _no_nul(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("reason must not contain NUL characters")
        return value


__all__ = [
    "ChallengeRequestDTO",
    "PaperResultDTO",
    "ResultChallengeDTO",
    "ResultQuestionDTO",
    "ResultReviewerDTO",
]
