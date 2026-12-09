"""``POST /student/correct`` claims the upload's run before it starts one (issue #296).

Cloud Run cuts a request at 300 s, and a student whose paper waits that long sees
"Marking stopped" and a "Start marking again" button that re-POSTs the same paper.
The first run is still going (the worker thread outlives the stream), so a second
POST with no claim guard started a second paid run for one scan. The teacher path
already refuses this through ``TeacherPaperRepository.claim_run``; the student route
must do the same: the second POST is a 409, and it holds nothing.

These tests call the route function directly with in-memory stand-ins, so they need
no database and no model. What they prove is the route's contract with the claim:
it asks the repository, and a lost claim is a refusal that releases its usage hold.
The claim's own SQL (one conditional ``UPDATE``, a stale ``processing`` row
reclaimable, a deleted row never) is proven against Postgres in
``tests/test_upload_repo_claim.py``.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from starlette.requests import ClientDisconnect

from lemely.db.models.enums import UploadStatus
from lemely.db.upload_repo import OwnedUpload
from lemely.web.deps import AuthContext
from lemely.web.routers import student
from lemely.web.schemas_student import CorrectRequest

_USER_ID = str(uuid.uuid4())
_TOKEN = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)


@dataclass
class _Job:
    """A usage job that records whether its hold was given back."""

    released: int = 0
    released_in: int = 0

    def release(self) -> None:
        self.released += 1

    def release_in(self, _session: object) -> None:
        self.released_in += 1


@dataclass
class _Meter:
    """A meter that hands out one recording job per ``reserve``."""

    jobs: list[_Job] = field(default_factory=list)

    def authorize(self, request: object) -> object:
        return request

    def reserve(self, ctx: object) -> _Job:
        job = _Job()
        self.jobs.append(job)
        return job


class _UploadRepo:
    """In-memory stand-in for ``StudentUploadRepository`` with a single-row claim."""

    def __init__(self, upload_id: uuid.UUID, status: UploadStatus = UploadStatus.pending) -> None:
        self.upload = OwnedUpload(
            id=upload_id, storage_path="u/scan.pdf", original_filename="s.pdf"
        )
        self.status = status
        self.claims: list[timedelta] = []
        self.ended: list[UploadStatus | None] = []

    def get_owned_upload(self, *, user_id: str, upload_id: str) -> OwnedUpload | None:
        return self.upload if upload_id == str(self.upload.id) else None

    def claim_run(self, upload_id: uuid.UUID, *, stale_after: timedelta) -> datetime | None:
        self.claims.append(stale_after)
        if self.status is UploadStatus.processing:
            return None
        self.status = UploadStatus.processing
        return _TOKEN

    def set_status(
        self,
        upload_id: uuid.UUID,
        status: UploadStatus | None,
        token: datetime | None = None,
        *,
        before_commit: Any = None,
    ) -> bool:
        assert token == _TOKEN
        self.ended.append(status)
        return True


def _correct(repo: _UploadRepo, meter: _Meter) -> StreamingResponse:
    """Call the route function the way FastAPI would, with stand-ins for everything it injects."""
    unused: Any = SimpleNamespace()
    return student.student_correct(
        payload=CorrectRequest(paperId=str(repo.upload.id)),
        auth=AuthContext(user_id=_USER_ID, role="student"),
        _verified=AuthContext(user_id=_USER_ID, role="student"),
        upload_repo=cast("Any", repo),
        attempt_repo=unused,
        gemini_client=unused,
        settings=unused,
        storage_backend=unused,
        corpus=unused,
        xp_service=unused,
        notification_service=unused,
        push_transport=unused,
        history_store=unused,
        profile_service=unused,
        class_service=unused,
        parent_service=unused,
        zones=unused,
        progress_repo=unused,
        catalogue=unused,
        meter=cast("Any", meter),
    )


def test_a_second_post_while_the_first_run_is_live_is_refused_with_409() -> None:
    repo = _UploadRepo(uuid.uuid4())
    meter = _Meter()

    first = _correct(repo, meter)
    assert isinstance(first, StreamingResponse)

    with pytest.raises(HTTPException) as refused:
        _correct(repo, meter)

    assert refused.value.status_code == 409
    # The refused request held a reservation of its own and gives it back; the run that
    # won the claim keeps its hold.
    assert [job.released for job in meter.jobs] == [0, 1]


def test_the_claim_uses_the_window_the_lost_run_card_uses() -> None:
    repo = _UploadRepo(uuid.uuid4())

    _correct(repo, _Meter())

    assert repo.claims == [student.MARKING_RUN_STALE_AFTER]


def test_a_paper_that_is_not_running_is_claimed_and_streams() -> None:
    for status in (UploadStatus.pending, UploadStatus.failed, UploadStatus.complete):
        repo = _UploadRepo(uuid.uuid4(), status)
        meter = _Meter()

        response = _correct(repo, meter)

        assert isinstance(response, StreamingResponse)
        assert repo.status is UploadStatus.processing
        assert [job.released for job in meter.jobs] == [0]


def _disconnected_before_the_stream_starts(response: StreamingResponse) -> None:
    """Drive ``response`` as the server does when the client is gone before the first read."""

    async def receive() -> dict[str, str]:
        return {"type": "http.disconnect"}

    async def send(_message: object) -> None:
        raise OSError("client gone")

    async def drive() -> None:
        with pytest.raises(ClientDisconnect):
            await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)

    asyncio.run(drive())


def test_a_claim_whose_stream_never_starts_is_given_back() -> None:
    """A client that drops before the first read leaves no worker to end the run.

    The claim was taken in the request, ahead of the stream, so nothing else would close it:
    the paper would read ``processing`` (and a retry a 409) until the stale window passed.
    """
    repo = _UploadRepo(uuid.uuid4())
    meter = _Meter()

    response = _correct(repo, meter)
    _disconnected_before_the_stream_starts(response)

    assert repo.ended == [UploadStatus.failed]


def test_a_run_that_started_is_never_given_back_by_the_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once the worker runs, the run alone ends the paper; the stream's close adds nothing."""
    repo = _UploadRepo(uuid.uuid4())

    async def started(run: Any, **_kwargs: object) -> Any:
        run()  # the worker ran (it fails at once here: the job stand-in cannot run)
        yield "data: [DONE]\n\n"

    monkeypatch.setattr("lemely.web.sse.bus_event_stream", started)
    response = _correct(repo, _Meter())
    sent: list[object] = []

    async def receive() -> dict[str, str]:
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    async def send(message: object) -> None:
        sent.append(message)

    asyncio.run(response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send))

    assert sent  # the stream ran to its end
    assert repo.ended == [UploadStatus.failed]  # the run's own end, once
