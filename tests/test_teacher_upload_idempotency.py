"""A teacher's ``POST /papers/upload`` retried with one ``Idempotency-Key`` (PR #385 follow-up).

Real Postgres (the throwaway database of ``pg_sessionmaker``), the real repository and route.
Object storage is the in-memory fake, the marking run an upload starts is recorded rather than
run, and the usage meter is a recorder, so what a retry costs (a hold, a stored scan, a run) is
read straight off the fakes.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.teacher_paper_repo import TeacherPaperRepository
from lemely.web.deps import get_teacher_paper_repo
from lemely.web.routers import teacher as teacher_router
from lemely.web.usage import get_usage_meter
from tests.bulk_upload_fixtures import PDF, Bulk, bulk  # noqa: F401
from tests.cover_link_fixtures import repo_for
from tests.marking_fixtures import pg_sessionmaker, seed_user  # noqa: F401

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session, sessionmaker

KEY = "upload-0001-aaaa"


# -- the repository --------------------------------------------------------------------------


def _create(
    repo: TeacherPaperRepository,
    owner: uuid.UUID,
    key: str | None,
    *,
    paper_id: uuid.UUID | None = None,
) -> uuid.UUID:
    pid = paper_id or uuid.uuid4()
    return repo.create(
        paper_id=pid,
        uploaded_by=owner,
        storage_path=f"teacher/{owner}/{pid.hex}/scan.pdf",
        scheme_storage_path=None,
        original_filename="scan.pdf",
        content_type="application/pdf",
        byte_size=len(PDF),
        own_batch=True,
        idempotency_key=key,
    )


def _rows(sm: sessionmaker[Session], owner: uuid.UUID) -> list[TeacherPaper]:
    with sm() as session:
        return list(
            session.scalars(sa.select(TeacherPaper).where(TeacherPaper.uploaded_by == owner))
        )


def test_a_second_create_with_the_same_key_returns_the_first_paper(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    repo, owner = repo_for(sm), seed_user(sm, Role.teacher)

    first = _create(repo, owner, KEY)
    second = _create(repo, owner, KEY)

    assert second == first
    assert [r.id for r in _rows(sm, owner)] == [first]
    assert repo.find_by_idempotency_key(uploaded_by=owner, key=KEY) == first


def test_the_key_is_per_uploader(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    repo = repo_for(sm)
    one, other = seed_user(sm, Role.teacher), seed_user(sm, Role.teacher)

    mine = _create(repo, one, KEY)
    theirs = _create(repo, other, KEY)

    assert mine != theirs
    assert repo.find_by_idempotency_key(uploaded_by=one, key=KEY) == mine
    assert repo.find_by_idempotency_key(uploaded_by=other, key=KEY) == theirs


def test_uploads_without_a_key_are_never_merged(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    repo, owner = repo_for(sm), seed_user(sm, Role.teacher)

    assert _create(repo, owner, None) != _create(repo, owner, None)
    assert len(_rows(sm, owner)) == 2


def test_a_deleted_paper_frees_its_key(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    repo, owner = repo_for(sm), seed_user(sm, Role.teacher)
    first = _create(repo, owner, KEY)
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == first)
            .values(deleted_at=datetime.now(UTC))
        )
    assert repo.find_by_idempotency_key(uploaded_by=owner, key=KEY) is None

    second = _create(repo, owner, KEY)

    assert second != first
    assert repo.find_by_idempotency_key(uploaded_by=owner, key=KEY) == second


def test_a_conflict_that_is_not_the_key_is_not_swallowed(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """A repeated paper id under a fresh key is a real conflict: nobody holds that key."""
    sm = pg_sessionmaker
    repo, owner = repo_for(sm), seed_user(sm, Role.teacher)
    pid = _create(repo, owner, KEY)

    with pytest.raises(IntegrityError):
        _create(repo, owner, "upload-0002-bbbb", paper_id=pid)


def test_only_a_pending_paper_no_run_ever_claimed_awaits_its_first_run(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    repo, owner = repo_for(sm), seed_user(sm, Role.teacher)
    fresh = _create(repo, owner, KEY)
    assert repo.awaiting_first_run(fresh) is True
    assert repo.awaiting_first_run(uuid.uuid4()) is False

    assert repo.claim_run(fresh) is True
    assert repo.awaiting_first_run(fresh) is False

    # A lost run ends ``failed`` with no token: that is a stopped paper, not an unstarted one.
    lost = _create(repo, owner, None)
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == lost)
            .values(status=UploadStatus.failed, run_started_at=None)
        )
    assert repo.awaiting_first_run(lost) is False

    gone = _create(repo, owner, None)
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == gone)
            .values(deleted_at=datetime.now(UTC))
        )
    assert repo.awaiting_first_run(gone) is False


def test_the_first_run_claim_wins_once_and_only_on_a_paper_no_run_ever_claimed(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """``claim_first_run`` is ``claim_run`` narrowed to a paper that has never had a run."""
    sm = pg_sessionmaker
    repo, owner = repo_for(sm), seed_user(sm, Role.teacher)

    fresh = _create(repo, owner, KEY)
    assert repo.claim_first_run(fresh) is True
    assert repo.claim_first_run(fresh) is False

    # A claimed paper whose run has since ended keeps its run time: no second first run.
    for ended in (UploadStatus.failed, UploadStatus.complete):
        done = _create(repo, owner, None)
        assert repo.claim_first_run(done) is True
        with sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper).where(TeacherPaper.id == done).values(status=ended)
            )
        assert repo.claim_first_run(done) is False
        # ``claim_run`` is the regrade's claim and still takes it.
        assert repo.claim_run(done) is True

    # A lost run (``failed``, no token) and a deleted or unknown paper are not unstarted ones.
    lost = _create(repo, owner, None)
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == lost)
            .values(status=UploadStatus.failed, run_started_at=None)
        )
    assert repo.claim_first_run(lost) is False
    gone = _create(repo, owner, None)
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == gone)
            .values(deleted_at=datetime.now(UTC))
        )
    assert repo.claim_first_run(gone) is False
    assert repo.claim_first_run(uuid.uuid4()) is False


def test_two_first_run_claims_racing_one_paper_have_one_winner(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    repo, owner = repo_for(sm), seed_user(sm, Role.teacher)
    pid = _create(repo, owner, KEY)
    go = threading.Barrier(4, timeout=20)
    results: list[bool] = []

    def claim() -> None:
        go.wait()
        results.append(repo.claim_first_run(pid))

    threads = [threading.Thread(target=claim) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)

    assert sorted(results) == [False, False, False, True]


# -- the route -------------------------------------------------------------------------------


@dataclass
class _Job:
    released: int = 0

    def release(self) -> None:
        self.released += 1


@dataclass
class _Meter:
    """Hands out one recording hold per ``reserve``."""

    jobs: list[_Job] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def authorize(self, request: object) -> object:
        return request

    def reserve(self, usage: object) -> _Job:
        job = _Job()
        with self.lock:
            self.jobs.append(job)
        return job


#: The real run start, read before any fixture replaces it.
_REAL_START_RUN = teacher_router._start_run_if_claimed


class _RecordingPool:
    """Stands in for the grading pool: records the paper a submitted run is for."""

    def __init__(self, started: list[uuid.UUID]) -> None:
        self._started = started

    def submit(self, _fn: object, paper_id: uuid.UUID, *_rest: object, **_kw: object) -> None:
        self._started.append(paper_id)


@pytest.fixture(autouse=True)
def _a_started_run_claims_the_row(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run the route tests through the real start, with only the grading pool recorded.

    ``bulk``'s stand-in only records the paper id, which leaves every paper ``pending`` for ever
    and would hide a retry that starts a run a second time. Here the real claim, hold release and
    run token run, so a paper's state is the one a real start leaves.
    """
    if "bulk" not in request.fixturenames:
        return
    state: Bulk = request.getfixturevalue("bulk")
    monkeypatch.setattr(teacher_router, "_grading_pool", _RecordingPool(state.started))
    monkeypatch.setattr(teacher_router, "_start_run_if_claimed", _REAL_START_RUN)


