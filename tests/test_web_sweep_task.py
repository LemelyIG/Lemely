"""POST /api/internal/tasks/sweep: one pass, then the next quarter hour booked by name."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from lemely.web.app import create_app
from lemely.web.deps import get_settings, get_sweeper, get_task_enqueuer
from lemely.web.routers import internal_tasks
from lemely.web.routers.internal_tasks import next_quarter_hour
from lemely.web.tasks import TaskEnqueueError, TaskSpec

PATH = "/api/internal/tasks/sweep"
SECRET = {"X-Cron-Secret": "s"}
NOW = datetime(2026, 11, 30, 10, 7, 30, tzinfo=UTC)


class _Sweeper:
    def __init__(self, error: Exception | None = None) -> None:
        self.passes = 0
        self.error = error

    def sweep_once(self) -> None:
        self.passes += 1
        if self.error:
            raise self.error


class _Enqueuer:
    """Records specs; like Cloud Tasks, refuses (returns False) a name it already holds."""

    def __init__(self, error: Exception | None = None) -> None:
        self.specs: list[TaskSpec] = []
        self.seen: set[str] = set()
        self.error = error

    def enqueue(self, spec: TaskSpec) -> bool:
        if self.error:
            raise self.error
        self.specs.append(spec)
        fresh = spec.name not in self.seen
        self.seen.add(spec.name)
        return fresh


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
        get_settings.cache_clear()
        app = create_app()
        app.dependency_overrides[get_sweeper] = lambda: sweeper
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
    assert resp.json() == {"outcome": "ran", "next": "sweep-20261130T1015"}
    assert sweeper.passes == 1
    [spec] = enqueuer.specs
    assert spec.name == "sweep-20261130T1015"
    assert spec.path == PATH
    assert spec.target == "backend"
    assert spec.schedule_time == datetime(2026, 11, 30, 10, 15, tzinfo=UTC)


def test_a_second_delivery_of_the_tick_books_the_same_name(
    client_for: Callable[[_Sweeper, _Enqueuer], TestClient],
) -> None:
    sweeper, enqueuer = _Sweeper(), _Enqueuer()
    client = client_for(sweeper, enqueuer)
    client.post(PATH, headers=SECRET)
    assert client.post(PATH, headers=SECRET).status_code == 200
    assert [s.name for s in enqueuer.specs] == ["sweep-20261130T1015"] * 2
    assert len(enqueuer.seen) == 1
    assert sweeper.passes == 2


def test_a_failed_pass_still_books_the_next_tick(
    client_for: Callable[[_Sweeper, _Enqueuer], TestClient],
) -> None:
    sweeper, enqueuer = _Sweeper(RuntimeError("bug")), _Enqueuer()
    resp = client_for(sweeper, enqueuer).post(PATH, headers=SECRET)
    assert resp.status_code == 200
    assert resp.json()["outcome"] == "failed"
    assert [s.name for s in enqueuer.specs] == ["sweep-20261130T1015"]


def test_a_booking_failure_still_sweeps_and_answers_200(
    client_for: Callable[[_Sweeper, _Enqueuer], TestClient],
) -> None:
    sweeper = _Sweeper()
    resp = client_for(sweeper, _Enqueuer(TaskEnqueueError("boom"))).post(PATH, headers=SECRET)
    assert resp.status_code == 200
    assert sweeper.passes == 1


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


def test_schedule_time_must_be_timezone_aware() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        TaskSpec(name="n", path="/p", payload={}, schedule_time=datetime(2026, 1, 1))


def _cloud_env(monkeypatch: pytest.MonkeyPatch, backend: str) -> None:
    monkeypatch.setenv("LEMELY_NOTIFICATIONS__SWEEPER_ENABLED", "true")
    monkeypatch.setenv("LEMELY_TASKS__BACKEND", backend)
    monkeypatch.setenv("LEMELY_TASKS__PROJECT", "p")
    monkeypatch.setenv("LEMELY_TASKS__WORKER_URL", "https://w.example")
    monkeypatch.setenv("LEMELY_TASKS__INVOKER_SERVICE_ACCOUNT", "sa@p.iam.gserviceaccount.com")
    monkeypatch.setenv("LEMELY_TASKS__SECRET", "s")
    get_settings.cache_clear()


@pytest.mark.parametrize(("backend", "starts"), [("cloud", False), ("inline", True)])
def test_lifespan_starts_the_loop_only_off_cloud(
    monkeypatch: pytest.MonkeyPatch, backend: str, starts: bool
) -> None:
    _cloud_env(monkeypatch, backend)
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
