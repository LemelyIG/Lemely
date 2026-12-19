"""Student portal (results + study) endpoints.

Router owned by the student-portal worker. Endpoints are added here without
touching ``app.py`` — the app factory already mounts this router.

**Data provenance.** Every response is computed from real core logic and the
:class:`~lemely.io.history_store.HistoryStore`: cross-paper aggregation via
:mod:`lemely.core.analytics`, grade + boundary resolution via
:mod:`lemely.io.grade_boundaries`, and integrity via
:mod:`lemely.core.plagiarism` / :mod:`lemely.io.integrity`. Study-plan
scheduling and onboarding are **not** here: they live on
:mod:`lemely.web.routers.study_plan` (``/api/student/study-plan``, persisted
per ISO week) and :mod:`lemely.web.routers.me` (``/api/me/student-profile*``)
since P4.10 chunk D retired this router's superseded ``/student/plan`` pair and
``/student/onboarding`` (D4.22).
Where a frontend field has *no* backing data source (leaderboard peers, streak
history beyond recorded-paper days, marketing copy, or the per-question detail
that history records do not persist), the response returns a typed-neutral
default (``""`` / ``0`` / ``[]``) rather than the mock's demo numbers. Each
converter docstring calls out which fields are data-backed vs structurally empty.
"""

from __future__ import annotations

import tempfile
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, NoReturn

import anyio
import structlog
from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Response, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy.exc import SQLAlchemyError

# WeaknessReport and HistoryStoreProtocol stay as runtime imports (noqa: TC001):
# FastAPI dependency injection and the response converters resolve their
# annotations at call time, so they cannot move into a TYPE_CHECKING block.
from lemely.auth.mirror import UserMirror
from lemely.core.analytics import aggregate_weaknesses_from_history
from lemely.core.at_risk import AtRiskReason, assess_at_risk
from lemely.core.history import (
    HistoryStoreProtocol,
    PaperRecord,
    StudentHistory,
    grade_bearing,
    is_grade_bearing,
    is_paper,
)
from lemely.core.loose_schemas import MarkScheme
from lemely.core.metered_actions import MeteredAction
from lemely.core.object_keys import SCHEME_OBJECT_NAME, holds_own_scheme_key, sibling_scheme_key
from lemely.core.rounding import exact_percent, percent_of, round_half_up
from lemely.core.schemas import ExamMetadata, WeaknessReport
from lemely.db.attempt_repo import AttemptRepository, UploadDeletedError
from lemely.db.catalogue_repo import (
    PAPER_UNIDENTIFIED_MESSAGE,
    CatalogueService,
    PaperRefusedError,
)
from lemely.db.class_repo import ClassService, JoinCodeError
from lemely.db.history_repo import DbHistoryStore
from lemely.db.invite_repo import (
    MAX_LIVE_PARENT_LINKS,
    InviteError,
    InviteLimitReachedError,
    InviteNotFoundError,
    InviteService,
)
from lemely.db.marking_progress_repo import MarkingProgressRepository
from lemely.db.models import Invite
from lemely.db.models.enums import NotificationType, Role, UploadStatus, XpSource
from lemely.db.notification_repo import NotificationService
from lemely.db.parent_repo import ParentLinkService
from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
from lemely.db.student_profile_repo import StudentProfileService, SubjectEnrolmentRow
from lemely.db.teacher_team_repo import TeamError
from lemely.db.upload_repo import (
    IDEMPOTENCY_KEY_WINDOW,
    RunClaimLostError,
    StudentUploadRepository,
    UploadRun,
)
from lemely.db.xp_repo import UserZoneReader, XpService, civil_date_in_zone
from lemely.io.det.profiles import get_profile
from lemely.io.fin4_scheme_parser import Fin4MarkSchemeParser
from lemely.io.gemini import GeminiClient, paid_call_guard, script_cost_scope
from lemely.io.grade_boundaries import GradeBoundaryStore
from lemely.io.parsers import ChainedMarkSchemeParser
from lemely.io.rasterise import ScanRenderFailedError
from lemely.io.scan_limits import ScanRejectedError
from lemely.io.scan_metadata import ScanMetadataExtractor
from lemely.io.scan_render import RenderRefused
from lemely.io.scheme_parse import (
    SchemeReadFailedError,
    WorkerSchemeIdentity,
    WorkerSchemeParser,
)
from lemely.io.storage import StorageBackend, StorageObjectNotFoundError
from lemely.runtime.config import Settings, llm_key_configured
from lemely.runtime.errors import (
    PaidCallGuardError,
    ParseError,
    RunStopError,
    SchemeStructureRefused,
)
from lemely.web.deps import (
    AuthContext,
    get_attempt_repo,
    get_catalogue_service,
    get_class_service,
    get_gemini_client,
    get_history_store,
    get_invite_service,
    get_notification_service,
    get_parent_link_service,
    get_push_transport,
    get_scheme_corpus_repo,
    get_settings,
    get_storage_backend,
    get_student_profile_service,
    get_student_upload_repo,
    get_user_mirror,
    get_user_zone_reader,
    get_xp_service,
    require_role,
    require_verified_email,
)
from lemely.web.notify import notify_safely
from lemely.web.parent_instant_emails import notify_parents_of_marked_paper

# NotificationTransport is a **runtime** import for the same reason as the two
# above: FastAPI resolves every ``Annotated[...]`` parameter through pydantic,
# and with ``from __future__ import annotations`` a type-checking-only name
# leaves an unresolvable ForwardRef that raises PydanticUserError on the
# route's *first request* rather than at import (P5.6 chunk C1).
from lemely.web.push import NotificationTransport
from lemely.web.result_dto import build_result_dto, result_header_fields
from lemely.web.routers.invites import parent_link_change_notices, tutor_class_join_notices
from lemely.web.schemas import question_to_dto
from lemely.web.schemas_classes import JoinClassRequestDTO, JoinClassResponseDTO
from lemely.web.schemas_parent import (
    LinkedParentDTO,
    ParentCodeDTO,
    ParentInviteLinkDTO,
    ParentInvitesDTO,
    ParentLinkListDTO,
)
from lemely.web.schemas_student import (
    ConfidenceSummaryDTO,
    CorrectRequest,
    MomentumDTO,
    MomentumPointDTO,
    OverviewDTO,
    PaperBarDTO,
    PaperBreakdownDTO,
    PaperHistoryRowDTO,
    ResultDTO,
    StandingsDTO,
    StudentUploadResponse,
    SubjectDTO,
    SubjectHeaderDTO,
    SubjectRankDTO,
    SubjectRowDTO,
    TopicTileDTO,
    UploadRunDTO,
    VizColor,
    WeakThreadDTO,
)
from lemely.web.schemas_tutoring import ClassAccessDTO, ClassAccessItemDTO
from lemely.web.services.grading import (
    BindingHeldError,
    ensure_binding_allows_marking,
    extract_answers,
    grade_paper,
)
from lemely.web.services.marking_progress import (
    ProgressRecorder,
    get_marking_progress_repo,
    parse_page_crops,
)
from lemely.web.sse import SSE_HEADERS
from lemely.web.subject_paths import (
    attempt_dto,
    goal_line,
    marks_to_win,
    paper_code_label,
    session_label,
)
from lemely.web.team_http import team_error_to_http
from lemely.web.tutoring_http import NO_STORE
from lemely.web.tutoring_notify import send_after_commit
from lemely.web.upload_utils import (
    IDEMPOTENCY_KEY_RE,
    check_scan_geometry,
    check_upload_cap,
    scan_object_name,
)
from lemely.web.usage import (
    USAGE_BLOCKED_MESSAGE,
    UsageBlocked,
    UsageMeter,
    get_usage_meter,
    request_from_auth,
)
from lemely.web.xp_awards import award_xp_safely

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from sqlalchemy.orm import Session
    from starlette.responses import ContentStream
    from starlette.types import Receive, Scope, Send

router = APIRouter(prefix="/api")

log = structlog.get_logger(__name__)

#: What the browser is told when a marking run fails for a reason that is not a failure
#: the student can act on (a database error, a bug, an upstream outage). The exception's
#: own text can quote SQL and its parameters, so it goes to the log and never the stream.
MARKING_FAILED_MESSAGE = "Something went wrong while marking this paper. Please try again."
#: The warning sent when reading the scan's exam details fails; marking carries on without them.
METADATA_DETECTION_FAILED_MESSAGE = "Could not detect scan metadata"
#: Failures whose ``str()`` is written for the student (what was wrong with the scan and
#: what to do about it), so the error frame carries it. Every other exception is shown
#: :data:`MARKING_FAILED_MESSAGE`. ``UploadDeletedError``, ``BindingHeldError`` and
#: ``PaperRefusedError`` have their own handlers in the run.
_STUDENT_FACING_ERRORS: tuple[type[Exception], ...] = (
    ScanRejectedError,
    RenderRefused,
    ScanRenderFailedError,
    SchemeReadFailedError,
)

#: Notification-body wording per at-risk reason (P5.6 chunk C2c, D5.11 §5).
#: Deliberately **not** ``AtRiskFlag.summary``, which renders the evidence —
#: percentages, predicted grades, a target — and is written for the teacher's
#: at-risk view where that evidence appears with its confidence intact. A
#: notification body reaches a lock screen, so it names the *reason* and sends
#: the reader to the surface that can show them the rest.
#: ``INACTIVE`` is included for completeness of the mapping even though rule 3
#: cannot fire at this seam (D5.11 §2) — a map missing a case is a KeyError
#: waiting for the day a scheduler exists.
AT_RISK_REASON_LABELS: dict[AtRiskReason, str] = {
    AtRiskReason.DECLINING_TREND: "Recent papers show a declining trend.",
    AtRiskReason.BELOW_TARGET: "Tracking below their target grade.",
    AtRiskReason.INACTIVE: "No activity recorded for a while.",
}

# ── Shared helpers ────────────────────────────────────────────────────────────


def _bar_color(pct: float) -> VizColor:
    """Map an accuracy/score percentage onto the shared viz palette."""
    if pct >= 80.0:
        return "ok"
    if pct >= 70.0:
        return "accent"
    return "warn"


def _grade_for(percentage: float, boundaries: dict[str, float]) -> str:
    """Return the highest grade whose boundary ``percentage`` clears, else ``U``."""
    for grade, threshold in sorted(boundaries.items(), key=lambda kv: kv[1], reverse=True):
        if percentage >= threshold:
            return grade
    return "U"


def _weak_threads(weaknesses: WeaknessReport, *, limit: int | None = None) -> list[WeakThreadDTO]:
    """Convert weak areas into accuracy-bar DTOs (data-backed).

    Sorted weakest-first; ``acc``/``width`` come from each area's accuracy.
    """
    areas = sorted(weaknesses.weak_areas, key=lambda a: a.accuracy)
    if limit is not None:
        areas = areas[:limit]
    threads: list[WeakThreadDTO] = []
    for area in areas:
        pct = round_half_up(area.accuracy * 100.0)
        threads.append(
            WeakThreadDTO(topic=area.topic, acc=f"{pct}%", width=pct, color=_bar_color(pct))
        )
    return threads


def _subject_records(history: StudentHistory, code: str) -> list[tuple[int, PaperRecord]]:
    """Return ``(original_index, record)`` pairs for one subject, oldest-first.

    ``original_index`` is the record's position in the FULL, unfiltered
    ``history.records`` list — the same addressing scheme
    ``GET /student/result/{paper_id}`` uses — not a position in this
    subject-filtered subset. Callers that only need the records (not the
    index) can drop the first element of each pair.
    """
    return [(i, r) for i, r in enumerate(history.records) if r.metadata.subject_code == code]


