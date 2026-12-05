"""The automations tick endpoint (phase 4 plan, Task 3).

Cloud Scheduler calls ``POST /api/internal/automations/tick`` every minute in staging. The route
checks the cron secret (unset 404; missing, empty or wrong 403), then the staging gate (409
``edit_in_staging``), both before any database read, then runs one tick. A failing job still
answers 200 (the failure is on the run); only an unreachable database is a 503.
"""

from __future__ import annotations

import threading
import time
from functools import partial
from typing import TYPE_CHECKING, cast

import pytest
import sqlalchemy as sa
import sqlalchemy.exc
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from lemely.reference_admin.automations import runner
from lemely.reference_admin.automations.types import JobContext, StepResult
from lemely.runtime.config import Settings
from lemely.web.deps import get_settings
from lemely.web.routers import internal_automations
from lemely.web.routers.internal_automations import get_automation_tick

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from pydantic import JsonValue
    from sqlalchemy.orm import Session

    from lemely.io.safe_fetch import SafeFetch
    from lemely.io.storage import CorpusStore
    from lemely.reference_admin.automations.types import Job, JobId

PATH = "/api/internal/automations/tick"
SECRET = "tick-secret-value"
STAGING_SERVICE = "lemely-backend-staging"
FETCH = cast("SafeFetch", object())
STORE = cast("CorpusStore", object())


def _settings(environment: str, secret: str | None = SECRET) -> Settings:
    return Settings.model_validate(
        {
            "environment": environment,
            "supabase": {"jwt_secret": "a" * 48},
            "automation": {"secret": secret},
        }
    )


class Recorder:
    """A tick that records its calls instead of touching a database."""

    def __init__(self, result: runner.TickResult | Exception | None = None) -> None:
        self.calls = 0
        self.result = result or runner.TickResult(ran=None, steps=0)

    def __call__(self) -> runner.TickResult:
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _client(settings: Settings, tick: Callable[[], runner.TickResult]) -> TestClient:
    app = FastAPI()
    app.include_router(internal_automations.router)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_automation_tick] = lambda: tick
    return TestClient(app)