def _client(state: Bulk, owner: uuid.UUID, meter: _Meter, repo: Any = None) -> TestClient:
    api = state.client(owner)
    app: Any = api.app
    app.dependency_overrides[get_usage_meter] = lambda: meter
    if repo is not None:
        app.dependency_overrides[get_teacher_paper_repo] = lambda: repo
    return api


def _post(api: TestClient, key: str | None, *, name: str = "scan.pdf") -> Any:
    headers = {} if key is None else {"Idempotency-Key": key}
    return api.post(
        "/api/papers/upload",
        files={"scan": (name, PDF, "application/pdf")},
        headers=headers,
    )


def _scans(state: Bulk) -> list[str]:
    return sorted(path for _bucket, path in state.storage._objects if path.endswith("/scan.pdf"))


def test_a_retried_upload_returns_the_first_paper_and_does_nothing_else(
    bulk: Bulk,  # noqa: F811
) -> None:
    meter = _Meter()
    api = _client(bulk, bulk.w.t1, meter)

    first = _post(api, KEY)
    retry = _post(api, KEY)

    assert (first.status_code, retry.status_code) == (200, 200)
    assert retry.json() == first.json()
    assert len(_rows(bulk.sm, bulk.w.t1)) == 1
    assert len(_scans(bulk)) == 1
    assert bulk.started == [uuid.UUID(first.json()["paperId"])]
    # The retry reached no hold at all: it was answered before anything was reserved.
    assert len(meter.jobs) == 1