def _momentum(records: list[PaperRecord]) -> MomentumDTO:
    """Build the momentum series from recorded-paper percentages (data-backed).

    One point per grade-bearing paper, oldest first, each carrying its own
    ``recorded_at`` and its percentage exactly as recorded. Returns no points
    at all when fewer than two papers exist (a line needs at least two), which
    is the condition the frontend's empty state keys off directly.

    Filters to grade-bearing records itself rather than trusting each caller to
    do it (``docs/quiz-model.md`` §5) — this is a percentage-over-time claim,
    and one quiz scoring 40% on a hard topic would draw a dive in a line the
    student reads as "my papers are getting worse".

    **No coordinate transform lives here any more.** See :class:`MomentumDTO`
    for what this used to emit and the two defects that came with it; the short
    version is that a backend which renders SVG paths is a backend that has to
    guess the viewbox, the axis range and the clipping behaviour of a component
    it cannot see.
    """
    papers = grade_bearing(records)
    if len(papers) < 2:
        return MomentumDTO(points=[])
    return MomentumDTO(
        points=[MomentumPointDTO(recordedAt=r.recorded_at, percentage=r.percentage) for r in papers]
    )


def _subjects(
    history: StudentHistory, enrolments: dict[str, SubjectEnrolmentRow]
) -> list[SubjectRowDTO]:
    """Aggregate history into per-subject Overview rows (data-backed).

    ``pct`` is the mark-weighted mean across the subject's papers; ``trend`` is
    the percentage delta between the first and last recorded paper; ``grade``
    resolves against real boundaries. ``name`` is a real human name resolved
    via :func:`get_profile`, falling back to the raw code for a subject
    outside the three the build supports (never invented — mirrors
    ``lemely.web.routers.parent._subject_name``). ``qualificationLevel``
    comes from the student's enrolment for this subject, when one exists;
    ``None`` for a subject with recorded papers but no formal enrolment.
    ``detail`` reports the paper count only.

    Grade-bearing records only (``docs/quiz-model.md`` §5): every number on
    this row — the mark-weighted mean, the first-to-last delta, and a grade
    resolved against real CAIE boundaries — is a paper claim. A quiz total
    folded into that weighted mean would move a student's forecast grade with
    marks the boundaries were never drawn for. A subject the student has only
    quizzed produces no row, which is honest: they have no standing in it yet.
    """
    by_code: dict[str, list[PaperRecord]] = {}
    for record in grade_bearing(history.records):
        by_code.setdefault(record.metadata.subject_code, []).append(record)

    # Built after the grouping, and only when the grouping found something.
    # `GradeBoundaryStore()` reads `component_thresholds` eagerly and raises
    # `EmptyGradeBoundaryStoreError` against an un-ingested table, so building
    # it first made a student with no papers — who resolves no grade at all —
    # depend on a table their screen never reads.
    if not by_code:
        return []
    boundary_store = GradeBoundaryStore()

    rows: list[SubjectRowDTO] = []
    for code, records in sorted(by_code.items()):
        awarded = sum(r.awarded_marks for r in records)
        maximum = sum(r.maximum_marks for r in records)
        exact = exact_percent(awarded, maximum)
        pct = percent_of(awarded, maximum)
        boundaries, _ = boundary_store.resolve(records[-1].metadata)
        # The difference of the two shown percents, so "+N" matches the rows under it.
        delta = round_half_up(records[-1].percentage) - round_half_up(records[0].percentage)
        enrolment = enrolments.get(code)
        rows.append(
            SubjectRowDTO(
                code=code,
                name=get_profile(code).name or code,
                qualificationLevel=(
                    enrolment.qualification_level.value
                    if enrolment and enrolment.qualification_level
                    else None
                ),
                detail=f"{len(records)} papers corrected",
                pct=pct,
                papers=len(records),
                trend=f"{'+' if delta >= 0 else ''}{delta}",
                grade=_grade_for(exact, boundaries),
                barColor=_bar_color(pct),
                trendUp=delta >= 0,
            )
        )
    return rows


# ── Overview ──────────────────────────────────────────────────────────────────


@router.get("/student/overview", response_model=OverviewDTO)
def student_overview(
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    history_store: Annotated[HistoryStoreProtocol, Depends(get_history_store)],
    mirror: Annotated[UserMirror, Depends(get_user_mirror)],
    profile_service: Annotated[StudentProfileService, Depends(get_student_profile_service)],
) -> OverviewDTO:
    """Return the student Overview: subject rows, global weak threads, momentum.

    All fields are data-backed from the caller's :class:`StudentHistory` and
    :mod:`lemely.core.analytics`. ``forecast`` is the space-joined per-subject
    predicted grades; ``weakGlobal`` is the top weak topics folded across every
    paper. ``studentName`` is the mirrored ``public.users`` row's
    ``display_name``, falling back to ``email`` (same convention as
    :func:`lemely.db.quiz_taking_repo._display_name`) rather than the raw
    ``auth.user_id`` — a student greeted by their own UUID is what this used
    to do before a name store existed. ``auth.user_id`` is a real UUID for
    every token this route ever sees in production (``require_role`` only
    admits tokens minted against the real auth service); the malformed-id
    handling below only ever fires for hermetic tests that key
    :class:`~lemely.core.history.StudentHistory` by a friendly string id, and
    falls back to the same typed-neutral defaults this router uses elsewhere
    (no enrolments, no mirrored name) rather than a 500.
    ``profile_service.list_enrolments`` internally rejects a non-UUID id with
    ``ValueError`` (:meth:`StudentProfileService._as_uuid`); that is caught
    here so a malformed id degrades to no enrolments instead of a 500.
    ``mirror.get_by_id`` needs a real :class:`uuid.UUID` object rather than
    raising on a bad one, so its guard parses ``auth.user_id`` up front and
    skips the lookup entirely when it isn't a UUID.
    """
    history = history_store.load(auth.user_id)
    try:
        enrolments = {e.subject_code: e for e in profile_service.list_enrolments(auth.user_id)}
    except ValueError:
        enrolments = {}
    subjects = _subjects(history, enrolments)
    weaknesses = aggregate_weaknesses_from_history(history)
    student_name = ""
    try:
        user_id = uuid.UUID(auth.user_id)
    except ValueError:
        user_id = None
    if user_id is not None:
        user = mirror.get_by_id(user_id)
        if user is not None:
            student_name = user.display_name or user.email
    return OverviewDTO(
        studentName=student_name,
        forecast=" ".join(row.grade for row in subjects),
        subjects=subjects,
        weakGlobal=_weak_threads(weaknesses, limit=6),
        momentum=_momentum(history.records),
    )


# ── Subject ───────────────────────────────────────────────────────────────────


@router.get("/student/subject/{code}", response_model=SubjectDTO)
def student_subject(
    code: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    history_store: Annotated[HistoryStoreProtocol, Depends(get_history_store)],
    profile_service: Annotated[StudentProfileService, Depends(get_student_profile_service)],
) -> SubjectDTO:
    """Return one subject's papers breakdown, topic map, and paper history.

    Data-backed: per-paper breakdown bars (percentage per recorded paper),
    weighted mean, predicted grade + boundary, per-topic accuracy tiles, and the
    paper-history table. 404 when the student has no papers for ``code``.
    Each paper also carries its attempts in marks and its own A* line
    (redesign L2).

    Every number here except the topic map is a paper claim, so the paper
    surfaces read grade-bearing records only (``docs/quiz-model.md`` §5) —
    otherwise a quiz would open a bogus "Paper 1" breakdown card (1/1 is the
    synthetic paper identity the marking call needed) and drag the weighted
    mean the forecast grade is resolved from. ``topicMap`` deliberately keeps
    *all* of the subject's records, quizzes included: a weakness is a weakness
    whatever revealed it, and a topic quiz is precisely the kind of evidence
    that map exists to show.
    """
    history = history_store.load(auth.user_id)
    all_subject_records = _subject_records(history, code)
    if not all_subject_records:
        raise HTTPException(status_code=404, detail=f"No history for subject {code}")
    # Index-preserving: ``_subject_records`` pairs each record with its position
    # in the FULL history list, which is how ``GET /student/result/{id}``
    # addresses it — filtering the pairs keeps those ids correct.
    indexed_records = [(i, r) for i, r in all_subject_records if is_grade_bearing(r)]
    records = [record for _, record in indexed_records]
    if not records:
        raise HTTPException(status_code=404, detail=f"No papers for subject {code}")

    boundary_store = GradeBoundaryStore()
    awarded = sum(r.awarded_marks for r in records)
    maximum = sum(r.maximum_marks for r in records)
    exact = exact_percent(awarded, maximum)
    pct = percent_of(awarded, maximum)
    boundaries, _ = boundary_store.resolve(records[-1].metadata)
    delta = round_half_up(records[-1].percentage) - round_half_up(records[0].percentage)

    # One breakdown per distinct paper number. Each attempt keeps its FULL-history
    # index (the result route's address); each paper resolves its own boundary
    # from its latest attempt, so Paper 2 and Paper 4 get their own A* lines.
    by_paper: dict[int, list[tuple[int, PaperRecord]]] = {}
    for index, record in indexed_records:
        by_paper.setdefault(record.metadata.paper_number, []).append((index, record))

    breakdowns: list[PaperBreakdownDTO] = []
    for paper_number, indexed_attempts in sorted(by_paper.items()):
        attempts = [record for _, record in indexed_attempts]
        bars = [
            PaperBarDTO(
                value=round_half_up(a.percentage),
                label=f"p{i + 1}",
                highlight=i == len(attempts) - 1,
            )
            for i, a in enumerate(attempts)
        ]
        mean_pct = round_half_up(sum(a.percentage for a in attempts) / len(attempts))
        latest = attempts[-1]
        paper_boundaries, paper_source = boundary_store.resolve(latest.metadata)
        goal = goal_line(paper_boundaries, paper_source, latest.metadata, latest.maximum_marks)
        breakdowns.append(
            PaperBreakdownDTO(
                title=f"Paper {paper_number}",
                sub=f"{latest.maximum_marks} marks",
                mean=f"{mean_pct}%",
                boundary=f"{goal.grade} line {goal.marks}/{goal.outOf}" if goal else "",
                position=f"{latest.awarded_marks}/{latest.maximum_marks} - {latest.grade}",
                positionOk=latest.grade in {"A*", "A", "B"},
                bars=bars,
                paperNumber=paper_number,
                outOf=latest.maximum_marks,
                goal=goal,
                attempts=[attempt_dto(index, record) for index, record in indexed_attempts],
            )
        )

    weaknesses = _subject_weaknesses([record for _, record in all_subject_records])
    to_win = marks_to_win(records)
    topic_map = [
        TopicTileDTO(
            name=area.topic,
            acc=f"{round_half_up(area.accuracy * 100.0)}%",
            color=_bar_color(round_half_up(area.accuracy * 100.0)),
            weak=area.accuracy < 0.70,
            accuracy=round_half_up(area.accuracy * 100.0),
            marksToWin=to_win.get(area.topic, 0),
        )
        for area in sorted(weaknesses.weak_areas, key=lambda a: a.accuracy)
    ]

    # Per-question evidence exists only in the relational store, and the store
    # scopes the read to this student, so an id that is not theirs is never read.
    evidence = (
        history_store.review_summaries(
            auth.user_id, [r.attempt_id for _, r in indexed_records if r.attempt_id]
        )
        if isinstance(history_store, DbHistoryStore)
        else {}
    )

    def _evidence(record: PaperRecord) -> tuple[ConfidenceSummaryDTO | None, int]:
        found = evidence.get(record.attempt_id or "")
        if found is None:
            return None, 0
        summary = ConfidenceSummaryDTO(
            scored=found.scored, uncertain=found.uncertain, needsReview=found.needs_review
        )
        return summary, found.corrected

    paper_history: list[PaperHistoryRowDTO] = []
    for index, record in reversed(indexed_records):
        confidence, corrected = _evidence(record)
        paper_history.append(
            PaperHistoryRowDTO(
                id=str(index),
                paper=_paper_label(record),
                note="",
                marks=f"{record.awarded_marks}/{record.maximum_marks}",
                pct=f"{round_half_up(record.percentage)}%",
                grade=record.grade,
                gradeColor=_bar_color(round_half_up(record.percentage)),
                tab=f"p{record.metadata.paper_number}",
                awarded=record.awarded_marks,
                maximum=record.maximum_marks,
                recordedAt=record.recorded_at,
                paperNumber=record.metadata.paper_number,
                label=paper_code_label(record.metadata),
                variant=record.metadata.paper_variant,
                session=session_label(record.metadata),
                confidence=confidence,
                teacherCorrected=corrected,
            )
        )

    try:
        enrolments = profile_service.list_enrolments(auth.user_id)
    except ValueError:
        enrolments = []
    enrolment = next((e for e in enrolments if e.subject_code == code), None)
    header = SubjectHeaderDTO(
        name=get_profile(code).name or code,
        code=code,
        qualificationLevel=(
            enrolment.qualification_level.value
            if enrolment and enrolment.qualification_level
            else None
        ),
        intro=f"{len(records)} papers corrected.",
        forecast=_grade_for(exact, boundaries),
        weightedMean=str(pct),
        weightedMeanDelta=f"{'+' if delta >= 0 else ''}{delta} since first paper",
    )

    return SubjectDTO(
        header=header,
        papersBreakdown=breakdowns,
        topicMap=topic_map,
        paperHistory=paper_history,
    )


