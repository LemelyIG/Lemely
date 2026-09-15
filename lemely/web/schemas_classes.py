"""API DTOs for the class-model endpoints (``/api/classes/*``, D3.1).

Request/response models for class CRUD, roster listing, seat-based enrolment,
and the student-facing join-by-code flow. Field names are camelCase to match
the frontend contract, mirroring the other ``schemas_*.py`` modules.
"""

from __future__ import annotations

from pydantic import Field

from lemely.web.schemas import ApiModel


class CreateClassRequestDTO(ApiModel):
    """Create a class owned by the authenticated teacher.

    ``schoolId`` is optional (an independent teacher passes none, per D3.1);
    when supplied the caller must hold a membership in that school.
    """

    name: str
    subjectCode: str | None = None
    schoolId: str | None = None


class UpdateClassRequestDTO(ApiModel):
    """Rename a class and/or change its subject code. Both fields optional."""

    name: str | None = None
    subjectCode: str | None = None


class EnrollStudentRequestDTO(ApiModel):
    """Direct-add an existing, seated student onto a class roster."""

    studentId: str


class JoinClassRequestDTO(ApiModel):
    """A student's self-enrolment request, keyed off the class join code."""

    joinCode: str


class JoinClassResponseDTO(ApiModel):
    """The class a student just joined (or was already enrolled in)."""

    classId: str
    className: str


class RosterEntryDTO(ApiModel):
    """One enrolled student's identity (no analytics — see ``StudentRowDTO``)."""

    studentId: str
    displayName: str


class RosterDTO(ApiModel):
    """Response for ``GET /api/classes/{class_id}/roster``."""

    students: list[RosterEntryDTO]


class GradeCountDTO(ApiModel):
    """One grade's tally in a :class:`SubjectForecastDTO`'s distribution."""

    grade: str
    count: int


class SubjectForecastDTO(ApiModel):
    """Response for ``GET /api/classes/{class_id}/subject-forecast`` (D2c).

    Replaces QuizBuilder's fabricated "predicted class average" with a real
    reading. ``meanPercentage`` is the mean of each enrolled student's latest
    *grade-bearing* paper percentage in ``subjectCode`` (``sampleSize`` of
    them; ``studentCount`` is the full roster, which can be larger).
    ``modalGrade`` is the most frequent grade among that same sample.

    Deliberately NOT a class-level average *predicted grade*: as
    :class:`~lemely.web.schemas_teacher.ClassSummaryDTO`'s docstring puts it,
    "averaging letter grades invents precision the data does not support"
    (D3.12) — there is no such thing as the mean of a B and a D. This DTO
    reports the honest substitute (``meanPercentage``, a real percentage
    mean) plus the full letter-grade distribution (``gradeCounts``) so a
    reader can see the spread themselves, never a synthesised "class grade".
    ``meanPercentage``/``modalGrade`` are ``None`` when ``sampleSize`` is
    zero — no marked papers, no forecast — rather than a fabricated value.
    ``basis`` names the exact computation in one sentence for the UI's
    "based on current predicted grades" eyebrow.
    """

    subjectCode: str
    studentCount: int
    sampleSize: int
    meanPercentage: float | None = None
    modalGrade: str | None = None
    gradeCounts: list[GradeCountDTO] = Field(default_factory=list)
    basis: str


__all__ = [
    "CreateClassRequestDTO",
    "EnrollStudentRequestDTO",
    "GradeCountDTO",
    "JoinClassRequestDTO",
    "JoinClassResponseDTO",
    "RosterDTO",
    "RosterEntryDTO",
    "SubjectForecastDTO",
    "UpdateClassRequestDTO",
]
