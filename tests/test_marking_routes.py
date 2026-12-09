"""GET /api/marking/{id}/progress and /events (redesign L6)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import anyio
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from lemely.db.catalogue_repo import INACTIVE_UPLOAD_MESSAGE, PRACTICAL_PAPER_MESSAGE
from lemely.db.history_repo import DbHistoryStore
from lemely.db.marking_progress_repo import MarkingProgressRepository
from lemely.db.missing_pages_drain import RELEASED_RUN_MESSAGE
from lemely.db.models.attempts import Attempt, Upload
from lemely.db.models.enums import Role, SessionMonth, UploadStatus
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.teacher_paper_repo import TeacherPaperRepository
from lemely.db.upload_repo import StudentUploadRepository
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_catalogue_service,
    get_history_store,
    get_student_upload_repo,
    get_teacher_paper_repo,
)
from lemely.web.routers.student import MARKING_FAILED_MESSAGE, MARKING_RUN_STALE_AFTER
from lemely.web.routers.teacher import NO_SCHEME_MESSAGE
from lemely.web.schemas_marking import MarkingProgressDTO
from lemely.web.services.grading import TEACHER_BINDING_HELD_MESSAGE
from lemely.web.services.marking_progress import get_marking_progress_repo, progress_event_stream
from tests.marking_fixtures import (  # noqa: F401
    pg_sessionmaker,
    seed_teacher_paper,
    seed_upload,
    seed_user,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.web.services.marking_progress import RunStatus


class _NoCatalogue:
    def subjects(self) -> list[object]:
        return []


def _client(sm: sessionmaker[Session], user_id: uuid.UUID, role: Role) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=str(user_id), role=role.value
    )
    app.dependency_overrides[get_student_upload_repo] = lambda: StudentUploadRepository(sm)
    app.dependency_overrides[get_teacher_paper_repo] = lambda: TeacherPaperRepository(
        sm, stale_after=timedelta(minutes=15)
    )
    app.dependency_overrides[get_marking_progress_repo] = lambda: MarkingProgressRepository(sm)
    app.dependency_overrides[get_catalogue_service] = _NoCatalogue
    return TestClient(app)


def _age_upload(sm: sessionmaker[Session], paper_id: uuid.UUID, by: timedelta) -> None:
    with sm.begin() as session:
        session.execute(
            sa.update(Upload).where(Upload.id == paper_id).values(updated_at=datetime.now(UTC) - by)
        )


def _age_teacher_paper(sm: sessionmaker[Session], paper_id: uuid.UUID, by: timedelta) -> None:
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == paper_id)
            .values(updated_at=datetime.now(UTC) - by)
        )


def test_student_reads_own_progress(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.processing)
    repo = MarkingProgressRepository(sm)
    attempt = repo.reset(pid, owner_kind="student")
    repo.seed_questions(pid, ["1", "2", "3"], attempt=attempt)
    repo.mark_question(pid, "1", attempt=attempt)
    body = _client(sm, student, Role.student).get(f"/api/marking/{pid}/progress").json()
    assert body["status"] == "processing"
    assert body["stage"] == "mark"
    assert body["done"] == 1 and body["total"] == 3
    assert body["questions"][0] == {"id": "1", "state": "done", "blank": None}
    assert body["lost"] is False
    assert body["etaSeconds"] is None  # fewer than two questions marked


def test_student_with_no_progress_row_reports_zero(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.pending)
    body = _client(sm, student, Role.student).get(f"/api/marking/{pid}/progress").json()
    assert body["status"] == "pending"
    assert (body["stage"], body["done"], body["total"], body["questions"]) == (None, 0, None, [])
    assert body["paper"] is None and body["error"] is None and body["missingPages"] == []


def test_student_run_that_outlived_the_window_is_lost(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.processing)
    _age_upload(sm, pid, MARKING_RUN_STALE_AFTER + timedelta(minutes=1))
    body = _client(sm, student, Role.student).get(f"/api/marking/{pid}/progress").json()
    assert body["status"] == "processing" and body["lost"] is True
    assert body["etaSeconds"] is None


def test_a_finished_upload_is_never_lost(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.failed)
    _age_upload(sm, pid, MARKING_RUN_STALE_AFTER + timedelta(hours=1))
    body = _client(sm, student, Role.student).get(f"/api/marking/{pid}/progress").json()
    assert body["status"] == "failed" and body["lost"] is False


def test_student_progress_never_carries_the_stored_failure_text(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.failed)
    repo = MarkingProgressRepository(sm)
    attempt = repo.reset(pid, owner_kind="student")
    repo.set_error(pid, "psycopg.OperationalError: host=db.internal secret-detail", attempt=attempt)
    resp = _client(sm, student, Role.student).get(f"/api/marking/{pid}/progress")
    assert resp.json()["status"] == "failed"
    assert "secret-detail" not in resp.text and "db.internal" not in resp.text


def test_foreign_student_gets_404(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    pid = seed_upload(sm, seed_user(sm))
    other = seed_user(sm)
    assert _client(sm, other, Role.student).get(f"/api/marking/{pid}/progress").status_code == 404


def test_foreign_student_cannot_tell_a_real_paper_from_a_missing_one(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    pid = seed_upload(sm, seed_user(sm))
    client = _client(sm, seed_user(sm), Role.student)
    absent = uuid.uuid4()
    real = client.get(f"/api/marking/{pid}/progress")
    missing = client.get(f"/api/marking/{absent}/progress")
    assert real.status_code == missing.status_code == 404
    assert real.json() == {"detail": f"Unknown paper: {pid}"}
    assert missing.json() == {"detail": f"Unknown paper: {absent}"}


def test_malformed_id_is_404(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    assert (
        _client(sm, seed_user(sm), Role.student).get("/api/marking/not-a-uuid/progress").status_code
        == 404
    )


def test_malformed_id_is_404_for_staff_too(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    assert (
        _client(sm, teacher, Role.teacher).get("/api/marking/not-a-uuid/progress").status_code
        == 404
    )


def test_parent_role_is_refused(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    pid = seed_upload(sm, seed_user(sm))
    parent = seed_user(sm, Role.parent)
    assert _client(sm, parent, Role.parent).get(f"/api/marking/{pid}/progress").status_code == 403


def test_a_teacher_cannot_read_a_student_upload(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    pid = seed_upload(sm, seed_user(sm), status=UploadStatus.processing)
    teacher = seed_user(sm, Role.teacher)
    assert _client(sm, teacher, Role.teacher).get(f"/api/marking/{pid}/progress").status_code == 404


def test_a_student_cannot_read_a_teacher_paper(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    pid = seed_teacher_paper(sm, seed_user(sm, Role.teacher))
    student = seed_user(sm)
    assert _client(sm, student, Role.student).get(f"/api/marking/{pid}/progress").status_code == 404


def test_teacher_progress_comes_from_the_row(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    pid = seed_teacher_paper(
        sm,
        teacher,
        status=UploadStatus.processing,
        stage="mark",
        progress_index=5,
        progress_total=12,
        run_started_at=datetime.now(UTC),
    )
    body = _client(sm, teacher, Role.teacher).get(f"/api/marking/{pid}/progress").json()
    assert (body["stage"], body["done"], body["total"], body["questions"]) == ("mark", 5, 12, [])


def test_teacher_waiting_for_the_slot_is_queued(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    pid = seed_teacher_paper(sm, teacher, status=UploadStatus.processing, stage="queued")
    body = _client(sm, teacher, Role.teacher).get(f"/api/marking/{pid}/progress").json()
    assert (body["status"], body["stage"]) == ("processing", "queued")


def test_teacher_detect_phase_has_no_stage(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    pid = seed_teacher_paper(sm, teacher, status=UploadStatus.processing, stage="detect")
    body = _client(sm, teacher, Role.teacher).get(f"/api/marking/{pid}/progress").json()
    assert body["stage"] is None


def test_teacher_complete_paper_is_done(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    pid = seed_teacher_paper(sm, teacher, status=UploadStatus.complete, stage="mark")
    body = _client(sm, teacher, Role.teacher).get(f"/api/marking/{pid}/progress").json()
    assert (body["status"], body["stage"]) == ("complete", "done")


def test_teacher_stale_run_is_lost(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    pid = seed_teacher_paper(sm, teacher, status=UploadStatus.processing, stage="mark")
    _age_teacher_paper(sm, pid, timedelta(hours=1))
    body = _client(sm, teacher, Role.teacher).get(f"/api/marking/{pid}/progress").json()
    assert body["lost"] is True


def test_teacher_no_scheme_failure_reports_the_stage_and_its_sentence(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    pid = seed_teacher_paper(sm, teacher, status=UploadStatus.failed, error=NO_SCHEME_MESSAGE)
    body = _client(sm, teacher, Role.teacher).get(f"/api/marking/{pid}/progress").json()
    assert (body["status"], body["stage"], body["error"]) == (
        "failed",
        "no_scheme",
        NO_SCHEME_MESSAGE,
    )


def test_teacher_binding_held_sentence_is_passed_through(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    pid = seed_teacher_paper(
        sm, teacher, status=UploadStatus.failed, error=TEACHER_BINDING_HELD_MESSAGE
    )
    body = _client(sm, teacher, Role.teacher).get(f"/api/marking/{pid}/progress").json()
    assert body["error"] == TEACHER_BINDING_HELD_MESSAGE


def test_teacher_drained_run_sentence_is_passed_through(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    pid = seed_teacher_paper(sm, teacher, status=UploadStatus.failed, error=RELEASED_RUN_MESSAGE)
    body = _client(sm, teacher, Role.teacher).get(f"/api/marking/{pid}/progress").json()
    assert body["error"] == RELEASED_RUN_MESSAGE


def test_teacher_failure_with_exception_text_is_replaced_by_the_generic_sentence(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    pid = seed_teacher_paper(
        sm,
        teacher,
        status=UploadStatus.failed,
        error="Grading failed: 429 RESOURCE_EXHAUSTED key=AIza-secret-detail",
    )
    resp = _client(sm, teacher, Role.teacher).get(f"/api/marking/{pid}/progress")
    assert resp.json()["error"] == MARKING_FAILED_MESSAGE
    assert "secret-detail" not in resp.text and "RESOURCE_EXHAUSTED" not in resp.text


def test_other_teacher_gets_404(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    pid = seed_teacher_paper(sm, seed_user(sm, Role.teacher))
    other = seed_user(sm, Role.teacher)
    assert _client(sm, other, Role.teacher).get(f"/api/marking/{pid}/progress").status_code == 404


def test_no_scheme_stage_is_reported(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.failed)
    repo = MarkingProgressRepository(sm)
    attempt = repo.reset(pid, owner_kind="student")
    repo.set_stage(pid, "no_scheme", attempt=attempt)
    body = _client(sm, student, Role.student).get(f"/api/marking/{pid}/progress").json()
    assert (body["status"], body["stage"]) == ("failed", "no_scheme")


def test_student_refused_run_shows_its_refusal_sentence(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """A practical test or retired subject: the stage and the one sentence written for it."""
    sm = pg_sessionmaker
    student = seed_user(sm)
    repo = MarkingProgressRepository(sm)
    for sentence in (PRACTICAL_PAPER_MESSAGE, INACTIVE_UPLOAD_MESSAGE):
        pid = seed_upload(sm, student, status=UploadStatus.failed)
        attempt = repo.reset(pid, owner_kind="student")
        repo.set_stage(pid, "refused", attempt=attempt)
        repo.set_error(pid, sentence, attempt=attempt)
        body = _client(sm, student, Role.student).get(f"/api/marking/{pid}/progress").json()
        assert (body["status"], body["stage"], body["error"]) == ("failed", "refused", sentence)


def test_student_refused_stage_never_leaks_other_stored_text(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.failed)
    repo = MarkingProgressRepository(sm)
    attempt = repo.reset(pid, owner_kind="student")
    repo.set_stage(pid, "refused", attempt=attempt)
    repo.set_error(pid, "psycopg.OperationalError: host=db.internal secret-detail", attempt=attempt)
    resp = _client(sm, student, Role.student).get(f"/api/marking/{pid}/progress")
    assert resp.json()["error"] is None
    assert "secret-detail" not in resp.text


def test_teacher_refusal_reports_the_refused_stage_and_its_sentence(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    pid = seed_teacher_paper(sm, teacher, status=UploadStatus.failed, error=PRACTICAL_PAPER_MESSAGE)
    body = _client(sm, teacher, Role.teacher).get(f"/api/marking/{pid}/progress").json()
    assert (body["status"], body["stage"], body["error"]) == (
        "failed",
        "refused",
        PRACTICAL_PAPER_MESSAGE,
    )


def test_events_endpoint_streams_a_terminal_frame(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.complete)
    resp = _client(sm, student, Role.student).get(f"/api/marking/{pid}/events")
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers["x-accel-buffering"] == "no"
    assert resp.headers["cache-control"] == "no-cache, no-transform"
    frames = [f for f in resp.text.split("\n\n") if f]
    first = json.loads(frames[0].removeprefix("data: "))
    assert first["type"] == "progress" and first["progress"]["status"] == "complete"
    assert frames[-1] == "data: [DONE]"


def test_events_endpoint_404s_before_streaming(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    pid = seed_upload(sm, seed_user(sm))
    resp = _client(sm, seed_user(sm), Role.student).get(f"/api/marking/{pid}/events")
    assert resp.status_code == 404
    assert not resp.headers["content-type"].startswith("text/event-stream")


def test_events_endpoint_refuses_a_parent(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    pid = seed_upload(sm, seed_user(sm))
    parent = seed_user(sm, Role.parent)
    assert _client(sm, parent, Role.parent).get(f"/api/marking/{pid}/events").status_code == 403


def test_events_endpoint_ends_on_a_lost_run(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.processing)
    _age_upload(sm, pid, MARKING_RUN_STALE_AFTER + timedelta(minutes=1))
    resp = _client(sm, student, Role.student).get(f"/api/marking/{pid}/events")
    frames = [f for f in resp.text.split("\n\n") if f]
    assert json.loads(frames[0].removeprefix("data: "))["progress"]["lost"] is True
    assert frames[-1] == "data: [DONE]"


def test_get_detail_is_owner_only(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    owner = seed_user(sm)
    pid = seed_upload(sm, owner, status=UploadStatus.complete, filename="maths.pdf")
    repo = StudentUploadRepository(sm)
    detail = repo.get_detail(user_id=str(owner), upload_id=str(pid))
    assert detail is not None
    assert detail.id == pid and detail.status is UploadStatus.complete
    assert detail.original_filename == "maths.pdf" and detail.content_type == "application/pdf"
    assert detail.storage_path == f"uploads/{owner}/{pid.hex}/maths.pdf"
    assert detail.metadata is None
    assert repo.get_detail(user_id=str(seed_user(sm)), upload_id=str(pid)) is None
    assert repo.get_detail(user_id=str(owner), upload_id="not-a-uuid") is None
    assert repo.get_detail(user_id=str(owner), upload_id=str(uuid.uuid4())) is None


def _dto(status: RunStatus, done: int = 0) -> MarkingProgressDTO:
    return MarkingProgressDTO(
        paperId="p",
        status=status,
        stage="mark",
        lost=False,
        questions=[],
        done=done,
        total=3,
        etaSeconds=None,
        paper=None,
        error=None,
        missingPages=[],
    )


def _run_stream(dtos: list[MarkingProgressDTO], **kw: object) -> list[str]:
    it = iter(dtos)
    last = {"v": dtos[0]}

    def load() -> MarkingProgressDTO:
        last["v"] = next(it, last["v"])
        return last["v"]

    clock = {"t": 0.0}

    async def sleep(seconds: float) -> None:
        clock["t"] += seconds

    async def collect() -> list[str]:
        return [
            f
            async for f in progress_event_stream(
                load,
                clock=lambda: clock["t"],
                sleep=sleep,
                **kw,  # type: ignore[arg-type]
            )
        ]

    return anyio.run(collect)


def test_stream_sends_changes_only_and_ends_on_terminal() -> None:
    frames = _run_stream(
        [_dto("processing", 1), _dto("processing", 1), _dto("processing", 2), _dto("complete", 3)]
    )
    progress = [f for f in frames if f.startswith("data: {")]
    assert len(progress) == 3
    assert frames[-1] == "data: [DONE]\n\n"


def test_every_progress_stage_and_recent_kind_is_known_to_each_list_that_names_them() -> None:
    """A stage or kind added in one place and missed in another is a 500 or a lost row."""
    from typing import get_args

    from lemely.db.marking_progress_repo import STAGES
    from lemely.web.schemas_marking import RecentUploadDTO, StageLiteral
    from lemely.web.services.upload_batches import _KIND_ORDER

    assert set(get_args(StageLiteral)) == set(STAGES)
    assert "refused" in STAGES
    kinds = get_args(RecentUploadDTO.model_fields["kind"].annotation)
    assert set(kinds) == set(_KIND_ORDER)
    # The stored stage is a free String(16): no CHECK constraint, so no migration is needed.
    assert all(len(stage) <= 16 for stage in STAGES)


def test_stream_ends_on_a_refused_stage_even_before_the_status_is_written() -> None:
    refused = _dto("processing").model_copy(update={"stage": "refused"})
    frames = _run_stream([refused, refused])
    assert len([f for f in frames if f.startswith("data: {")]) == 1
    assert 'data: {"type": "reconnect"}\n\n' not in frames
    assert frames[-1] == "data: [DONE]\n\n"


def test_stream_heartbeats_and_reconnects() -> None:
    frames = _run_stream(
        [_dto("processing", 1)], poll_seconds=5.0, heartbeat_seconds=15.0, max_seconds=40.0
    )
    assert ": ping\n\n" in frames
    assert 'data: {"type": "reconnect"}\n\n' in frames
    assert frames[-1] == "data: [DONE]\n\n"


def test_stream_heartbeat_runs_from_the_last_frame_sent() -> None:
    """A change every 10 s keeps the browser fed: 15 s of silence never happens."""
    dtos = [_dto("processing", n) for n in (1, 1, 2, 2, 3, 3)] + [_dto("processing", 3)]
    frames = _run_stream(dtos, poll_seconds=5.0, heartbeat_seconds=15.0, max_seconds=30.0)
    assert ": ping\n\n" not in frames
    assert 'data: {"type": "reconnect"}\n\n' in frames


def test_stream_pings_once_per_silent_window() -> None:
    frames = _run_stream(
        [_dto("processing", 1)], poll_seconds=5.0, heartbeat_seconds=15.0, max_seconds=50.0
    )
    assert frames.count(": ping\n\n") == 3  # t = 15, 30, 45


@pytest.mark.parametrize("lost", [True])
def test_stream_ends_on_lost(lost: bool) -> None:
    dto = _dto("processing").model_copy(update={"lost": lost})
    frames = _run_stream([dto])
    assert frames[-1] == "data: [DONE]\n\n"


def test_stream_stops_when_the_browser_has_gone() -> None:
    async def gone() -> bool:
        return True

    frames = _run_stream([_dto("processing", 1)], is_disconnected=gone)
    assert [f for f in frames if f.startswith("data: {")] and "data: [DONE]\n\n" not in frames


def test_stream_ends_with_reconnect_when_a_load_fails() -> None:
    async def collect() -> list[str]:
        def load() -> MarkingProgressDTO:
            raise RuntimeError("db host=internal secret-detail")

        async def sleep(_: float) -> None:
            return None

        return [f async for f in progress_event_stream(load, sleep=sleep)]

    frames = anyio.run(collect)
    assert frames == ['data: {"type": "reconnect"}\n\n', "data: [DONE]\n\n"]
    assert all("secret-detail" not in f for f in frames)


def test_stream_frames_carry_no_unexpected_keys() -> None:
    frames = _run_stream([_dto("complete", 3)])
    payload = json.loads(frames[0].removeprefix("data: "))
    assert set(payload) == {"type", "progress"}
    assert set(payload["progress"]) == {
        "paperId",
        "status",
        "stage",
        "lost",
        "questions",
        "done",
        "total",
        "etaSeconds",
        "paper",
        "error",
        "missingPages",
        "link",
        "attemptId",
    }


# -- the result a finished student run opens (K36: a followed run, not the live stream) ------


def _seed_attempt(
    sm: sessionmaker[Session],
    owner: uuid.UUID,
    upload_id: uuid.UUID,
    *,
    recorded_at: datetime,
    grade: str = "B",
) -> uuid.UUID:
    attempt_id = uuid.uuid4()
    with sm.begin() as session:
        session.add(
            Attempt(
                id=attempt_id,
                user_id=owner,
                upload_id=upload_id,
                subject_code="0625",
                session_month=SessionMonth.may_june,
                session_year=2024,
                paper_number=4,
                paper_variant=1,
                awarded_marks=60,
                maximum_marks=80,
                percentage=75.0,
                grade=grade,
                recorded_at=recorded_at,
            )
        )
    return attempt_id


def _with_history(client: TestClient, sm: sessionmaker[Session]) -> TestClient:
    client.app.dependency_overrides[get_history_store] = lambda: DbHistoryStore(sm)  # type: ignore[attr-defined]
    return client


def test_a_followed_run_that_finished_opens_its_result(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """The screen follows ``/marking/{id}/events``, then opens the result it names.

    On develop the screen opened ``/student/result/<upload id>``, which the result route read
    as a history position and answered 404 ("result not found"). The progress row now carries
    the attempt, and that id opens the result.
    """
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.complete)
    attempt = _seed_attempt(sm, student, pid, recorded_at=datetime.now(UTC))
    client = _with_history(_client(sm, student, Role.student), sm)

    progress = client.get(f"/api/marking/{pid}/progress").json()
    assert progress["status"] == "complete"
    assert progress["attemptId"] == str(attempt)

    opened = client.get(f"/api/student/result/{progress['attemptId']}")
    assert opened.status_code == 200
    assert opened.json()["attemptId"] == str(attempt)
    assert opened.json()["grade"] == "B"


def test_the_upload_id_is_not_a_result_address(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """The id the screen already has (the upload) never opens a result: 404, as before."""
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.complete)
    _seed_attempt(sm, student, pid, recorded_at=datetime.now(UTC))
    client = _with_history(_client(sm, student, Role.student), sm)
    assert client.get(f"/api/student/result/{pid}").status_code == 404


def test_progress_names_the_latest_attempt_of_the_run(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """A re-marked paper has two attempts on one upload; the board opens the newer one."""
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.complete)
    now = datetime.now(UTC)
    _seed_attempt(sm, student, pid, recorded_at=now - timedelta(hours=1), grade="C")
    newer = _seed_attempt(sm, student, pid, recorded_at=now, grade="A")
    body = _client(sm, student, Role.student).get(f"/api/marking/{pid}/progress").json()
    assert body["attemptId"] == str(newer)


@pytest.mark.parametrize(
    "status", [UploadStatus.pending, UploadStatus.processing, UploadStatus.failed]
)
def test_an_unfinished_run_names_no_attempt(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    status: UploadStatus,
) -> None:
    """A re-run in flight must not point the screen at the previous run's result."""
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=status)
    _seed_attempt(sm, student, pid, recorded_at=datetime.now(UTC))
    body = _client(sm, student, Role.student).get(f"/api/marking/{pid}/progress").json()
    assert body["attemptId"] is None


def test_progress_names_no_attempt_once_the_student_deleted_it(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.complete)
    attempt = _seed_attempt(sm, student, pid, recorded_at=datetime.now(UTC))
    with sm.begin() as session:
        session.execute(
            sa.update(Attempt).where(Attempt.id == attempt).values(deleted_at=datetime.now(UTC))
        )
    body = _client(sm, student, Role.student).get(f"/api/marking/{pid}/progress").json()
    assert body["status"] == "complete" and body["attemptId"] is None


def test_a_teacher_paper_progress_names_no_student_attempt(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    pid = seed_teacher_paper(sm, teacher, status=UploadStatus.complete)
    body = _client(sm, teacher, Role.teacher).get(f"/api/marking/{pid}/progress").json()
    assert body["attemptId"] is None