def _subject_weaknesses(records: list[PaperRecord]) -> WeaknessReport:
    """Fold one subject's records into an aggregate WeaknessReport (data-backed)."""
    return aggregate_weaknesses_from_history(
        StudentHistory(student_id=records[0].student_id if records else "unknown", records=records)
    )


def _paper_label(record: PaperRecord) -> str:
    """Human paper label from metadata, e.g. ``0625/12 - 2020``."""
    m = record.metadata
    year = f" - {m.session_year}" if m.session_year is not None else ""
    return f"{m.subject_code}/{m.paper_number}{m.paper_variant}{year}"


# ── Paper result (flagship) ───────────────────────────────────────────────────


@router.get("/student/result/{paper_id}", response_model=ResultDTO)
def student_result(
    paper_id: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    history_store: Annotated[HistoryStoreProtocol, Depends(get_history_store)],
) -> ResultDTO:
    """Return the flagship per-paper result for ``paper_id``.

    ``paper_id`` is either an attempt id (a UUID, the stable address: a finished marking run
    opens its result by it) or a record's position in the student's history (``"0"`` = first
    recorded), which the history lists and notifications still link by. Both look only in the
    caller's own history, so another student's attempt id is the same 404 as an unknown one.

    Data-backed: awarded/max/pct/grade and the boundary rail (rail position from percentage;
    ``railFoot`` from the resolved A-boundary). **Structurally empty:** ``theory`` and
    ``integrity`` — history records persist totals, weak-areas and metadata only, not the
    per-question answers/mark-scheme points that theory marking and the plagiarism check
    require. Those lists are populated by the ``/correct`` SSE flow which holds a live
    :class:`CorrectionResult`; they are empty here by construction.

    ``attemptId`` is data-backed but nullable by store: the Postgres-backed
    store carries the attempt's id, and the JSON file store has no attempts
    table to point at, so it is ``None`` there. A null is what tells the
    frontend there is no per-question detail to fetch for this record. (The file store
    therefore opens by position only.)
    """
    history = history_store.load(auth.user_id)
    not_found = HTTPException(status_code=404, detail=f"No paper {paper_id}")
    try:
        index = int(paper_id)
    except ValueError:
        attempt_id = _attempt_id(paper_id)
        record = (
            next((r for r in history.records if r.attempt_id == attempt_id), None)
            if attempt_id is not None
            else None
        )
        if record is None:
            raise not_found from None
        return build_result_dto(record)
    # ``paper_id`` is a forward position; a negative value must 404 rather than
    # silently wrap to a tail record (Python's negative indexing).
    if index < 0 or index >= len(history.records):
        raise not_found
    return build_result_dto(history.records[index])


def _attempt_id(value: str) -> str | None:
    """``value`` as the canonical attempt id string the history carries, or ``None``."""
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


# ── Upload a scan (self-mark ingest) ──────────────────────────────────────────


