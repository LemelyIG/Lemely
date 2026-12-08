"""POST /api/internal/tasks/sweep: one pass, then the next quarter hour booked by name."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from google.oauth2 import id_token

from lemely.web.app import create_app
from lemely.web.deps import get_settings, get_task_enqueuer
from lemely.web.routers import internal_tasks
from lemely.web.routers.internal_tasks import next_quarter_hour
from lemely.web.scheduled_notifications import SweepPass
from lemely.web.tasks import TaskEnqueueError, TaskSpec

PATH = "/api/internal/tasks/sweep"
SECRET = {"X-Cron-Secret": "s", "Authorization": "Bearer task-token"}
_AUDIENCE = "https://backend.run.app"
_INVOKER = "runtime@project.iam.gserviceaccount.com"
NOW = datetime(2026, 11, 30, 10, 7, 30, tzinfo=UTC)


class _Sweeper:
    def __init__(self, error: Exception | None = None) -> None:
        self.passes = 0
        self.error = error

    def sweep_exclusive(self) -> SweepPass:
        self.passes += 1
        if self.error:
            raise self.error
        return SweepPass(results={}, skipped=[])


class _Enqueuer:
    """Records specs; like Cloud Tasks, refuses (returns False) a name it already holds."""

    def __init__(
        self,
        error: Exception | None = None,
        fail_first: int = 0,
        fail_names: set[str] | None = None,
    ) -> None:
        self.specs: list[TaskSpec] = []
        self.seen: set[str] = set()
        self.error = error
        self.fail_names = fail_names or set()

    def enqueue(self, spec: TaskSpec) -> bool:
        if self.error:
            raise self.error
        if spec.name in self.fail_names:
            raise TaskEnqueueError("transient")
        self.specs.append(spec)
        fresh = spec.name not in self.seen
        self.seen.add(spec.name)
        return fresh


def _verify_token(token: str, request: object, audience: str) -> dict[str, object]:
    """Stand in for Google's verification: accept only a token minted for this backend."""
    assert audience == _AUDIENCE
    return {"iss": "https://accounts.google.com", "email": _INVOKER, "email_verified": True}


class _Clock:
    @staticmethod
    def now(tz: object = None) -> datetime:
        return NOW


@pytest.fixture
def client_for(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Callable[[_Sweeper, _Enqueuer], TestClient]]:
    monkeypatch.setattr(internal_tasks, "datetime", _Clock)

    def build(sweeper: _Sweeper, enqueuer: _Enqueuer) -> TestClient:
        monkeypatch.setenv("LEMELY_TASKS__SERVE_TASK_ROUTES", "true")
        monkeypatch.setenv("LEMELY_TASKS__SECRET", "s")
        monkeypatch.setenv("LEMELY_TASKS__BACKEND_URL", _AUDIENCE)
        monkeypatch.setenv("LEMELY_TASKS__INVOKER_SERVICE_ACCOUNT", _INVOKER)
        monkeypatch.setattr(id_token, "verify_oauth2_token", _verify_token)
        get_settings.cache_clear()
        monkeypatch.setattr(internal_tasks, "get_sweeper", lambda: sweeper)
        app = create_app()
        app.dependency_overrides[get_task_enqueuer] = lambda: enqueuer
        client = TestClient(app)
        return client

    yield build
    get_settings.cache_clear()


def test_sweeps_once_and_books_the_next_quarter_hour(
    client_for: Callable[[_Sweeper, _Enqueuer], TestClient],
) -> None:
    sweeper, enqueuer = _Sweeper(), _Enqueuer()
    resp = client_for(sweeper, enqueuer).post(PATH, headers=SECRET)
    assert resp.status_code == 200
    assert resp.json() == {"outcome": "ran", "next": "sweep-20261130T1015", "booked": "created"}
    assert sweeper.passes == 1
    first, second = enqueuer.specs
    assert first.name == "sweep-20261130T1015"
    assert second.name == "sweep-20261130T1030"
    for spec in (first, second):
        assert spec.path == PATH
        assert spec.target == "backend"
    assert first.schedule_time == datetime(2026, 11, 30, 10, 15, tzinfo=UTC)
    assert second.schedule_time == datetime(2026, 11, 30, 10, 30, tzinfo=UTC)