@pytest.fixture
def staging(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("K_SERVICE", STAGING_SERVICE)


# -- guards, in order, before any read ------------------------------------------


def test_order_secret_then_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Production with the right secret: 409, and the tick (every database call) never runs."""
    monkeypatch.setenv("K_SERVICE", "lemely-backend-production")
    factory_calls: list[int] = []

    def never_built() -> Callable[[], runner.TickResult]:
        factory_calls.append(1)
        raise AssertionError("the tick was built before the gate")

    app = FastAPI()
    app.include_router(internal_automations.router)
    app.dependency_overrides[get_settings] = lambda: _settings("production")
    app.dependency_overrides[get_automation_tick] = never_built
    client = TestClient(app)

    right = client.post(PATH, headers={"X-Cron-Secret": SECRET})
    assert right.status_code == 409
    assert right.json() == {"detail": {"code": "edit_in_staging"}}
    # The secret comes first: a wrong one is 403 even where the gate would refuse.
    assert client.post(PATH, headers={"X-Cron-Secret": "wrong"}).status_code == 403
    assert factory_calls == []


@pytest.mark.parametrize(
    ("environment", "k_service"),
    [
        ("production", None),
        ("staging", "lemely-backend-production"),
        ("development", None),
    ],
)
def test_the_gate_refuses_everywhere_but_staging(
    monkeypatch: pytest.MonkeyPatch, environment: str, k_service: str | None
) -> None:
    if k_service is None:
        monkeypatch.delenv("K_SERVICE", raising=False)
    else:
        monkeypatch.setenv("K_SERVICE", k_service)
    tick = Recorder()
    response = _client(_settings(environment), tick).post(PATH, headers={"X-Cron-Secret": SECRET})
    assert response.status_code == 409
    assert tick.calls == 0


@pytest.mark.usefixtures("staging")
@pytest.mark.parametrize("unset", [None, "", "   "])
def test_unset_secret_hides_the_route(unset: str | None) -> None:
    tick = Recorder()
    client = _client(_settings("staging", secret=unset), tick)
    assert client.post(PATH, headers={"X-Cron-Secret": SECRET}).status_code == 404
    assert client.post(PATH, headers={"X-Cron-Secret": ""}).status_code == 404
    assert tick.calls == 0


@pytest.mark.usefixtures("staging")
@pytest.mark.parametrize("headers", [{}, {"X-Cron-Secret": ""}, {"X-Cron-Secret": "wrong"}])
def test_missing_empty_or_wrong_secret_is_403(headers: dict[str, str]) -> None:
    tick = Recorder()
    assert _client(_settings("staging"), tick).post(PATH, headers=headers).status_code == 403
    assert tick.calls == 0


def test_production_deploy_value_hides_the_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """deploy.yml renders a blank secret for production; blank is unset, so 404."""
    monkeypatch.setenv("LEMELY_AUTOMATION__SECRET", "")
    monkeypatch.setenv("LEMELY_SUPABASE__JWT_SECRET", "a" * 48)
    assert Settings().automation.secret is None


# -- work ----------------------------------------------------------------------


@pytest.mark.usefixtures("staging")
def test_a_tick_answers_what_it_ran() -> None:
    tick = Recorder(runner.TickResult(ran="thresholds", steps=2))
    response = _client(_settings("staging"), tick).post(PATH, headers={"X-Cron-Secret": SECRET})
    assert response.status_code == 200
    assert response.json() == {"ran": "thresholds", "steps": 2}
    assert tick.calls == 1


class Boom:
    id = "thresholds"

    def step(self, ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        raise RuntimeError("secret-looking text https://example.invalid/token=abc")


@pytest.mark.usefixtures("staging")
def test_failed_job_still_answers_200(migrated_sessionmaker: sessionmaker[Session]) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        s.execute(
            sa.text(
                "UPDATE automation_jobs SET enabled = true, next_due_at = now() - interval "
                "'1 minute' WHERE id = 'thresholds'"
            )
        )
    jobs = cast("Mapping[JobId, Job]", {"thresholds": Boom()})
    tick = partial(runner.tick, sm, jobs, fetch=FETCH, store=STORE)
    response = _client(_settings("staging"), tick).post(PATH, headers={"X-Cron-Secret": SECRET})
    assert response.status_code == 200
    assert response.json() == {"ran": "thresholds", "steps": 1}
    with sm() as s:
        status = s.execute(sa.text("SELECT status, lease_token FROM automation_runs")).one()
    assert tuple(status) == ("running", None)  # released for the next tick's retry


@pytest.mark.usefixtures("staging")
def test_database_down_is_503() -> None:
    engine = sa.create_engine(
        "postgresql+psycopg://nobody@127.0.0.1:1/nothing", connect_args={"connect_timeout": 2}
    )
    dead = sessionmaker(engine)
    tick = partial(runner.tick, dead, {}, fetch=FETCH, store=STORE)
    response = _client(_settings("staging"), tick).post(PATH, headers={"X-Cron-Secret": SECRET})
    assert response.status_code == 503
    assert "127.0.0.1" not in response.text and "nobody" not in response.text
    engine.dispose()


@pytest.mark.usefixtures("staging")
@pytest.mark.parametrize(
    "result",
    [
        runner.TickResult(ran="timetable", steps=1),
        sqlalchemy.exc.OperationalError("SELECT 1", {}, Exception("password=hunter2 host=db")),
    ],
)
def test_response_has_no_detail(result: runner.TickResult | Exception) -> None:
    response = _client(_settings("staging"), Recorder(result)).post(
        PATH, headers={"X-Cron-Secret": SECRET}
    )
    body = response.json()
    if response.status_code == 200:
        assert set(body) == {"ran", "steps"}
    else:
        assert response.status_code == 503
        assert body == {"detail": "Service unavailable"}
        assert "hunter2" not in response.text


# -- the real wiring ------------------------------------------------------------


@pytest.fixture
def wired(
    migrated_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> Iterator[sessionmaker[Session]]:
    monkeypatch.setattr(
        internal_automations, "get_sessionmaker", lambda _settings: migrated_sessionmaker
    )
    monkeypatch.setattr(internal_automations, "get_corpus_store", lambda: STORE)
    yield migrated_sessionmaker


@pytest.mark.usefixtures("staging")
def test_the_default_wiring_runs_a_tick_on_a_fresh_install(wired: sessionmaker[Session]) -> None:
    """Every job starts disabled, so a fresh install's tick runs nothing and writes nothing."""
    app = FastAPI()
    app.include_router(internal_automations.router)
    app.dependency_overrides[get_settings] = lambda: _settings("staging")
    response = TestClient(app).post(PATH, headers={"X-Cron-Secret": SECRET})
    assert response.status_code == 200
    assert response.json() == {"ran": None, "steps": 0}
    with wired() as s:
        assert s.execute(sa.text("SELECT count(*) FROM automation_runs")).scalar_one() == 0


@pytest.mark.usefixtures("staging")
def test_the_default_wiring_mails_due_alerts_with_no_due_job(
    wired: sessionmaker[Session],
) -> None:
    """The tick hands the process email provider to ``send_due``, also when nothing ran."""
    from lemely.reference_admin.alerts import raise_alert
    from lemely.web.deps import get_email_provider
    from tests.auth_fakes import FakeEmailProvider

    with wired.begin() as s:
        raise_alert(s, dedupe_key="k", kind="k", severity="high", title="T", body="B", link=None)
    provider = FakeEmailProvider(delivers_out_of_band=True)
    app = FastAPI()
    app.include_router(internal_automations.router)
    app.dependency_overrides[get_settings] = lambda: _settings("staging")
    app.dependency_overrides[get_email_provider] = lambda: provider
    response = TestClient(app).post(PATH, headers={"X-Cron-Secret": SECRET})
    assert response.json() == {"ran": None, "steps": 0}
    assert len(provider.sent_admin_alerts) == 1


@pytest.mark.usefixtures("staging")
def test_a_failing_sender_still_answers_200(wired: sessionmaker[Session]) -> None:
    from lemely.reference_admin.alerts import raise_alert
    from lemely.web.deps import get_email_provider
    from tests.auth_fakes import FakeEmailProvider

    with wired.begin() as s:
        raise_alert(s, dedupe_key="k", kind="k", severity="high", title="T", body="B", link=None)
    app = FastAPI()
    app.include_router(internal_automations.router)
    app.dependency_overrides[get_settings] = lambda: _settings("staging")
    app.dependency_overrides[get_email_provider] = lambda: FakeEmailProvider(
        delivers_out_of_band=True, raise_on_send=True
    )
    response = TestClient(app).post(PATH, headers={"X-Cron-Secret": SECRET})
    assert (response.status_code, response.json()) == (200, {"ran": None, "steps": 0})


def test_the_tick_runs_every_job_that_exists_under_its_own_id() -> None:
    jobs = internal_automations.get_automation_jobs()
    assert set(jobs) == {
        "thresholds",
        "mark_schemes",
        "timetable",
        "anomaly_scan",
        "link_check",
        "corpus_gc",
    }
    assert all(job.id == job_id for job_id, job in jobs.items())


def test_the_route_is_mounted_and_out_of_the_schema() -> None:
    from lemely.web.app import create_app

    def paths(router: object) -> set[str]:
        # FastAPI keeps an included router as a wrapper holding ``original_router``.
        found: set[str] = set()
        for route in getattr(router, "routes", []):
            inner = getattr(route, "original_router", None)
            found |= paths(inner) if inner is not None else {getattr(route, "path", "")}
        return found

    app = create_app()
    assert PATH in paths(app)
    assert PATH not in app.openapi()["paths"]


def test_one_safe_fetch_per_process_even_when_ticks_race(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its per-host spacing only holds if every tick shares the one instance."""
    made: list[object] = []

    class SlowFetch:
        def __init__(self) -> None:
            time.sleep(0.05)  # widen the gap between the check and the assignment
            made.append(self)

    monkeypatch.setattr(internal_automations, "SafeFetch", SlowFetch)
    monkeypatch.setattr(internal_automations, "_fetch", None)
    barrier = threading.Barrier(8)
    got: list[object] = []

    def take() -> None:
        barrier.wait()
        got.append(internal_automations._safe_fetch())

    threads = [threading.Thread(target=take) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(made) == 1
    assert got == made * 8