def test_uploads_with_different_keys_or_none_are_separate_papers(
    bulk: Bulk,  # noqa: F811
) -> None:
    api = _client(bulk, bulk.w.t1, _Meter())

    ids = {
        _post(api, KEY).json()["paperId"],
        _post(api, "upload-0002-bbbb").json()["paperId"],
        _post(api, None).json()["paperId"],
        _post(api, None).json()["paperId"],
    }

    assert len(ids) == 4
    assert len(bulk.started) == 4


@pytest.mark.parametrize("key", ["short", "has space in it", "x" * 129, "slash/in/the-key-123"])
def test_a_malformed_key_is_refused_before_anything_is_stored(
    bulk: Bulk,  # noqa: F811
    key: str,
) -> None:
    meter = _Meter()
    api = _client(bulk, bulk.w.t1, meter)

    resp = _post(api, key)

    assert resp.status_code == 422
    assert (_rows(bulk.sm, bulk.w.t1), _scans(bulk), meter.jobs) == ([], [], [])


def test_two_requests_with_one_key_make_one_paper_and_keep_its_scan(
    bulk: Bulk,  # noqa: F811
) -> None:
    """Both miss the lookup and both store a scan; only one insert wins, and nothing is lost.

    The loser's answer is the winner's paper, the loser's own scan is removed, and the winner's
    scan (a different object: every request names its own) is still there for the run to read.
    """
    meter = _Meter()
    both_missed = threading.Barrier(2, timeout=20)
    looked = threading.local()

    class _SlowLookup(TeacherPaperRepository):
        """Holds each request at its first lookup (the route's) until both have missed it."""

        def find_by_idempotency_key(self, *, uploaded_by: uuid.UUID, key: str) -> uuid.UUID | None:
            found = super().find_by_idempotency_key(uploaded_by=uploaded_by, key=key)
            if not getattr(looked, "done", False):
                looked.done = True
                both_missed.wait()
            return found

    repo = _SlowLookup(bulk.sm, stale_after=timedelta(minutes=15))
    answers: list[Any] = []

    def request() -> None:
        answers.append(_post(_client(bulk, bulk.w.t1, meter, repo), KEY))

    threads = [threading.Thread(target=request) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)

    assert [a.status_code for a in answers] == [200, 200]
    (paper,) = _rows(bulk.sm, bulk.w.t1)
    assert {a.json()["paperId"] for a in answers} == {str(paper.id)}
    # The winner's scan is stored and is the row's; the loser's was removed.
    assert _scans(bulk) == [paper.storage_path]
    assert bulk.storage.download(bulk.settings.storage.bucket, paper.storage_path) == PDF
    # One run, for the winner. The loser's hold was given back, the winner's kept for its run.
    assert bulk.started == [paper.id]
    assert sorted(j.released for j in meter.jobs) == [0, 1]


def _fail_the_first_start(monkeypatch: pytest.MonkeyPatch) -> Callable[[], int]:
    """Make the first run start raise (as a failed claim or a refused pool submit does).

    Returns a reader of how many starts were attempted.
    """
    real = teacher_router._start_run_if_claimed
    attempts = 0

    def flaky(*args: Any, **kwargs: Any) -> bool:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("the run could not be started")
        return real(*args, **kwargs)  # type: ignore[no-any-return]

    monkeypatch.setattr(teacher_router, "_start_run_if_claimed", flaky)
    return lambda: attempts