def test_a_second_delivery_of_the_tick_books_the_same_name(
    client_for: Callable[[_Sweeper, _Enqueuer], TestClient],
) -> None:
    sweeper, enqueuer = _Sweeper(), _Enqueuer()
    client = client_for(sweeper, enqueuer)
    client.post(PATH, headers=SECRET)
    assert client.post(PATH, headers=SECRET).status_code == 200
    assert [s.name for s in enqueuer.specs] == ["sweep-20261130T1015", "sweep-20261130T1030"] * 2
    assert len(enqueuer.seen) == 2
    assert sweeper.passes == 2


def test_a_failed_pass_still_books_the_next_tick(
    client_for: Callable[[_Sweeper, _Enqueuer], TestClient],
) -> None:
    sweeper, enqueuer = _Sweeper(RuntimeError("bug")), _Enqueuer()
    resp = client_for(sweeper, enqueuer).post(PATH, headers=SECRET)
    assert resp.status_code == 200
    assert resp.json()["outcome"] == "failed"
    assert [s.name for s in enqueuer.specs] == ["sweep-20261130T1015", "sweep-20261130T1030"]


def test_a_booking_failure_still_sweeps_and_answers_200(
    client_for: Callable[[_Sweeper, _Enqueuer], TestClient],
) -> None:
    sweeper = _Sweeper()
    resp = client_for(sweeper, _Enqueuer(TaskEnqueueError("boom"))).post(PATH, headers=SECRET)
    assert resp.status_code == 200
    assert resp.json()["booked"] == "failed"
    assert sweeper.passes == 1


def test_the_chain_survives_a_failed_first_booking(
    client_for: Callable[[_Sweeper, _Enqueuer], TestClient],
) -> None:
    sweeper, enqueuer = _Sweeper(), _Enqueuer(fail_names={"sweep-20261130T1015"})
    resp = client_for(sweeper, enqueuer).post(PATH, headers=SECRET)
    assert resp.status_code == 200
    assert resp.json()["booked"] == "created"
    assert enqueuer.seen == {"sweep-20261130T1030"}
    assert sweeper.passes == 1


def test_booking_happens_even_when_the_sweeper_cannot_be_resolved(
    client_for: Callable[[_Sweeper, _Enqueuer], TestClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enqueuer = _Enqueuer()
    client = client_for(_Sweeper(), enqueuer)

    def broken() -> _Sweeper:
        raise RuntimeError("db down")

    monkeypatch.setattr(internal_tasks, "get_sweeper", broken)
    resp = client.post(PATH, headers=SECRET)
    assert resp.status_code == 200
    assert resp.json()["outcome"] == "failed"
    assert [s.name for s in enqueuer.specs] == ["sweep-20261130T1015", "sweep-20261130T1030"]


def test_the_chain_survives_a_clock_just_before_the_boundary(
    client_for: Callable[[_Sweeper, _Enqueuer], TestClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The tick's own name (1015) is refused as already existing; the second tick keeps it alive.
    enqueuer = _Enqueuer()
    enqueuer.seen.add("sweep-20261130T1015")
    client = client_for(_Sweeper(), enqueuer)

    class _Early(_Clock):
        @staticmethod
        def now(tz: object = None) -> datetime:
            return datetime(2026, 11, 30, 10, 14, 59, 999000, tzinfo=UTC)

    monkeypatch.setattr(internal_tasks, "datetime", _Early)
    resp = client.post(PATH, headers=SECRET)
    assert resp.json()["booked"] == "created"
    assert "sweep-20261130T1030" in enqueuer.seen


def test_a_bad_secret_is_refused_without_sweeping(
    client_for: Callable[[_Sweeper, _Enqueuer], TestClient],
) -> None:
    sweeper, enqueuer = _Sweeper(), _Enqueuer()
    resp = client_for(sweeper, enqueuer).post(PATH, headers={"X-Cron-Secret": "x"})
    assert resp.status_code == 403
    assert sweeper.passes == 0
    assert enqueuer.specs == []


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2026, 11, 30, 10, 0, 0, tzinfo=UTC), datetime(2026, 11, 30, 10, 15, tzinfo=UTC)),
        (
            datetime(2026, 11, 30, 10, 14, 59, tzinfo=UTC),
            datetime(2026, 11, 30, 10, 15, tzinfo=UTC),
        ),
        (datetime(2026, 11, 30, 10, 45, 1, tzinfo=UTC), datetime(2026, 11, 30, 11, 0, tzinfo=UTC)),
        (datetime(2026, 11, 30, 23, 50, tzinfo=UTC), datetime(2026, 12, 1, 0, 0, tzinfo=UTC)),
    ],
)
def test_next_quarter_hour(now: datetime, expected: datetime) -> None:
    assert next_quarter_hour(now) == expected


