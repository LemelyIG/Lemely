"""DTOs for the practice-run routes (redesign L3, ``lemely.web.routers.practice_run``).

camelCase on the wire, like ``schemas_practice``. The run payload carries no
field shaped like an answer key: the set is marked once, at submit.
"""

from __future__ import annotations

from lemely.web.schemas import ApiModel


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
    resumeIndex: int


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
    xpAwarded: int
    focusTopic: str | None
    includedTopics: list[str]
    questionCount: int
    mastery: PracticeMasteryDTO | None
    nextTopic: PracticeNextTopicDTO | None
    today: PracticeTodayDTO


__all__ = [
    "PracticeFlagDTO",
    "PracticeFlagRequestDTO",
    "PracticeMasteryDTO",
    "PracticeNextTopicDTO",
    "PracticeRunDTO",
    "PracticeRunQuestionDTO",
    "PracticeSummaryDTO",
    "PracticeTodayDTO",
]
