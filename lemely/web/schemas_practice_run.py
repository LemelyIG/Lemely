"""DTOs for the practice-run routes (redesign L3, ``lemely.web.routers.practice_run``).

camelCase on the wire, like ``schemas_practice``. Scheme-point text and the
correct option appear only inside ``check`` for a question whose check is
``checked``, so after the answer is locked. An unchecked question carries no
field shaped like an answer key.
"""

from __future__ import annotations

from typing import Literal

from lemely.web.schemas import ApiModel


class PracticeCheckPointDTO(ApiModel):
    text: str
    verdict: Literal["awarded", "withheld", "unverifiable"]
    note: str | None


class PracticeCheckDTO(ApiModel):
    questionRef: str
    status: Literal["checking", "checked", "failed"]
    awardedMarks: int | None
    maximumMarks: int
    points: list[PracticeCheckPointDTO]
    correctOption: str | None
    feedback: str | None
    needsTeacherReview: bool
    error: Literal["check_failed"] | None
    combo: int
    bestCombo: int
    wonMarks: int


class PracticeRunQuestionDTO(ApiModel):
    questionRef: str
    position: int
    topic: str | None
    questionType: str
    prompt: str
    totalMarks: int
    mcqOptions: list[str] | None
    answerText: str | None
    workingText: str | None
    flagged: bool
    check: PracticeCheckDTO | None


class PracticeRunDTO(ApiModel):
    assignmentId: str
    subjectCode: str
    title: str
    focusTopic: str | None
    includedTopics: list[str]
    submissionStatus: str
    marksToWin: int | None
    totalMarks: int
    questions: list[PracticeRunQuestionDTO]
    combo: int
    bestCombo: int
    wonMarks: int
    resumeIndex: int


class PracticeCheckRequestDTO(ApiModel):
    answerText: str | None = None
    workingText: str | None = None


class PracticeFlagRequestDTO(ApiModel):
    flagged: bool


class PracticeFlagDTO(ApiModel):
    questionRef: str
    flagged: bool


class PracticeTodayDTO(ApiModel):
    practice: bool
    flashcards: bool
    paper: bool


class PracticeMasteryDTO(ApiModel):
    topic: str
    before: float | None
    after: float


class PracticeNextTopicDTO(ApiModel):
    topic: str
    marksLost: int


class PracticeSummaryDTO(ApiModel):
    assignmentId: str
    subjectCode: str
    marked: bool
    awardedMarks: int | None
    maximumMarks: int | None
    marksToWin: int | None
    marksBack: int | None
    bestCombo: int
    xpAwarded: int
    focusTopic: str | None
    includedTopics: list[str]
    questionCount: int
    mastery: PracticeMasteryDTO | None
    nextTopic: PracticeNextTopicDTO | None
    today: PracticeTodayDTO


__all__ = [
    "PracticeCheckDTO",
    "PracticeCheckPointDTO",
    "PracticeCheckRequestDTO",
    "PracticeFlagDTO",
    "PracticeFlagRequestDTO",
    "PracticeMasteryDTO",
    "PracticeNextTopicDTO",
    "PracticeRunDTO",
    "PracticeRunQuestionDTO",
    "PracticeSummaryDTO",
    "PracticeTodayDTO",
]