def test_next_quarter_hour_floors_in_utc_for_any_offset() -> None:
    now = datetime(2026, 11, 30, 10, 7, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert next_quarter_hour(now) == datetime(2026, 11, 30, 4, 45, tzinfo=UTC)


def test_next_quarter_hour_rejects_a_naive_datetime() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        next_quarter_hour(datetime(2026, 11, 30, 10, 7))


def test_a_second_delivery_reports_exists(
    client_for: Callable[[_Sweeper, _Enqueuer], TestClient],
) -> None:
    client = client_for(_Sweeper(), _Enqueuer())
    client.post(PATH, headers=SECRET)
    assert client.post(PATH, headers=SECRET).json()["booked"] == "exists"


def test_schedule_time_must_be_timezone_aware() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        TaskSpec(name="n", path="/p", payload={}, schedule_time=datetime(2026, 1, 1))


def _cloud_env(monkeypatch: pytest.MonkeyPatch, backend: str, routes: bool = True) -> None:
    monkeypatch.setenv("LEMELY_TASKS__SERVE_TASK_ROUTES", "true" if routes else "false")
    monkeypatch.setenv("LEMELY_NOTIFICATIONS__SWEEPER_ENABLED", "true")
    monkeypatch.setenv("LEMELY_TASKS__BACKEND", backend)
    monkeypatch.setenv("LEMELY_TASKS__PROJECT", "p")
    monkeypatch.setenv("LEMELY_TASKS__WORKER_URL", "https://w.example")
    monkeypatch.setenv("LEMELY_TASKS__BACKEND_URL", "https://b.example")
    monkeypatch.setenv("LEMELY_TASKS__INVOKER_SERVICE_ACCOUNT", "sa@p.iam.gserviceaccount.com")
    monkeypatch.setenv("LEMELY_TASKS__SECRET", "s")
    get_settings.cache_clear()


@pytest.mark.parametrize(
    ("backend", "routes", "starts"),
    [("cloud", True, False), ("cloud", False, True), ("inline", True, True)],
)
def test_lifespan_starts_the_loop_unless_the_sweep_task_route_serves_it(
    monkeypatch: pytest.MonkeyPatch, backend: str, routes: bool, starts: bool
) -> None:
    _cloud_env(monkeypatch, backend, routes)
    started: list[object] = []

    async def fake_loop(sweeper: object, *, poll_seconds: float, stop: object) -> None:
        started.append(sweeper)

    monkeypatch.setattr("lemely.web.app.run_sweeper", fake_loop)
    monkeypatch.setattr("lemely.web.app.get_sweeper", lambda: _Sweeper())
    try:
        with TestClient(create_app()):
            pass
    finally:
        get_settings.cache_clear()
    assert bool(started) is starts


class _StuckMarking:
    def __init__(self, ids: list[str], error: Exception | None = None) -> None:
        self.ids = ids
        self.error = error
        self.steps: list[str] = []

    def expire_abandoned(self) -> int:
        self.steps.append("expire")
        return 0

    def stuck_submission_ids(self) -> list[str]:
        self.steps.append("scan")
        if self.error:
            raise self.error
        return self.ids


def _requeue_client(
    monkeypatch: pytest.MonkeyPatch, marking: _StuckMarking, *, via_tasks: bool
) -> tuple[TestClient, _Enqueuer]:
    monkeypatch.setattr(internal_tasks, "datetime", _Clock)
    monkeypatch.setenv("LEMELY_TASKS__SERVE_TASK_ROUTES", "true")
    monkeypatch.setenv("LEMELY_TASKS__SECRET", "s")
    monkeypatch.setenv("LEMELY_TASKS__MARKING_VIA_TASKS", "true" if via_tasks else "false")
    monkeypatch.setenv("LEMELY_TASKS__BACKEND_URL", _AUDIENCE)
    monkeypatch.setenv("LEMELY_TASKS__INVOKER_SERVICE_ACCOUNT", _INVOKER)
    monkeypatch.setattr(id_token, "verify_oauth2_token", _verify_token)
    get_settings.cache_clear()
    monkeypatch.setattr(internal_tasks, "get_sweeper", lambda: _Sweeper())
    monkeypatch.setattr(internal_tasks, "get_quiz_marking_service", lambda: marking)
    enqueuer = _Enqueuer()
    app = create_app()
    app.dependency_overrides[get_task_enqueuer] = lambda: enqueuer
    return TestClient(app), enqueuer


SID = "11111111-2222-3333-4444-555555555555"


def test_the_sweep_requeues_stuck_marking_under_a_tick_suffixed_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lost job is re-enqueued; the claim makes a duplicate a no-op, the suffix frees the name."""
    client, enqueuer = _requeue_client(monkeypatch, _StuckMarking([SID]), via_tasks=True)
    try:
        resp = client.post(PATH, headers=SECRET)
    finally:
        get_settings.cache_clear()
    assert resp.status_code == 200
    marking = [s for s in enqueuer.specs if s.path == "/api/internal/tasks/quiz-marking"]
    assert [(s.name, s.target, dict(s.payload)) for s in marking] == [
        (f"quiz-mark-{SID}-r20261130T1015", "worker", {"submissionId": SID})
    ]


def test_the_sweep_leaves_marking_alone_unless_marking_runs_on_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, enqueuer = _requeue_client(monkeypatch, _StuckMarking([SID]), via_tasks=False)
    try:
        assert client.post(PATH, headers=SECRET).status_code == 200
    finally:
        get_settings.cache_clear()
    assert all(s.path == PATH for s in enqueuer.specs)


def test_a_failing_requeue_never_breaks_the_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = _requeue_client(
        monkeypatch, _StuckMarking([], error=RuntimeError("db down")), via_tasks=True
    )
    try:
        resp = client.post(PATH, headers=SECRET)
    finally:
        get_settings.cache_clear()
    assert resp.status_code == 200
    assert resp.json()["outcome"] == "ran"


def test_the_sweep_ends_abandoned_jobs_before_it_requeues(monkeypatch: pytest.MonkeyPatch) -> None:
    marking = _StuckMarking([SID])
    client, _ = _requeue_client(monkeypatch, marking, via_tasks=True)
    try:
        client.post(PATH, headers=SECRET)
    finally:
        get_settings.cache_clear()
    assert marking.steps == ["expire", "scan"]


def test_a_failing_expiry_never_breaks_the_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Broken(_StuckMarking):
        def expire_abandoned(self) -> int:
            raise RuntimeError("db down")

    client, _ = _requeue_client(monkeypatch, _Broken([SID]), via_tasks=True)
    try:
        assert client.post(PATH, headers=SECRET).json()["outcome"] == "ran"
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("pass_error", [None, RuntimeError("bug")])
def test_marking_is_requeued_after_the_notification_pass_even_a_failed_one(
    monkeypatch: pytest.MonkeyPatch, pass_error: Exception | None
) -> None:
    marking = _StuckMarking([SID])
    client, enqueuer = _requeue_client(monkeypatch, marking, via_tasks=True)

    class _Pass(_Sweeper):
        def sweep_exclusive(self) -> SweepPass:
            marking.steps.append("pass")
            return super().sweep_exclusive()

    monkeypatch.setattr(internal_tasks, "get_sweeper", lambda: _Pass(pass_error))
    try:
        assert client.post(PATH, headers=SECRET).status_code == 200
    finally:
        get_settings.cache_clear()
    assert marking.steps == ["pass", "expire", "scan"]
    assert any(s.path == "/api/internal/tasks/quiz-marking" for s in enqueuer.specs)


def test_the_requeue_gives_up_once_the_queue_api_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fifty slow failures in a row would outlast the caller's timeout; the next tick retries."""
    ids = [f"11111111-2222-3333-4444-{i:012d}" for i in range(50)]
    client, enqueuer = _requeue_client(monkeypatch, _StuckMarking(ids), via_tasks=True)
    tried: list[str] = []

    def down(spec: TaskSpec) -> bool:
        if spec.path != PATH:
            tried.append(spec.name)
        raise TaskEnqueueError("down")

    monkeypatch.setattr(enqueuer, "enqueue", down)
    try:
        assert client.post(PATH, headers=SECRET).status_code == 200
    finally:
        get_settings.cache_clear()
    assert len(tried) == 3