def test_a_retry_of_an_upload_whose_run_never_started_starts_it(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The row was committed and the run start failed: the retry is the only chance to mark it."""
    meter = _Meter()
    api = _client(bulk, bulk.w.t1, meter)
    attempts = _fail_the_first_start(monkeypatch)

    with pytest.raises(RuntimeError):
        _post(api, KEY)
    (paper,) = _rows(bulk.sm, bulk.w.t1)
    assert paper.status is UploadStatus.pending
    assert paper.run_started_at is None
    assert bulk.started == []
    assert [j.released for j in meter.jobs] == [1]

    retry = _post(api, KEY)

    assert retry.status_code == 200
    assert retry.json()["paperId"] == str(paper.id)
    assert len(_rows(bulk.sm, bulk.w.t1)) == 1
    assert len(_scans(bulk)) == 1
    assert attempts() == 2
    assert bulk.started == [paper.id]
    assert bulk.row(paper.id).status is UploadStatus.processing
    # The retry held the estimate afresh, and its run keeps that hold.
    assert [j.released for j in meter.jobs] == [1, 0]


def test_a_second_retry_after_the_run_started_starts_nothing(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only one run, however many times the client retries: the claim is the single gate."""
    meter = _Meter()
    api = _client(bulk, bulk.w.t1, meter)
    _fail_the_first_start(monkeypatch)
    with pytest.raises(RuntimeError):
        _post(api, KEY)

    first_retry = _post(api, KEY)
    second_retry = _post(api, KEY)

    assert (first_retry.status_code, second_retry.status_code) == (200, 200)
    assert second_retry.json() == first_retry.json()
    assert bulk.started == [uuid.UUID(first_retry.json()["paperId"])]
    # Two holds in all (the failed first request's, given back, and the first retry's); the
    # second retry reserved nothing.
    assert [j.released for j in meter.jobs] == [1, 0]


def test_a_retry_that_loses_the_claim_gives_its_hold_back(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first request's run claimed the row between the retry's look and its claim."""
    meter = _Meter()
    api = _client(bulk, bulk.w.t1, meter)
    _fail_the_first_start(monkeypatch)
    with pytest.raises(RuntimeError):
        _post(api, KEY)
    (paper,) = _rows(bulk.sm, bulk.w.t1)
    # Someone else claimed the run after the retry's lookup said "unstarted".
    claim_after_the_look = threading.Event()

    class _Looked(TeacherPaperRepository):
        def awaiting_first_run(self, paper_id: uuid.UUID) -> bool:
            unstarted = super().awaiting_first_run(paper_id)
            assert unstarted is True
            assert self.claim_run(paper_id) is True
            claim_after_the_look.set()
            return unstarted

    repo = _Looked(bulk.sm, stale_after=timedelta(minutes=15))
    retry = _post(_client(bulk, bulk.w.t1, meter, repo), KEY)

    assert retry.status_code == 200
    assert claim_after_the_look.is_set()
    assert bulk.started == []
    assert [j.released for j in meter.jobs] == [1, 1]
    assert bulk.row(paper.id).status is UploadStatus.processing


@pytest.mark.parametrize("ended_as", [UploadStatus.failed, UploadStatus.complete])
def test_a_retry_whose_first_run_started_and_ended_meanwhile_starts_nothing(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    ended_as: UploadStatus,
) -> None:
    """The first request claimed the run and it ended, between the retry's look and its claim.

    A ``failed`` or ``complete`` row is claimable by ``claim_run`` (that is a regrade), so only a
    claim narrowed to a paper no run ever claimed keeps a retry from a second run and a second
    ``mark_paper`` charge.
    """
    meter = _Meter()
    api = _client(bulk, bulk.w.t1, meter)
    _fail_the_first_start(monkeypatch)
    with pytest.raises(RuntimeError):
        _post(api, KEY)
    (paper,) = _rows(bulk.sm, bulk.w.t1)

    class _Finished(TeacherPaperRepository):
        def awaiting_first_run(self, paper_id: uuid.UUID) -> bool:
            unstarted = super().awaiting_first_run(paper_id)
            assert unstarted is True
            # The first request's run claims the row and ends before the retry reaches its claim.
            assert self.claim_run(paper_id) is True
            with bulk.sm.begin() as session:
                session.execute(
                    sa.update(TeacherPaper)
                    .where(TeacherPaper.id == paper_id)
                    .values(status=ended_as)
                )
            return unstarted

    repo = _Finished(bulk.sm, stale_after=timedelta(minutes=15))
    retry = _post(_client(bulk, bulk.w.t1, meter, repo), KEY)

    assert retry.status_code == 200
    assert retry.json()["paperId"] == str(paper.id)
    # No second run, no second charge: the retry's hold is given back, and the paper is left as
    # the first run left it.
    assert bulk.started == []
    assert [j.released for j in meter.jobs] == [1, 1]
    assert bulk.row(paper.id).status is ended_as