@router.post("/student/uploads", response_model=StudentUploadResponse)
async def student_upload(
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    settings: Annotated[Settings, Depends(get_settings)],
    upload_repo: Annotated[StudentUploadRepository, Depends(get_student_upload_repo)],
    storage_backend: Annotated[StorageBackend, Depends(get_storage_backend)],
    scan: Annotated[UploadFile, File()],
    mark_scheme: Annotated[UploadFile | None, File()] = None,
    crops: Annotated[str | None, Form()] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> StudentUploadResponse:
    """Persist a student's scanned paper (+ optional mark scheme) and register it.

    The scan is uploaded to object storage (:mod:`lemely.io.storage`) under
    ``uploads/{user_id}/{paperId}/{filename}`` — the object key is namespaced by
    both the authenticated user id and a server-generated ``paperId`` (the
    :class:`Upload` row's id), and the client filename is sanitised to a
    basename. The returned ``paperId`` is passed back to ``POST
    /api/student/correct`` to run the self-mark pipeline over this scan.

    ``Idempotency-Key`` is optional but, when sent, dedupes retries of the
    *same* upload attempt (double-tap, or the offline queue replaying a
    request that in fact already reached the server, Task 10) for 24h per
    user: a hit returns the original ``paperId`` with this same 200 shape and
    never re-reads or re-uploads the scan. See migration 0036 for the race
    this closes.
    """
    if idempotency_key is not None and not IDEMPOTENCY_KEY_RE.fullmatch(idempotency_key):
        raise HTTPException(status_code=422, detail="Malformed Idempotency-Key header")
    try:
        page_crops = parse_page_crops(crops)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if idempotency_key is not None:
        since = datetime.now(UTC) - IDEMPOTENCY_KEY_WINDOW
        existing = upload_repo.find_by_idempotency_key(
            user_id=auth.user_id, key=idempotency_key, since=since
        )
        if existing is not None:
            return StudentUploadResponse(paperId=str(existing.id))

    paper_id = uuid.uuid4()
    object_prefix = f"uploads/{auth.user_id}/{paper_id.hex}"

    scan_bytes = await scan.read()
    check_upload_cap(scan_bytes, content_type=scan.content_type)
    await anyio.to_thread.run_sync(check_scan_geometry, scan_bytes, scan.content_type)
    object_path = f"{object_prefix}/{scan_object_name(scan.filename)}"
    # Off the event loop: this is ``async def``, and a blocking network call
    # made inline here would freeze every other request in the process for as
    # long as it took (the same shape decision D6.13 removed from the teacher
    # upload route).
    await anyio.to_thread.run_sync(
        storage_backend.upload, settings.storage.bucket, object_path, scan_bytes, scan.content_type
    )

    if mark_scheme is not None:
        # Fixed name so ``resolve_mark_scheme`` can find the sibling scheme object.
        scheme_bytes = await mark_scheme.read()
        check_upload_cap(scheme_bytes, content_type=mark_scheme.content_type)
        await anyio.to_thread.run_sync(
            storage_backend.upload,
            settings.storage.bucket,
            f"{object_prefix}/{SCHEME_OBJECT_NAME}",
            scheme_bytes,
            mark_scheme.content_type,
        )

    new_id = upload_repo.create_upload(
        user_id=auth.user_id,
        storage_path=object_path,
        original_filename=scan.filename,
        content_type=scan.content_type,
        byte_size=len(scan_bytes),
        upload_id=paper_id,
        idempotency_key=idempotency_key,
        page_crops=[c.model_dump(mode="json") for c in page_crops],
    )
    if new_id != paper_id:
        # A concurrent request holding the same idempotency key won the
        # race inside `create_upload` (see its docstring): the DB row this
        # request would have owned was never created, so the object(s) just
        # written above are referenced by nothing and must not be left
        # orphaned in storage.
        # Best-effort: the winner's row already exists and this request's
        # scan already succeeded under it, so a cleanup failure here (a
        # transient storage hiccup) must not turn that success into a 500
        # for a client that did nothing wrong. An orphaned object left
        # behind on the rare failure is an accepted cost, not a new bug.
        try:
            await anyio.to_thread.run_sync(
                storage_backend.delete, settings.storage.bucket, object_path
            )
            if mark_scheme is not None:
                await anyio.to_thread.run_sync(
                    storage_backend.delete,
                    settings.storage.bucket,
                    f"{object_prefix}/{SCHEME_OBJECT_NAME}",
                )
        except Exception:
            log.exception("orphaned_upload_cleanup_failed", paper_id=str(new_id))
    return StudentUploadResponse(paperId=str(new_id))


# ── Reading a run that outlived its browser tab ───────────────────────────────


#: How long a run may sit in ``processing`` before the screen stops promising it.
#:
#: The status is written once, at the top of the run, and cleared to
#: ``complete``/``failed`` by the same function's ``finally``-adjacent paths. The
#: only way a row stays ``processing`` past that is a process that died holding
#: it — a deploy, a crash, an OOM — and no code will ever come back to correct
#: it, because the thread that owned the row no longer exists.
#:
#: So this is not a timeout and it does not cancel anything. It is the point at
#: which a screen should stop saying "still marking" and start saying "this
#: stopped and you can start it again", because past it, "still marking" is a
#: claim nothing is behind. The cost of being early here is telling a student
#: their paper failed while it is still being marked, which is much worse than a
#: few extra minutes of honest waiting.
#:
#: It is also the window ``POST /student/correct`` honours when it claims a run
#: (:meth:`StudentUploadRepository.claim_run`, issue #296). It measures silence, not
#: age: a live run stamps the row each time it confirms its claim (before every paid
#: model call, every minute while it waits for the one run slot, and between its
#: processing steps), so a run that has been going for an hour is still live. A
#: ``processing`` row written within this window is a live run: a second POST is
#: refused with a 409 and the card says "marking". One written longer ago is a lost
#: run: the card offers to start again and a POST may claim it. One constant for both,
#: so the card and the claim never disagree about which runs are alive.
#:
#: Thirty minutes, from the longest stretch a healthy run can say nothing: one model
#: request at its whole client timeout (the Anthropic SDK default the adapter uses, 5 s
#: connect plus 600 s read, 605 s), the longest backoff before its retry (60 s, plus 2 s of
#: jitter with the defaults), and the extraction worker's 180 s that can follow before the next
#: paid call checks again: 847 s. A provider's ``Retry-After`` is not in that sum: every thread
#: waits it out together in slices of 10 s, each starting with the claim check above, so a wait
#: never leaves the row silent for more than a slice. This run is a web run: its clock is the
#: request's 300 s (``gemini.WEB_RUN_BUDGET_SECONDS``, ``--timeout=300``), too short to hold a
#: request after a long wait, so it waits no longer than the old 60 s cap; only a run on the
#: worker, with its 1800 s, waits longer.
#: Thirty minutes is 2.1 times that; the old twenty was 1.4.
#: ``tests/test_marking_run_window.py`` recomputes the 847 s from those settings and fails
#: if the window stops being at least twice it. A call that stays silent longer than
#: this is a stalled run, and claiming it over is safe: its claim token fences it, so it
#: can no longer store an attempt, settle or release a hold, or write a status.
MARKING_RUN_STALE_AFTER = timedelta(minutes=30)

#: The ``detail`` of the 409 a second ``POST /student/correct`` gets while the paper's
#: first run is still going. Shown to the student as is (``correctionFailureMessage``
#: renders a string ``detail``), so it says what is true and what to do, and nothing
#: about how the service is built.
_ALREADY_MARKING_DETAIL = (
    "This paper is already being marked. Its result will appear here when it is ready."
)

#: What a student is told when their run had to stop for a reason of ours (the claim check
#: could not be answered): one fixed sentence, never the check's own text or the database's.
_RUN_INTERRUPTED_DETAIL = "Marking was interrupted. Please start it again."

#: What a student is told when something fails *after* their paper was marked and stored: the
#: result is saved (and charged once), so the paper stays complete and this says where to look.
_MARKED_NOT_SHOWN_DETAIL = (
    "Your paper was marked, but we could not show the result here. Open it from your papers."
)


class _NoMarkSchemeError(Exception):
    """No mark scheme could be found for the paper: a failed run, never a charged one."""


class _ClaimedStreamingResponse(StreamingResponse):
    """A stream whose run already holds the paper's claim (``POST /student/correct``).

    The claim is taken in the request, before the stream opens, and the run that ends it starts
    with the stream's first read. A client that drops in between leaves a claim and no worker,
    so the paper would read ``processing`` (and a retry a 409) until the stale window passed:
    when the response ends, ``give_back`` hands the claim back if the run never started.
    """

    def __init__(
        self,
        content: ContentStream,
        *,
        give_back: Callable[[], None],
        media_type: str,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(content, media_type=media_type, headers=headers)
        self._give_back = give_back

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Shielded: a cancelled response (the usual way a client's drop arrives) must still
            # hand the claim back.
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(self._give_back)


#: What a student hears when a live run already holds the paper and they try the paper check
#: (``/correct`` has its own 409, :data:`_ALREADY_MARKING_DETAIL`).
BEING_MARKED_MESSAGE = "This paper is being marked right now. Wait for it to finish."


def marking_run_is_lost(
    status: UploadStatus, active_at: datetime, *, now: datetime | None = None
) -> bool:
    """Whether a run is one nothing is behind any more: ``processing`` past the stale window.

    The one definition of "lost". The run DTO's ``stale``, the progress routes' ``lost``
    and the paper check's 409 all ask this, so they can never disagree about one row.
    :meth:`StudentUploadRepository.claim_run` asks the same question in SQL (it must, to
    be atomic), with the same window and the same strict comparison.
    ``active_at`` is the row's ``updated_at``: a claim stamps it and a live run stamps it again
    each time it confirms that claim (``claim_run``, ``confirm_run``), so it is how long the run
    has been silent. Writes that are not run events (the paper check's) leave it alone.
    Only a ``processing`` row can be lost: a ``failed`` upload is finished, and calling it
    lost would put a real reported failure into the "we lost track of this" copy.
    """
    moment = now or datetime.now(UTC)
    return status is UploadStatus.processing and (moment - active_at) > MARKING_RUN_STALE_AFTER


def _run_dto(run: UploadRun, *, now: datetime | None = None) -> UploadRunDTO:
    """Render one upload's run state, including the staleness judgement."""
    processing = run.status is UploadStatus.processing
    return UploadRunDTO(
        paperId=str(run.id),
        status=run.status.value,
        filename=run.original_filename,
        startedAt=run.started_at if processing else None,
        stale=marking_run_is_lost(run.status, run.active_at, now=now),
    )


@router.get("/student/uploads/active", response_model=UploadRunDTO | None)
def student_active_upload(
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    upload_repo: Annotated[StudentUploadRepository, Depends(get_student_upload_repo)],
) -> UploadRunDTO | None:
    """Return the caller's marking run that is still going, or ``null``.

    The recovery half of the self-mark flow. ``POST /student/correct`` marks on a
    background thread that does not stop when the client disconnects, so a
    student who reloads, backgrounds the tab on a phone, or loses signal still
    has a paper being marked — with nothing on screen that knows it. This is how
    the screen finds it again.

    ``null`` is the ordinary answer and not an error: most of the time nothing
    is running.
    """
    run = upload_repo.get_active_run(user_id=auth.user_id)
    return None if run is None else _run_dto(run)


@router.get("/student/uploads/{paper_id}", response_model=UploadRunDTO)
def student_upload_run(
    paper_id: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    upload_repo: Annotated[StudentUploadRepository, Depends(get_student_upload_repo)],
) -> UploadRunDTO:
    """Return one owned upload's run state, for polling a recovered run.

    Separate from ``/uploads/active`` because the two answer different
    questions, and the difference matters at exactly the moment this is used:
    ``active`` stops naming a paper the instant it finishes, so a client polling
    ``active`` would watch its run disappear and never learn whether it was
    marked or failed. Polling *the paper* ends on a terminal status that says
    which.
    """
    run = upload_repo.get_run(user_id=auth.user_id, upload_id=paper_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"Unknown paper: {paper_id}")
    return _run_dto(run)


# ── Correct a paper (SSE self-mark) ───────────────────────────────────────────


def resolve_mark_scheme(
    sibling_scheme: Path | None,
    corpus: SchemeCorpusRepository,
    settings: Settings,
    gemini_client: GeminiClient,
    *,
    metadata: ExamMetadata | None,
    request_deadline: float | None = None,
    fall_back_to_stored: bool = False,
) -> MarkScheme | None:
    """Resolve a mark scheme: sibling PDF first, then the corpus by detected metadata.

    Preference order (spec §4.3 — shared by both portals):

    1. ``sibling_scheme``, when given: a mark-scheme PDF uploaded alongside the
       scan, parsed via :class:`ChainedMarkSchemeParser` (deterministic first,
       in the extraction worker, then the fin4 Claude parse on a ``ParseError``,
       only while ``[gemini] mark_scheme_fallback_enabled`` is on; with it off a
       ``ParseError`` becomes the same fixed error as a worker failure, which
       raises :class:`~lemely.io.scheme_parse.SchemeReadFailedError`, whose text
       is fixed, and calls no model). ``request_deadline`` is the absolute
       ``time.monotonic()`` time the caller's request ends, so the fin4 parse can
       stop in time; without it the parse has its own wall budget. A scheme handed to this call
       explicitly always wins over the corpus, whatever the corpus holds for
       the same paper, while it can be read. With ``fall_back_to_stored`` (the student
       upload only) one that cannot (a structure refused by the deterministic parser,
       no accepted fin4 read, or a worker failure such as a busy worker: any
       :class:`SchemeReadFailedError`) gives way to the corpus scheme of the detected
       paper when there is one, and fails with the fixed error only when there is none.
       Without it (the default, and the teacher portal) it fails with the fixed error:
       a teacher's attached scheme is never swapped silently for a stored one.
    2. Otherwise, when ``metadata`` was detected, the parsed scheme corpus
       (:meth:`SchemeCorpusRepository.find_for`) — a query keyed on the exact
       detected paper identity, never a free-text/fuzzy match, so a near-miss
       returns ``None`` rather than a different paper's scheme.

    Returns ``None`` when neither source yields a scheme (the caller then warns
    and marks the upload failed rather than inventing marks).
    """
    if sibling_scheme is not None:
        # The deterministic parse runs in the extraction worker (#260): the
        # PDF is the user's, and pdfplumber inflates whatever its content
        # streams hold. A worker failure is a `SchemeReadFailedError` with a
        # fixed text, not a `ParseError`, so it fails the run without reaching
        # Gemini.
        primary = WorkerSchemeParser(settings.det_parser)
        if not settings.gemini.mark_scheme_fallback_enabled:
            # The LLM fallback is off (``[gemini] mark_scheme_fallback_enabled``, off until it
            # is turned on deliberately): a scheme the deterministic parser refuses fails with
            # the established readable error, the parser's own text only in the log.
            try:
                return primary(sibling_scheme)
            except ParseError as exc:
                log.warning("scheme_fallback_off", reason="deterministic_parse_failed")
                return _stored_scheme_or_read_error(
                    corpus, metadata, exc, fall_back=fall_back_to_stored
                )
            except SchemeReadFailedError as exc:
                # The worker could not parse it (busy, timed out, crashed, out of memory).
                return _stored_scheme_or_read_error(
                    corpus, metadata, exc, fall_back=fall_back_to_stored
                )
        parser = ChainedMarkSchemeParser(
            primary,
            Fin4MarkSchemeParser(gemini_client, settings, request_deadline=request_deadline),
        )
        try:
            return parser(sibling_scheme)
        except SchemeStructureRefused as exc:
            # A structure only a scoring rule can express is never read by the AI parser at
            # upload: the same fixed error as with the fallback off, with the reason in the log.
            log.warning("scheme_structure_refused", reason=str(exc))
            return _stored_scheme_or_read_error(
                corpus, metadata, exc, fall_back=fall_back_to_stored
            )
        except SchemeReadFailedError as exc:
            # Every other way the read fails: the worker could not parse it (busy, timed out,
            # crashed, out of memory), the AI parser read nothing it could accept, or its input
            # was unreadable. A lost run claim and a cost-ceiling breach are not read failures
            # and still stop the run.
            return _stored_scheme_or_read_error(
                corpus, metadata, exc, fall_back=fall_back_to_stored
            )
    if metadata is None:
        return None
    return corpus.find_for(metadata)


def _stored_scheme_or_read_error(
    corpus: SchemeCorpusRepository,
    metadata: ExamMetadata | None,
    cause: Exception,
    *,
    fall_back: bool,
) -> MarkScheme:
    """The detected paper's stored scheme when an uploaded scheme could not be read.

    With *fall_back* on (the student upload only), a student whose paper has a stored scheme
    never meets a read error because of the PDF they uploaded: the lookup is the one a scan
    with no scheme would have made (exact detected identity, never a fuzzy match). Without
    *fall_back*, without detected metadata, or with no stored scheme, it raises the fixed
    :class:`SchemeReadFailedError`: *cause* itself when it is one (a worker or AI-parser
    failure keeps its own chain and details), else a new one with *cause* as its ``__cause__``.
    """
    if fall_back and metadata is not None and (stored := corpus.find_for(metadata)) is not None:
        log.warning(
            "sibling_scheme_replaced_by_stored",
            reason=type(cause.__cause__ or cause).__name__,
        )
        return stored
    if isinstance(cause, SchemeReadFailedError):
        raise cause
    raise SchemeReadFailedError from cause


def _alert_teachers_and_parents(
    notification_service: NotificationService,
    push_transport: NotificationTransport,
    *,
    history_store: HistoryStoreProtocol,
    profile_service: StudentProfileService,
    class_service: ClassService,
    parent_service: ParentLinkService,
    zones: UserZoneReader,
    student_id: str,
) -> None:
    """Raise ``at_risk_alert`` for a freshly corrected student's staff (D5.11).

    Runs after the correction has committed, wrapped, and never raises: the
    at-risk assessment and both recipient lookups are queries of our own and
    sit outside :func:`notify_safely`, so a failure anywhere in here must cost
    an alert and nothing else (D5.9 §1).

    **Rule 3 (≥14 days inactive) cannot fire at this seam and that is not an
    oversight.** A student who has just uploaded a paper is, by definition,
    active. Rule 3 is time-triggered and is the one notification the sweeper
    in :mod:`lemely.web.scheduled_notifications` does **not** run:
    ``streak_warning`` and ``study_plan_reminder`` — which this docstring
    used to list beside it under D5.9 §5's no-scheduler limitation — now do
    fire on a timer, and rule 3 alone is still carried as a limitation rather
    than delivered.

    The dedupe key is ``(student, reason, the student's own civil date)``
    (D5.11 §3, per-user since the push-delivery spec §3): at-risk is a state,
    not an event, so an upload-keyed alert would send a teacher of thirty
    students one notification per upload. The day boundary is
    :func:`~lemely.db.xp_repo.civil_date_in_zone` in the *assessed student's*
    zone — it windows that student's own work — never the recipient's and
    never a hardcoded offset.

    Every recipient's row is gated by **their own** preferences, which
    :func:`notify_safely` does for free by reading the recipient's row
    (D5.9 §3). That is what stops a student silencing alerts about themselves.
    """
    try:
        history = history_store.load(student_id)
        assessment = assess_at_risk(
            history,
            now=datetime.now(UTC),
            targets=profile_service.target_grades_for(student_id),
        )
        if not assessment.flags:
            return

        student_name = class_service.display_name_for(student_id)
        recipients = [
            *class_service.teachers_for_student(student_id),
            *(parent.parent_id for parent in parent_service.list_parents(student_id)),
        ]
        if not recipients:
            return

        today = civil_date_in_zone(datetime.now(UTC), zone=zones.zone_for(student_id))
        for flag in assessment.flags:
            for recipient in recipients:
                notify_safely(
                    notification_service,
                    push_transport,
                    user_id=recipient,
                    type=NotificationType.at_risk_alert,
                    title=f"{student_name} may need support",
                    # The reason, never the evidence. ``flag.summary`` renders
                    # marks and predicted grades, and the teacher's own at-risk
                    # view already shows them with their confidence intact —
                    # a grade on a lock screen is a grade on a lock screen
                    # whoever is holding the phone (D5.9 §2, UI spec §1.4).
                    body=AT_RISK_REASON_LABELS[flag.reason],
                    payload={"studentId": str(student_id), "reason": flag.reason.value},
                    dedupe_key=f"{student_id}:{flag.reason.value}:{today.isoformat()}",
                    seam="at_risk_alert",
                )
    except Exception:
        log.exception("at_risk_alert_failed", student_id=str(student_id))


def _email_parents_of_marked_paper(
    *,
    history_store: HistoryStoreProtocol,
    parent_service: ParentLinkService,
    student_id: str,
    attempt_id: str,
    upload_id: uuid.UUID,
) -> None:
    """Queue the parents' instant emails for the paper just stored. Never raises (L11)."""
    try:
        history = history_store.load(student_id)
        record = next((r for r in reversed(history.records) if r.attempt_id == attempt_id), None)
        if record is None:
            # Not found: say nothing rather than email about some other, older paper.
            return
        notify_parents_of_marked_paper(
            child_id=uuid.UUID(str(student_id)),
            record=record,
            history=history,
            sessionmaker=parent_service.sessionmaker,
            links=parent_service,
            now=datetime.now(UTC),
            upload_id=upload_id,
        )
    except Exception:
        log.exception("parent_instant_email_failed", seam="parent_instant_email")


def _require_markable(
    catalogue: CatalogueService,
    subject_code: str,
    paper_number: int,
    session_month: str | None = None,
    session_year: int | None = None,
    paper_variant: int | None = None,
    *,
    own_scheme: bool = False,
) -> None:
    """Stop the run, with the refusal's own sentence, for a paper Lemely does not mark.

    A switched-off subject, a practical test Lemely does not mark (only the IGCSE sciences'
    Paper 5 is), or (when the session is named) a paper outside the subject's window; the
    student's own attached scheme lifts the "too old" refusal only.
    Called before the scheme is looked up or parsed, so a refused paper costs nothing.
    """
    refusal = catalogue.marking_refusal(
        subject_code,
        paper_number,
        session_month,
        session_year,
        paper_variant,
        own_scheme=own_scheme,
    )
    if refusal is not None:
        raise PaperRefusedError(refusal)


def require_scheme_paper_markable(catalogue: CatalogueService, sibling_scheme: Path) -> None:
    """Settle which paper an attached scheme is for, and refuse it, before it is parsed.

    For a run whose scan names no exam (detection is off, failed, or found nothing): the scheme
    alongside it is then the only thing that places the paper. Its cover is read for the
    subject and paper alone, free and bounded, and checked against the catalogue; a practical
    test or a retired subject is refused. A scheme that names no paper stops the run with
    :data:`PAPER_UNIDENTIFIED_MESSAGE`: it is never parsed blind, because the parse can fall
    through to a paid model call for a paper Lemely would then refuse (owner decision 98).
    Raises :class:`PaperRefusedError`; a worker failure is a
    :class:`~lemely.io.scheme_parse.SchemeReadFailedError`.
    """
    identity = WorkerSchemeIdentity()(sibling_scheme)
    if identity.subject_code is None or identity.paper_number is None:
        raise PaperRefusedError(PAPER_UNIDENTIFIED_MESSAGE)
    _require_markable(catalogue, identity.subject_code, identity.paper_number)


@router.post("/student/correct")
def student_correct(
    payload: CorrectRequest,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    # D7.5: the ONE route this soft-gate applies to — see
    # `require_verified_email`'s own docstring for why it is declared here,
    # after `auth`, and not e.g. on `/student/uploads`. Its result is unused
    # (the gate is the point, not the value), unlike `auth` above.
    _verified: Annotated[AuthContext, Depends(require_verified_email)],
    upload_repo: Annotated[StudentUploadRepository, Depends(get_student_upload_repo)],
    attempt_repo: Annotated[AttemptRepository, Depends(get_attempt_repo)],
    gemini_client: Annotated[GeminiClient, Depends(get_gemini_client)],
    settings: Annotated[Settings, Depends(get_settings)],
    storage_backend: Annotated[StorageBackend, Depends(get_storage_backend)],
    corpus: Annotated[SchemeCorpusRepository, Depends(get_scheme_corpus_repo)],
    xp_service: Annotated[XpService, Depends(get_xp_service)],
    notification_service: Annotated[NotificationService, Depends(get_notification_service)],
    push_transport: Annotated[NotificationTransport, Depends(get_push_transport)],
    history_store: Annotated[HistoryStoreProtocol, Depends(get_history_store)],
    profile_service: Annotated[StudentProfileService, Depends(get_student_profile_service)],
    class_service: Annotated[ClassService, Depends(get_class_service)],
    parent_service: Annotated[ParentLinkService, Depends(get_parent_link_service)],
    zones: Annotated[UserZoneReader, Depends(get_user_zone_reader)],
    progress_repo: Annotated[MarkingProgressRepository, Depends(get_marking_progress_repo)],
    catalogue: Annotated[CatalogueService, Depends(get_catalogue_service)],
    # Declared after the role guard above, so a wrong role is a 403 before any ledger read.
    meter: Annotated[UsageMeter, Depends(get_usage_meter)],
) -> StreamingResponse:
    """Stream the real self-mark pipeline for an uploaded paper over SSE.

    **Gated on a verified email (D7.5).** This is the Gemini spend, so it
    carries ``require_verified_email`` (other student routes, such as tutor
    reviews and placement creation, carry it too) — an unverified caller is
    refused with a **403** (``detail={"code": "email_unverified"}``) before any
    of the work below runs. ``POST /student/uploads`` is deliberately never
    gated the same way: a student who has already photographed a paper must not
    lose the capture to a verification wall.

    Resolves the caller-owned upload (a 404 for an unknown or foreign paper is
    raised *before* streaming starts, so the client never has to parse a
    mid-stream error), claims its run (a **409** when the paper is already being
    marked, so a retry after a cut connection never starts a second paid run; see
    :meth:`StudentUploadRepository.claim_run`), then runs extract → grade over the
    shared event bus and persists the full :class:`AccuracyReport` — one attempt
    with per-question results, weaknesses, and review-queue rows — via
    :class:`AttemptRepository`.
    The stream emits ``marking_progress`` frames and ends with a ``complete``
    summary frame plus the ``[DONE]`` sentinel; on any failure the upload is
    marked failed and a ``warning``/``error`` frame is emitted (never a
    traceback). The one exception is a paper the student deleted mid-run:
    persist refuses it (:class:`UploadDeletedError`), the error frame says so
    generically, and the deleted upload's status is left alone. Another is a run a
    newer run on the same paper has claimed over (:class:`RunClaimLostError`): it saves
    nothing, leaves the upload's status and progress to the newer run, and ends with
    its own fixed error frame.

    **Metered as ``mark_paper`` (billing spec §2.4, §5.7).** The paper's subject is
    read off the scan inside the worker, so before streaming the request checks every
    chain that subject could need (the student's own balance, or a seat covering
    marking) against the *top* of the estimate: a short balance is a top-level 402
    before any model call. The worker binds the detected subject, which reserves on
    the chain that covers it (a maths scan is paid by the maths seat). If that chain
    cannot pay, the stream ends with an ``error`` frame carrying
    ``code: "usage_blocked"`` and the 402's ``reason``; only the scan read ran, and
    its cost is logged. A finished paper settles its actual cost, even when the
    client has gone (the run outlives the stream); a failed one releases and costs
    nothing.
    """
    from lemely.runtime.events import EventType, bus
    from lemely.web.sse import bus_event_stream

    # The request budget starts here, at route entry; the run adds the limit when it needs it.
    request_started = time.monotonic()
    owned = upload_repo.get_owned_upload(user_id=auth.user_id, upload_id=payload.paperId)
    if owned is None:
        raise HTTPException(status_code=404, detail=f"Unknown paper: {payload.paperId}")
    # Billing spec §5.7: nothing is held yet (the subject is pending); `bind_subject`
    # reserves in the worker. Raises UsageBlocked, the 402, before the stream starts.
    job = meter.reserve(
        meter.authorize(request_from_auth(auth, MeteredAction.MARK_PAPER, subject_pending=True))
    )
    # Issue #296: claim the run before starting one. A student whose stream Cloud Run
    # cut at 300 s sees "Start marking again", which re-POSTs this paper while the
    # first run (its worker thread outlives the stream) is still queued for the run
    # slot or marking. Without a claim that was a second paid run for one scan. The
    # claim is one conditional UPDATE (`StudentUploadRepository.claim_run`), so two
    # requests, on this instance or another, cannot both win: the loser is a 409 that
    # starts nothing, and gives back the hold it just took (nothing else will).
    # `processing` is also the run the recovery card finds (P6.2). A live run keeps the
    # row fresh (it confirms its claim before every paid call and every minute in the
    # queue), so only a run that stopped, by the card's own window, can be claimed again
    # (a dead run, e.g. a deploy).
    #
    # The token the winner gets fences everything its run writes: a run that goes quiet
    # for the whole window and is claimed over can no longer store an attempt, settle or
    # write a status, so the paper is paid for once, by the run that owns it. Every request
    # reserves a hold of its own, so the run that lost the claim still has one to give back:
    # it is released (never settled) wherever that run ends.
    #
    # Ordered after `reserve`, as the teacher route does: a 402 above leaves the
    # upload exactly as it was. The claim is made here, not in the worker, because the
    # refusal has to be an HTTP status the client sees before any stream opens. A client
    # that vanishes in the instant between this claim and the stream's first read leaves no
    # worker to end the run: the response gives the claim back when it closes unstarted
    # (`_ClaimedStreamingResponse`), and the stale window covers a process that died first.
    token = upload_repo.claim_run(owned.id, stale_after=MARKING_RUN_STALE_AFTER)
    if token is None:
        job.release()
        raise HTTPException(status_code=409, detail=_ALREADY_MARKING_DETAIL)

    # Where the run is: "claimed" until its worker starts, then "started"; "given_back" once the
    # response closed without a worker (the worker then never runs). One lock decides the race.
    phase = "claimed"
    phase_lock = threading.Lock()
    # True once the attempt, `complete` and the settlement are committed (one transaction).
    persisted = False

    def owns_run() -> None:
        """Confirm the claim (and so keep the row fresh); raise if it was taken over.

        A database error is retried once: a dropped connection is not a reason to end a paid run
        (the run would otherwise stop on one blip and be marked again, and paid for again). The
        second failure ends the run as a ``PaidCallGuardError``, the one fixed-text stop, so
        nothing of the database reaches the student.
        """
        try:
            upload_repo.require_run(owned.id, token)
        except SQLAlchemyError:
            log.warning("student_run_claim_check_retry", upload_id=str(owned.id), exc_info=True)
            try:
                upload_repo.require_run(owned.id, token)
            except SQLAlchemyError as exc:
                raise PaidCallGuardError("The claim check failed") from exc

    def end_run(status: UploadStatus | None) -> None:
        """Write the status that ends this run and close its hold, in one transaction.

        Only while this run still owns the paper. A run that was taken over writes no status
        and closes nothing there, and this run's own hold (every request reserved one) is
        released on its own: never settled, never left for the sweeper. A paper this run
        already stored and settled has nothing left to end.
        """
        if persisted:
            return
        if not upload_repo.set_status(owned.id, status, token, before_commit=job.release_in):
            job.release()

    def give_back_unstarted() -> None:
        """Close the run if the response ended before its worker started (a client that left)."""
        nonlocal phase
        with phase_lock:
            if phase != "claimed":
                return
            phase = "given_back"
        log.warning("student_run_never_started", upload_id=str(owned.id))
        try:
            end_run(UploadStatus.failed)
        except Exception:
            # The claim goes stale on its own; this runs in a response that is ending anyway.
            log.warning("student_run_give_back_failed", upload_id=str(owned.id), exc_info=True)

    def store_and_settle(session: Session, attempt_id: uuid.UUID) -> None:
        """The attempt's own transaction: the paper completes and its cost settles with it."""
        upload_repo.complete_run_in(session, owned.id, token)
        job.settle_in(session)

    # One scope per request, not per paper. A run the browser dropped keeps marking on its
    # worker thread, so a second run on the same paper starts while the first is still
    # publishing: under a shared scope the first run's progress and ``complete`` events
    # would reach the second run's recorder (written onto the second attempt's row) and
    # the second run's stream.
    run_scope = f"student:{payload.paperId}:{uuid.uuid4().hex}"

    def run() -> None:
        from lemely.runtime.events import current_run_id

        nonlocal persisted, phase
        with phase_lock:
            if phase == "given_back":
                bus.publish_done()
                return
            phase = "started"

        recorder: ProgressRecorder | None = None
        attempt: int | None = None

        def record_progress(what: str, write: Callable[[], None]) -> None:
            """Run one progress write; a failure is logged and never fails the run.

            Progress is a display. These writes are the run's own (the recorder's are
            already guarded), and a lock timeout or a connection blip must not turn a
            paid marking run into an error frame.

            A run whose progress attempt could not be taken owns none, and without one a
            write is unfenced: it would land on whatever run last wrote the row. Such a run
            writes no progress at all.
            """
            if attempt is None:
                return
            try:
                write()
            except Exception:
                log.exception("marking_progress_write_failed", upload_id=str(owned.id), write=what)

        def stop_progress(message: str) -> None:
            """Store the failure and label the tile that was being marked; never fails the run.

            The recorder is stopped first: it drains what is still queued, so a late
            ``MARKING_PROGRESS`` cannot flip the stopped tile back to done. If its thread
            is stuck and ``stop`` times out, storing the error is what fences that write:
            once it is stored, the recorder's stage and tile writes change nothing, so a
            first question write released after this cannot move the failed run on to
            ``mark``. It comes before ``stop_current`` so that a write which did land
            first is seen by it.
            """
            if recorder is not None:
                recorder.stop()
            record_progress(
                "set_error", lambda: progress_repo.set_error(owned.id, message, attempt=attempt)
            )
            record_progress(
                "stop_current", lambda: progress_repo.stop_current(owned.id, attempt=attempt)
            )

        # P6.2. `UploadStatus.processing` existed from the first migration and
        # **no code path had ever written it**: an upload went `pending` at
        # creation and jumped straight to `complete`/`failed`. So a paper being
        # marked right now was indistinguishable in the database from a scan a
        # student uploaded and abandoned, and two things followed.
        #
        #   1. A reload could not recover the run, because nothing recorded that
        #      one was in flight. That is audit M4, deferred from P4.2 with a
        #      note that the honest fix was not a styling job.
        #   2. The platform console's "Uploads in flight" counted `pending`, so
        #      every abandoned scan was in flight forever and the figure only
        #      ever grew.
        #
        # The claim above writes `processing`, and every exit from this function
        # writes a terminal status. The `try` below holds the database writes, and
        # the metered job opens inside it, so a throw can never skip
        # `finally: bus.publish_done()` and leave the client's stream hanging open.
        try:
            # The progress board has its own fence, apart from the claim: one reset raises
            # the row's attempt (wiping a previous run's tiles), and every progress write of
            # this run names that attempt, so a run claimed over can no longer move the board.
            # A display, so a failure here is logged and the paid run goes on without one.
            # The recorder is assigned before ``start``: a start that fails (no thread to
            # spare) has still subscribed, and the ``finally`` below can only unsubscribe a
            # recorder it can see.
            try:
                # Begun only while this run still holds the claim, in the transaction that
                # checks it: a worker woken after a newer claim must not wipe the newer run's
                # board. None means the claim is gone, so this run owns no board.
                attempt = upload_repo.begin_progress_attempt(owned.id, token, owner_kind="student")
                if attempt is not None:
                    recorder = ProgressRecorder(
                        progress_repo,
                        owned.id,
                        scope=current_run_id.get() or run_scope,
                        attempt=attempt,
                    )
                    recorder.start()
            except Exception:
                log.exception(
                    "marking_progress_write_failed", upload_id=str(owned.id), write="start"
                )
            # The metered job opens here, in the SSE worker thread, and closes in it. It is
            # fenced: the run's exit closes no hold. The attempt's transaction settles it
            # (`store_and_settle`) and the handlers below release it (`end_run`), each only
            # while this run still owns the paper, so a run that was claimed over never
            # settles: its own hold is released instead. The guard confirms the claim before
            # every paid model call, and ends the run when it is gone.
            with (
                job.run(fenced=True),
                paid_call_guard(owns_run),
                tempfile.TemporaryDirectory() as tmp_dir,
            ):
                tmp_path = Path(tmp_dir)
                scan_bytes = storage_backend.download(settings.storage.bucket, owned.storage_path)
                scan_path = tmp_path / Path(owned.storage_path).name
                scan_path.write_bytes(scan_bytes)

                # A sibling mark_scheme.pdf, if the student uploaded one, lives
                # next to the scan under the same object-key prefix. An upload whose scan
                # sits at that very key (made before the name was reserved) has none: the
                # scan is not a scheme.
                scheme_object_path = sibling_scheme_key(owned.storage_path)
                sibling_scheme: Path | None = None
                if not holds_own_scheme_key(owned.storage_path):
                    try:
                        scheme_bytes = storage_backend.download(
                            settings.storage.bucket, scheme_object_path
                        )
                    except StorageObjectNotFoundError:
                        pass
                    else:
                        sibling_scheme = tmp_path / "mark_scheme.pdf"
                        sibling_scheme.write_bytes(scheme_bytes)

                # Each step ends by confirming the claim. The paid-call guard confirms it
                # before every billed request, but a step answered from a cache or spent in
                # the extraction worker makes none, and a run must keep the row fresh through
                # those too: it is only reclaimable after a whole window of silence
                # (``MARKING_RUN_STALE_AFTER``).
                owns_run()

                with script_cost_scope(settings, script_key=f"upload:{owned.id}"):
                    # The paper check (POST /student/uploads/{id}/detect) may already
                    # have paid for detection; reuse it so a paper costs one call.
                    # A stored row that no longer validates reads as none (and is logged
                    # by the repository): detect it again below rather than failing
                    # the paid run.
                    metadata: ExamMetadata | None = upload_repo.get_metadata(owned.id)
                    if metadata is None and llm_key_configured(settings, "scan_metadata"):
                        try:
                            metadata = ScanMetadataExtractor(gemini_client)(scan_path)
                            # Detection takes seconds. Stored only while this run still
                            # holds the claim and no exam is set: a student's "No, change
                            # it" or a newer run's detection that landed in the meantime
                            # wins, and this run marks against it.
                            if not upload_repo.set_metadata_if_unset(owned.id, metadata, token):
                                metadata = upload_repo.get_metadata(owned.id) or metadata
                        except RunStopError:
                            # The whole run must stop: absorbing it here would let the run
                            # go on (and pay) after its claim was lost.
                            raise
                        except Exception:
                            # The exception can quote SQL and its parameters: log it,
                            # tell the browser only that detection did not work.
                            log.warning(
                                "scan_metadata_detection_failed",
                                upload_id=str(owned.id),
                                exc_info=True,
                            )
                            bus.publish(
                                EventType.WARNING,
                                paper_id=payload.paperId,
                                message=METADATA_DETECTION_FAILED_MESSAGE,
                            )
                    owns_run()
                    # Retired subjects are read-only, practical tests (but the sciences' P5) are
                    # not marked, and a paper outside the subject's window (too old, or no public
                    # scheme yet) is refused with its own sentence. Decided from the scan's
                    # detected identity before anything is reserved or looked up,
                    # so a refused paper costs nothing: no hold on the subject's chain, no scheme
                    # read, no marking call.
                    #
                    # A scan whose exam could not be read is placed by the scheme beside it, read
                    # for its paper code alone (free) and decided the same way, before that scheme
                    # is parsed: its parse can reach a paid model call. A scheme that names no
                    # paper is never parsed blind (owner decision 98). With no scheme either there
                    # is nothing to parse, and the run ends as "no mark scheme" below.
                    if metadata is not None:
                        _require_markable(
                            catalogue,
                            metadata.subject_code,
                            metadata.paper_number,
                            metadata.session_month,
                            metadata.session_year,
                            metadata.paper_variant,
                            own_scheme=sibling_scheme is not None,
                        )
                    elif sibling_scheme is not None:
                        require_scheme_paper_markable(catalogue, sibling_scheme)
                        owns_run()
                    # Spec §2.2: reserve on the chain for this paper's subject (None
                    # when detection is off or failed: the student's own balance).
                    job.bind_subject(metadata.subject_code if metadata is not None else None)

                    record_progress(
                        "stage_scheme",
                        lambda: progress_repo.set_stage(owned.id, "scheme", attempt=attempt),
                    )
                    mark_scheme = resolve_mark_scheme(
                        sibling_scheme,
                        corpus,
                        settings,
                        gemini_client,
                        metadata=metadata,
                        request_deadline=(
                            request_started + settings.gemini.mark_scheme_request_seconds
                        ),
                        fall_back_to_stored=True,
                    )
                    owns_run()
                    # The resolved scheme names a paper too, and it can differ from the scan's (a
                    # scheme attached for another paper): each identity is checked on its own,
                    # before the extraction and marking calls that cost the most. This is a
                    # second check, not the first: the scan's or the scheme's cover decided the
                    # paper above, before any parse.
                    if mark_scheme is not None:
                        _require_markable(
                            catalogue,
                            mark_scheme.metadata.subject_code,
                            mark_scheme.metadata.paper_number,
                        )
                    if mark_scheme is None:
                        record_progress(
                            "stage_no_scheme",
                            lambda: progress_repo.set_stage(owned.id, "no_scheme", attempt=attempt),
                        )
                        bus.publish(
                            EventType.WARNING,
                            paper_id=payload.paperId,
                            message="No mark scheme available for this paper; cannot mark.",
                        )
                        # Failed without charging (spec §2.4): the handler below releases.
                        raise _NoMarkSchemeError

                    # The ids the marker reports: its marked leaves, not their parents. Seeded
                    # with a parent, the recorder would append every part beside it and leave the
                    # parent waiting, so the board could not reach its total.
                    scheme_question_ids = [
                        q.id
                        for q in mark_scheme.all_questions_flat()
                        if q.marks > 0 and not q.parts
                    ]
                    record_progress(
                        "seed_questions",
                        lambda: progress_repo.seed_questions(
                            owned.id, scheme_question_ids, attempt=attempt
                        ),
                    )
                    record_progress(
                        "stage_extract",
                        lambda: progress_repo.set_stage(owned.id, "extract", attempt=attempt),
                    )
                    extracted = extract_answers(scan_path, mark_scheme, gemini_client=gemini_client)
                    owns_run()
                    ensure_binding_allows_marking(extracted)
                    report = grade_paper(
                        mark_scheme,
                        extracted,
                        gemini_client=gemini_client,
                        student_id=None,
                        integrity_settings=settings.integrity,
                        options=settings.grading.marking_options(),
                        scan_path=scan_path,
                    )
                    owns_run()
                attempt_id = attempt_repo.persist_correction(
                    user_id=auth.user_id,
                    report=report,
                    upload_id=owned.id,
                    mark_scheme=mark_scheme,
                    before_commit=store_and_settle,
                )
                persisted = True
                # The self-review routes address a question by its
                # question_results row id, which only exists once persisted.
                # Ordered *after* the attempt, the `complete` status and the
                # settlement commit, and swallowed on failure for the
                # same reason the XP call below is: the paper is marked and
                # stored by this point, and a database blip on a
                # presentation-only lookup must not fall into the handler at
                # the bottom of this function, which would set the upload to
                # `failed` and send an error frame for a correction that
                # succeeded. Without the ids the frame simply carries
                # questionResultId=None and the student sees their marks
                # without the self-review affordance.
                try:
                    result_ids = attempt_repo.question_result_ids(attempt_id)
                except SQLAlchemyError:
                    log.warning(
                        "question_result_ids_failed",
                        attempt_id=str(attempt_id),
                        paper_id=payload.paperId,
                        exc_info=True,
                    )
                    result_ids = {}
                # P5.2 chunk B, D5.1: XP for the *act* of correcting a paper,
                # never for how well it was corrected — no mark/score/grade
                # is read here or passed to XpService.award. The attempt is
                # already persisted and the upload already marked complete
                # above, so a failure inside this call is caught and logged
                # by award_xp_safely and never turns this already-successful
                # correction into an error frame (D5.1 §3, "the learning
                # wins").
                #
                # The dedupe key is the **upload** id, not the attempt id.
                # D5.1 §8 names "the paper id" and opens with "a paper can be
                # re-marked ... none of those may re-award XP".
                # ``persist_correction`` inserts a fresh ``Attempt`` on every
                # run, so keying on the attempt would mint a new key each
                # time and award again for every re-correction of the same
                # paper — the precise anomaly §8 exists to prevent. The
                # upload is the stable identity of "this paper", so a student
                # re-running the pipeline on it earns nothing new (D5.3).
                award_xp_safely(
                    xp_service,
                    user_id=auth.user_id,
                    source=XpSource.paper_corrected,
                    dedupe_key=str(owned.id),
                    subject_code=report.correction.metadata.subject_code,
                    seam="paper_corrected",
                )
                # P5.6 chunk C2a, D5.9: tell the student their paper is marked.
                # Fail-open for the same reason as the XP award above — the
                # attempt is persisted and the upload is complete, so nothing
                # here may turn a successful correction into an error frame.
                #
                # The dedupe key is the **upload**, exactly as the XP key is,
                # and for exactly D5.3's reason: ``persist_correction`` mints a
                # fresh ``Attempt`` every run, so an attempt-keyed notification
                # would re-fire on every re-correction of the same PDF. D5.9 §6
                # wrote this down before it could recur.
                #
                # Title and body are **pointers, never the data** (D5.9 §2):
                # the paper's identity, and no mark, percentage or grade. That
                # is what makes the preference gate lossless — a student who
                # turns ``grade_ready`` off loses a nudge, not a result — and it
                # keeps grades private (UI spec §1.4) on a row that a push
                # service is told about.
                paper_metadata = report.correction.metadata
                notify_safely(
                    notification_service,
                    push_transport,
                    user_id=auth.user_id,
                    type=NotificationType.grade_ready,
                    title="Your paper has been marked",
                    # "Paper 1 Variant 2", never "Paper 1/2": a slash between two
                    # small integers reads as a mark out of a total on a lock
                    # screen, which is the one thing this line must not look like.
                    body=(
                        f"{paper_metadata.subject_code} Paper "
                        f"{paper_metadata.paper_number} Variant {paper_metadata.paper_variant}"
                        " is ready to review."
                    ),
                    payload={"uploadId": str(owned.id)},
                    dedupe_key=str(owned.id),
                    seam="grade_ready",
                )
                # P5.6 chunk C2c, D5.11: the same already-committed correction
                # is also the only real "this student's risk may have changed"
                # event in the build — at-risk is computed on *read* everywhere
                # else, so there is nothing else to hang this on.
                _alert_teachers_and_parents(
                    notification_service,
                    push_transport,
                    history_store=history_store,
                    profile_service=profile_service,
                    class_service=class_service,
                    parent_service=parent_service,
                    zones=zones,
                    student_id=auth.user_id,
                )
                # ``report.correction.metadata`` (an ``ExamMetadata``, derived from
                # ``mark_scheme.metadata`` by ``core.correction._exam_metadata``) —
                # not the separately-detected ``metadata`` variable above, which
                # can be None. It's reliably present whenever a scheme was
                # successfully resolved, whether via detected-metadata corpus
                # lookup or a student-supplied sibling PDF, and — unlike
                # ``mark_scheme.metadata`` itself, which is a distinct
                # ``loose_schemas.MarkSchemeMetadata`` — it is already the
                # ``ExamMetadata`` type ``result_header_fields`` expects.
                header = result_header_fields(
                    report.correction.metadata,
                    report.correction.awarded_marks,
                    report.correction.maximum_marks,
                )
                bus.publish(
                    EventType.MARKING_PROGRESS,
                    paper_id=payload.paperId,
                    phase="complete",
                    attempt_id=str(attempt_id),
                    awarded=report.correction.awarded_marks,
                    max_marks=report.correction.maximum_marks,
                    grade=report.grade_prediction.grade,
                    confidence=report.grade_prediction.confidence.value,
                    needs_review=report.correction.needs_teacher_review,
                    questions=[
                        question_to_dto(
                            q,
                            question_result_id=(
                                str(result_ids[q.question_id])
                                if q.question_id in result_ids
                                else None
                            ),
                            # Student-facing frame: integrity findings are
                            # teacher-only (QUALITY-BAR.md), and they travel in
                            # review_reason's free text as well as in the two
                            # booleans.
                            for_student=True,
                        ).model_dump(by_alias=True)
                        for q in report.correction.questions
                    ],
                    # SSE frames are raw kwargs forwarded snake_case (bypassing the
                    # camelCase DTO alias layer), so the two camelCase-named header
                    # keys are renamed explicitly here.
                    code=header["code"],
                    paper=header["paper"],
                    session=header["session"],
                    boundary_year=header["boundaryYear"],
                    rail_left=header["railLeft"],
                    rail_foot=header["railFoot"],
                    pct=round_half_up(report.grade_prediction.percentage),
                )
                # L11: the linked parents who opted in to a "new marked paper" (and
                # "something to look at") email. Contained: it never raises. After the
                # ``complete`` frame, not before: it takes per-parent advisory locks that a
                # school-wide announcement fan-out can hold, and the student's result must
                # not wait on that (the marks are already stored).
                _email_parents_of_marked_paper(
                    history_store=history_store,
                    parent_service=parent_service,
                    student_id=auth.user_id,
                    attempt_id=str(attempt_id),
                    upload_id=owned.id,
                )
        except RunClaimLostError:
            # A newer run claimed this paper while this one was quiet for the whole window
            # (a stalled queue, a long pause). That run owns the paper and its status: this one
            # writes no status and settles nothing, and the student is told what they would
            # hear from a retry. The hold is this run's own (the retry reserved another), so it
            # is released, never settled.
            log.warning("student_run_claim_lost", upload_id=str(owned.id))
            job.release()
            bus.publish(EventType.ERROR, paper_id=payload.paperId, message=_ALREADY_MARKING_DETAIL)
        except _NoMarkSchemeError:
            end_run(UploadStatus.failed)
        except PaperRefusedError as exc:
            # A practical test, or a subject Lemely no longer offers. Refused before the
            # scheme was looked up, so no model call ran and nothing is charged: the hold is
            # released. The sentence is the refusal's own, and the progress screen shows it
            # as a refusal, not as a failure on our side.
            log.info("student_run_refused", upload_id=str(owned.id))
            record_progress(
                "stage_refused",
                lambda: progress_repo.set_stage(owned.id, "refused", attempt=attempt),
            )
            stop_progress(str(exc))
            bus.publish(EventType.ERROR, paper_id=payload.paperId, message=str(exc))
            end_run(UploadStatus.failed)
        except UploadDeletedError as exc:
            # The student deleted this paper while it was being marked, and
            # persist refused to write onto the deleted upload. The same error
            # frame as any other failure, but no `failed` status: the upload is
            # gone, and nothing may be written to it. The copy is the repo's
            # generic sentence, never a reason. The hold is still this run's to give back.
            bus.publish(EventType.ERROR, paper_id=payload.paperId, message=str(exc))
            end_run(None)
        except BindingHeldError as exc:
            # The binding gate rejected this paper: nothing was stored, awarded
            # or announced. The student gets the fixed sentence; the reasons
            # (which can quote question ids) stay in the log.
            log.warning(
                "binding_held",
                upload_id=str(owned.id),
                verdict=exc.verdict,
                stage=exc.stage,
                failed_checks=exc.failed_check_ids,
                reasons=exc.reasons,
            )
            stop_progress(str(exc))
            bus.publish(EventType.ERROR, paper_id=payload.paperId, message=str(exc))
            end_run(UploadStatus.failed)
        except UsageBlocked as exc:
            # The detected subject's chain cannot pay (spec §5.6). Nothing was held, so
            # nothing is charged; the scan read's cost is logged as unmetered.
            stop_progress(USAGE_BLOCKED_MESSAGE)
            bus.publish(
                EventType.ERROR,
                paper_id=payload.paperId,
                message=USAGE_BLOCKED_MESSAGE,
                code="usage_blocked",
                reason=exc.reason.value,
            )
            end_run(UploadStatus.failed)
        except PaidCallGuardError:
            # The claim check could not be answered (the database, twice). The run stops, never
            # on the check's own text: the student gets one plain sentence.
            log.warning("student_run_guard_failed", upload_id=str(owned.id), exc_info=True)
            stop_progress(_RUN_INTERRUPTED_DETAIL)
            bus.publish(EventType.ERROR, paper_id=payload.paperId, message=_RUN_INTERRUPTED_DETAIL)
            end_run(UploadStatus.failed)
        except Exception as exc:
            if persisted:
                # Stored and settled in one commit before this: the paper is complete, charged
                # once, and not this handler's to fail (a retry would charge it again).
                log.warning(
                    "student_run_failed_after_persist", upload_id=str(owned.id), exc_info=True
                )
                bus.publish(
                    EventType.ERROR, paper_id=payload.paperId, message=_MARKED_NOT_SHOWN_DETAIL
                )
            else:
                log.exception("marking_run_failed", upload_id=str(owned.id))
                # Only a failure written for the student is shown as is; anything else (a
                # database error, a bug, an upstream outage) can quote SQL and its
                # parameters, so it stays in the log.
                message = (
                    str(exc) if isinstance(exc, _STUDENT_FACING_ERRORS) else MARKING_FAILED_MESSAGE
                )
                stop_progress(message)
                bus.publish(EventType.ERROR, paper_id=payload.paperId, message=message)
                end_run(UploadStatus.failed)
        finally:
            # Before ``publish_done``, so the final progress write and the
            # ``complete`` frame are in before the stream ends. Idempotent: the
            # failure paths above have already stopped it.
            if recorder is not None:
                recorder.stop()
            bus.publish_done()

    return _ClaimedStreamingResponse(
        bus_event_stream(run, run_id=run_scope),
        give_back=give_back_unstarted,
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


# ── Standings ─────────────────────────────────────────────────────────────────


@router.get("/student/standings", response_model=StandingsDTO)
def student_standings(
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    history_store: Annotated[HistoryStoreProtocol, Depends(get_history_store)],
) -> StandingsDTO:
    """Return the student's standings summary.

    Data-backed: ``paperCount`` (total recorded papers), ``streakDays`` (distinct
    recorded-paper calendar days), and per-subject ``papers`` counts.
    **Structurally empty:** each subject ``rank`` — cross-student ranking needs a
    cohort the single-student store cannot provide — and the leaderboard boards,
    which are omitted entirely (no peer data source).

    The two counts that say *papers* count papers (``is_paper``, origin only —
    a paper with an unreadable grade is still a paper the student sat);
    ``streakDays`` counts **all** activity, quizzes included, because a quiz is
    a day the student showed up and the whole point of a streak is to say so
    (``docs/quiz-model.md`` §5).
    """
    history = history_store.load(auth.user_id)
    papers = [record for record in history.records if is_paper(record)]
    by_code: dict[str, int] = {}
    for record in papers:
        by_code[record.metadata.subject_code] = by_code.get(record.metadata.subject_code, 0) + 1

    palette: list[VizColor] = ["ok", "t1", "t2", "accent", "warn"]
    subject_ranks = [
        SubjectRankDTO(
            code=code,
            name=code,
            rank="",
            color=palette[i % len(palette)],
            papers=count,
        )
        for i, (code, count) in enumerate(sorted(by_code.items()))
    ]

    streak_days = len({r.recorded_at[:10] for r in history.records})
    return StandingsDTO(
        subjectRanks=subject_ranks,
        paperCount=len(papers),
        streakDays=streak_days,
    )


# ── Classes (join by code) ────────────────────────────────────────────────────


@router.post("/student/classes/join", response_model=JoinClassResponseDTO)
def student_join_class(
    payload: JoinClassRequestDTO,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[ClassService, Depends(get_class_service)],
    notifications: Annotated[NotificationService, Depends(get_notification_service)],
    transport: Annotated[NotificationTransport, Depends(get_push_transport)],
) -> JoinClassResponseDTO:
    """Self-enrol the authenticated student into a class via its join code.

    Identity is always the authenticated caller (``auth.user_id``), never a
    caller-supplied id (D1.6 — the IDOR pattern the two former ``studentId``
    body fields were removed for). Idempotent: re-joining an already-enrolled
    class is a no-op. An unknown code is a clean 404, never a 500.

    Tutoring SPEC §c.4 (SC-2d), no guard change: a new enrolment in a
    school-less class whose teacher holds a tutor profile queues an email to
    each of the student's linked parents in the enrolment's transaction, and
    sends each an inbox notice here, after commit.

    A teacher with no free seat refuses the join with a 409 ``no_free_seat`` (paymob
    billing Phase 03); nothing is enrolled. A 409 ``conflict`` means the caller's
    account can't hold a seat with this teacher (``team_error_to_http``). Re-joining a
    class the caller is already in never fails on seats.
    """
    try:
        joined = service.join_by_code_with_notice(auth.user_id, payload.joinCode)
    except JoinCodeError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TeamError as exc:
        raise team_error_to_http(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    send_after_commit(
        tutor_class_join_notices(joined.tutor_join), service=notifications, transport=transport
    )
    return JoinClassResponseDTO(classId=str(joined.row.class_id), className=joined.row.name)


@router.get("/student/tutor-access/classes", response_model=ClassAccessDTO)
def student_class_access(
    response: Response,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[ClassService, Depends(get_class_service)],
) -> ClassAccessDTO:
    """S16: the classes whose teacher sees the caller's progress through the roster (SC-2e).

    Exactly the caller's own enrolments (O25), so identity is structurally
    ``auth.user_id``. ``leavable`` marks the school-less classes S17 can
    leave; ``teacherIsYourTutor`` marks a class teacher who is also the
    caller's tutor (XT-2). ``Cache-Control: private, no-store`` (SPEC §b.5):
    this router keeps its own route class, so the header is set here.
    """
    response.headers["Cache-Control"] = NO_STORE
    return ClassAccessDTO(
        items=[
            ClassAccessItemDTO(
                classId=str(item.class_id),
                className=item.class_name,
                teacherName=item.teacher_name,
                schoolName=item.school_name,
                leavable=item.leavable,
                teacherIsYourTutor=item.teacher_is_your_tutor,
            )
            for item in service.class_access_for_student(auth.user_id)
        ]
    )


# ── Parent links (list/revoke) ──────────────────────────────────────────────
#
# Linking itself now happens only through a child-issued invite redeemed at
# ``POST /api/invites/{code}/redeem`` (spec §4) — there is no
# student-initiated "invite by phone" route any more (retired alongside
# ``ParentLinkService.link``, D3.11's phone-OTP direction). These two routes
# are what is left: reading and revoking the links that redemption created.


@router.get("/student/parent-links", response_model=ParentLinkListDTO)
def student_list_parent_links(
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[ParentLinkService, Depends(get_parent_link_service)],
) -> ParentLinkListDTO:
    """Return every parent linked to the authenticated student.

    Identity is always the authenticated caller (``auth.user_id``), never a
    caller-supplied id (D1.6's IDOR discipline, matching ``student_join_class``).
    """
    parents = service.list_parents(auth.user_id)
    return ParentLinkListDTO(
        parents=[
            LinkedParentDTO(
                parentId=str(p.parent_id),
                displayName=p.display_name,
                email=p.email,
                phone=p.phone,
            )
            for p in parents
        ]
    )


@router.delete("/student/parent-links/{parent_id}", status_code=204)
def student_unlink_parent(
    parent_id: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[ParentLinkService, Depends(get_parent_link_service)],
    notifications: Annotated[NotificationService, Depends(get_notification_service)],
    transport: Annotated[NotificationTransport, Depends(get_push_transport)],
) -> None:
    """Revoke a parent's link to the authenticated student. Idempotent.

    Revoking a link that does not exist (already revoked, or never granted)
    is a silent no-op, not an error — mirrors ``ClassService.remove_student``.

    Tutoring SPEC §c.4 (SC-1 a), no guard change: a removal records a
    ``parent_link_events(unlinked)`` row and queues the unlinked parent's
    email in the delete's transaction; the parent's inbox notice is sent here,
    after commit. A no-op writes and sends nothing.
    """
    try:
        change = service.unlink_with_event(auth.user_id, parent_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    send_after_commit(
        parent_link_change_notices(change), service=notifications, transport=transport
    )


# ── Parent invites (child-issued, spec §4) ──────────────────────────────────


def _parent_invite_url(code: str, settings: Settings) -> str:
    """Build the ``/join/:code`` link a parent invite resolves to (spec §4).

    ``settings.email.app_base_url`` is the same origin
    ``ResendEmailProvider._absolute`` already joins every mailed link onto —
    reused here rather than re-derived, so a parent invite's link and an
    email-verification link always point at the same deployment.
    """
    return f"{settings.email.app_base_url}/join/{code}"


def _invite_link_to_dto(invite: Invite, settings: Settings) -> ParentInviteLinkDTO:
    """Convert a single-use parent-invite row to its wire DTO.

    ``expires_at`` is guaranteed set on every row this converts:
    :meth:`~lemely.db.invite_repo.InviteService.mint_parent_invite` is only
    ever called here with ``reusable=False``, and ``list_parent_invites``
    deals only in single-use links — both always carry the 7-day expiry
    (spec §3). The reusable code, whose ``expires_at`` is ``NULL``, is
    surfaced separately (:class:`~lemely.web.schemas_parent.ParentCodeDTO`)
    and never passed to this converter.

    Raises:
        ValueError: ``invite.expires_at`` is ``None`` — the invariant above
            does not hold for this row. An explicit raise rather than an
            ``assert``: an assert vanishes under ``python -O``, turning a
            documented invariant into a bare ``AttributeError`` on the
            ``.isoformat()`` call below instead of a clear, intentional
            failure.
    """
    if invite.expires_at is None:
        raise ValueError(f"Single-use parent invite {invite.code!r} has no expiry")
    return ParentInviteLinkDTO(
        code=invite.code,
        url=_parent_invite_url(invite.code, settings),
        expiresAt=invite.expires_at.isoformat(),
    )


def _raise_for_invite_error(exc: InviteError) -> NoReturn:
    """Map a bare :class:`~lemely.db.invite_repo.InviteError` to an HTTP failure.

    :meth:`~lemely.db.invite_repo.InviteService.get_or_create_parent_code`,
    :meth:`~lemely.db.invite_repo.InviteService.mint_parent_invite` and
    :meth:`~lemely.db.invite_repo.InviteService.rotate_parent_code` all raise
    this one type for two different conditions, distinguished only by
    message — the service module defines no dedicated subclass for either,
    and this router does not own that module (D1.10-style layering) so it
    cannot add one:

    - "Unknown user" (the authenticated caller's own ``users`` row is gone).
      Unreachable in practice — every caller here is ``auth.user_id`` from a
      validated token — but a definite **404** rather than a fault if it
      ever is reached.
    - Everything else: a code-collision search exhausted after
      ``_INVITE_CODE_MAX_ATTEMPTS`` attempts, or the rare reusable-code race
      ``uq_invites_reusable_child`` itself catches. Both are retry-worthy,
      mapped to **503** rather than a bare fault the client has no cue to
      act on.
    """
    if str(exc).startswith("Unknown user:"):
        raise HTTPException(status_code=404, detail="Unknown user.") from exc
    raise HTTPException(
        status_code=503, detail="Could not mint an invite code right now. Please try again."
    ) from exc


_SMALL_NUMBER_WORDS = {
    1: "one",
    2: "two",
    3: "three",
    4: "four",
    5: "five",
    6: "six",
    7: "seven",
    8: "eight",
    9: "nine",
    10: "ten",
}


def _spelled_out(n: int) -> str:
    """Spell a small integer out in prose, falling back to the digit past ten.

    Used only for :data:`~lemely.db.invite_repo.MAX_LIVE_PARENT_LINKS` in the
    409 detail below, so that constant's cap can change without also hunting
    down a hard-coded English word for it — the failure mode a literal
    ``"five"`` in the f-string would otherwise reintroduce.
    """
    return _SMALL_NUMBER_WORDS.get(n, str(n))


@router.get("/student/parent-invites", response_model=ParentInvitesDTO)
def student_parent_invites(
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[InviteService, Depends(get_invite_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ParentInvitesDTO:
    """Return the authenticated student's reusable parent code and pending links.

    The reusable code is minted lazily
    (:meth:`~lemely.db.invite_repo.InviteService.get_or_create_parent_code`)
    so this screen never shows an empty state for it, mirroring the
    "a class always has a join code" rule that method's own docstring cites.
    ``links`` lists only live, unredeemed single-use links, oldest first.
    """
    try:
        code_invite = service.get_or_create_parent_code(auth.user_id)
    except InviteError as exc:
        _raise_for_invite_error(exc)
    links = service.list_parent_invites(auth.user_id)
    return ParentInvitesDTO(
        code=ParentCodeDTO(
            code=code_invite.code, url=_parent_invite_url(code_invite.code, settings)
        ),
        links=[_invite_link_to_dto(link, settings) for link in links],
    )


@router.post("/student/parent-invites", response_model=ParentInviteLinkDTO)
def student_mint_parent_invite(
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[InviteService, Depends(get_invite_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ParentInviteLinkDTO:
    """Mint a fresh single-use parent invite link (7-day expiry, spec §3).

    Identity is always the authenticated caller (``auth.user_id``), never a
    caller-supplied id (D1.6's IDOR discipline, matching every other route on
    this router). Capped at
    :data:`~lemely.db.invite_repo.MAX_LIVE_PARENT_LINKS` live, unredeemed
    links at a time (final review I-6) — each is independently revocable, so
    a student who hits the cap can free a slot by revoking one rather than
    waiting out an expiry.
    """
    try:
        invite = service.mint_parent_invite(auth.user_id, reusable=False)
    except InviteLimitReachedError as exc:
        raise HTTPException(
            status_code=409,
            detail=(
                f"You already have {_spelled_out(MAX_LIVE_PARENT_LINKS)} unused links. "
                "Revoke one or wait for it to expire."
            ),
        ) from exc
    except InviteError as exc:
        _raise_for_invite_error(exc)
    return _invite_link_to_dto(invite, settings)


@router.delete("/student/parent-invites/{code}", status_code=204)
def student_revoke_parent_invite(
    code: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[InviteService, Depends(get_invite_service)],
) -> None:
    """Revoke a single-use parent invite link belonging to the authenticated student.

    An unknown code, another student's code, and the reusable code all map to
    the identical 404 —
    :meth:`~lemely.db.invite_repo.InviteService.revoke_parent_invite`'s own
    disclosure discipline: a student learns nothing about a code they do not
    own.
    """
    try:
        service.revoke_parent_invite(auth.user_id, code)
    except InviteNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/student/parent-invites/code/rotate", response_model=ParentCodeDTO)
def student_rotate_parent_code(
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[InviteService, Depends(get_invite_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ParentCodeDTO:
    """Replace the authenticated student's reusable parent code with a fresh one.

    The old code stops resolving the instant this returns
    (:meth:`~lemely.db.invite_repo.InviteService.rotate_parent_code` deletes
    it in the same transaction the new one is inserted in) — a parent still
    holding it must be given the new one directly, there is no grace period.
    """
    try:
        invite = service.rotate_parent_code(auth.user_id)
    except InviteError as exc:
        _raise_for_invite_error(exc)
    return ParentCodeDTO(code=invite.code, url=_parent_invite_url(invite.code, settings))
