from __future__ import annotations

import base64
import json
import threading
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING

import google.auth
import httpx
import pytest
from google.auth import exceptions as google_exceptions
from pydantic import SecretStr

from lemely.runtime.config import TasksSettings
from lemely.web import tasks
from lemely.web.tasks import CloudTasksEnqueuer, InlineEnqueuer, TaskEnqueueError, TaskSpec

if TYPE_CHECKING:
    from collections.abc import Iterator


def _settings() -> TasksSettings:
    return TasksSettings(
        backend="cloud",
        secret=SecretStr("s3cret"),
        project="proj",
        location="us-central1",
        queue="lemely-staging-worker",
        worker_url="https://lemely-worker-staging-abc.a.run.app",
        invoker_service_account="lemely-backend-staging@proj.iam.gserviceaccount.com",
    )


def test_cloud_enqueue_posts_a_named_oidc_task() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"name": "x"})

    enq = CloudTasksEnqueuer(
        _settings(), token=lambda: "tok", transport=httpx.MockTransport(handler)
    )
    created = enq.enqueue(
        TaskSpec(
            name="quiz-mark-abc",
            path="/api/internal/tasks/quiz-marking",
            payload={"submissionId": "abc"},
        )
    )

    assert created is True
    req = seen[0]
    assert str(req.url) == (
        "https://cloudtasks.googleapis.com/v2/projects/proj/locations/us-central1/queues/lemely-staging-worker/tasks"
    )
    assert req.headers["Authorization"] == "Bearer tok"
    task = json.loads(req.content)["task"]
    assert task["name"].endswith("/queues/lemely-staging-worker/tasks/quiz-mark-abc")
    assert task["dispatchDeadline"] == "1800s"
    http = task["httpRequest"]
    assert (
        http["url"] == "https://lemely-worker-staging-abc.a.run.app/api/internal/tasks/quiz-marking"
    )
    assert http["httpMethod"] == "POST"
    assert json.loads(base64.b64decode(http["body"])) == {"submissionId": "abc"}
    assert http["headers"]["X-Cron-Secret"] == "s3cret"
    assert http["headers"]["Content-Type"] == "application/json"
    assert http["oidcToken"] == {
        "serviceAccountEmail": "lemely-backend-staging@proj.iam.gserviceaccount.com",
        "audience": "https://lemely-worker-staging-abc.a.run.app",
    }


def test_existing_name_is_not_an_error() -> None:
    transport = httpx.MockTransport(
        lambda r: httpx.Response(409, json={"error": {"status": "ALREADY_EXISTS"}})
    )
    enq = CloudTasksEnqueuer(_settings(), token=lambda: "tok", transport=transport)
    assert enq.enqueue(TaskSpec(name="n", path="/p", payload={})) is False


def test_other_failures_raise_without_echoing_the_secret() -> None:
    transport = httpx.MockTransport(lambda r: httpx.Response(403, text="denied"))
    enq = CloudTasksEnqueuer(_settings(), token=lambda: "tok", transport=transport)
    with pytest.raises(TaskEnqueueError) as exc:
        enq.enqueue(TaskSpec(name="n", path="/p", payload={}))
    assert "s3cret" not in str(exc.value)


def test_bad_task_name_is_refused() -> None:
    with pytest.raises(ValueError):
        TaskSpec(name="has space", path="/p", payload={})


def test_cloud_enqueuer_refuses_incomplete_settings() -> None:
    with pytest.raises(ValueError):
        CloudTasksEnqueuer(TasksSettings(backend="cloud"), token=lambda: "tok")


def test_inline_runs_the_registered_handler_once_per_name() -> None:
    done = threading.Event()
    calls: list[dict[str, object]] = []

    def handler(payload: dict[str, object]) -> None:
        calls.append(dict(payload))
        done.set()

    tasks.register_inline_handler("/api/internal/tasks/test-only", handler)
    enq = InlineEnqueuer()
    spec = TaskSpec(name="t-1", path="/api/internal/tasks/test-only", payload={"a": 1})
    assert enq.enqueue(spec) is True
    assert enq.enqueue(spec) is False
    assert done.wait(5)
    assert calls == [{"a": 1}]


@pytest.fixture(autouse=True)
def _restore_inline_handlers() -> Iterator[None]:
    saved = dict(tasks._inline_handlers)
    yield
    tasks._inline_handlers.clear()
    tasks._inline_handlers.update(saved)


def test_network_error_becomes_enqueue_error_with_cause() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    enq = CloudTasksEnqueuer(_settings(), token=lambda: "tok", transport=httpx.MockTransport(boom))
    with pytest.raises(TaskEnqueueError) as exc:
        enq.enqueue(TaskSpec(name="n", path="/p", payload={}))
    assert isinstance(exc.value.__cause__, httpx.ConnectError)
    assert "s3cret" not in str(exc.value)
    assert "tok" not in str(exc.value)


def test_token_failure_becomes_enqueue_error_with_cause() -> None:
    def bad_token() -> str:
        raise google_exceptions.DefaultCredentialsError("no creds")

    transport = httpx.MockTransport(lambda r: httpx.Response(200, json={}))
    enq = CloudTasksEnqueuer(_settings(), token=bad_token, transport=transport)
    with pytest.raises(TaskEnqueueError) as exc:
        enq.enqueue(TaskSpec(name="n", path="/p", payload={}))
    assert isinstance(exc.value.__cause__, google_exceptions.DefaultCredentialsError)


def test_only_already_exists_409_is_a_duplicate() -> None:
    transport = httpx.MockTransport(
        lambda r: httpx.Response(409, json={"error": {"status": "ABORTED"}})
    )
    enq = CloudTasksEnqueuer(_settings(), token=lambda: "tok", transport=transport)
    with pytest.raises(TaskEnqueueError):
        enq.enqueue(TaskSpec(name="n", path="/p", payload={}))


def test_409_with_unparseable_body_is_an_error() -> None:
    transport = httpx.MockTransport(lambda r: httpx.Response(409, text="<html>"))
    enq = CloudTasksEnqueuer(_settings(), token=lambda: "tok", transport=transport)
    with pytest.raises(TaskEnqueueError):
        enq.enqueue(TaskSpec(name="n", path="/p", payload={}))


def test_inline_thread_start_failure_does_not_burn_the_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No thread, no handler run: the caller sees an enqueue error and a retry can still run."""
    done = threading.Event()
    spec = TaskSpec(name="no-thread", path="/api/internal/tasks/no-thread", payload={})
    tasks.register_inline_handler(spec.path, lambda payload: done.set())
    enq = InlineEnqueuer()
    real_start = threading.Thread.start

    def refuse(self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", refuse)
    with pytest.raises(TaskEnqueueError) as raised:
        enq.enqueue(spec)
    assert isinstance(raised.value.__cause__, RuntimeError)
    assert not done.is_set()
    monkeypatch.setattr(threading.Thread, "start", real_start)
    assert enq.enqueue(spec) is True
    assert done.wait(5)
    assert enq.enqueue(spec) is False  # started now, so the name stays reserved


def test_inline_missing_handler_does_not_burn_the_name() -> None:
    enq = InlineEnqueuer()
    spec = TaskSpec(name="late", path="/api/internal/tasks/late-only", payload={})
    with pytest.raises(TaskEnqueueError):
        enq.enqueue(spec)
    done = threading.Event()
    tasks.register_inline_handler(spec.path, lambda payload: done.set())
    assert enq.enqueue(spec) is True
    assert done.wait(5)


def test_default_token_reuses_credentials_and_refreshes_only_when_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Creds:
        valid = False
        token = "t1"
        refreshes = 0

        def refresh(self, request: object) -> None:
            self.refreshes += 1
            self.valid = True

    creds = Creds()
    loads: list[int] = []

    def fake_default(scopes: list[str]) -> tuple[Creds, str]:
        loads.append(1)
        return creds, "proj"

    monkeypatch.setattr(google.auth, "default", fake_default)
    provider = tasks._CredentialToken()
    assert provider() == "t1"
    assert provider() == "t1"
    assert len(loads) == 1
    assert creds.refreshes == 1
    creds.valid = False
    provider()
    assert creds.refreshes == 2


def _post(spec: TaskSpec, settings: TasksSettings) -> tuple[httpx.Request, dict[str, object]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"name": "x"})

    enq = CloudTasksEnqueuer(settings, token=lambda: "tok", transport=httpx.MockTransport(handler))
    assert enq.enqueue(spec) is True
    return seen[0], json.loads(seen[0].content)["task"]


def test_a_backend_task_goes_to_the_flashcards_queue_and_the_backend_url() -> None:
    settings = _settings().model_copy(
        update={
            "flashcards_queue": "lemely-staging-flashcards",
            "backend_url": "https://lemely-backend-staging-123.us-central1.run.app/",
        }
    )
    req, task = _post(
        TaskSpec(name="n", path="/api/internal/tasks/x", payload={}, target="backend"), settings
    )
    assert str(req.url).endswith("/queues/lemely-staging-flashcards/tasks")
    assert str(task["name"]).endswith("/queues/lemely-staging-flashcards/tasks/n")
    http = task["httpRequest"]
    assert isinstance(http, dict)
    assert (
        http["url"] == "https://lemely-backend-staging-123.us-central1.run.app/api/internal/tasks/x"
    )
    assert http["oidcToken"]["audience"] == "https://lemely-backend-staging-123.us-central1.run.app"
    assert http["headers"]["X-Cron-Secret"] == "s3cret"


def test_a_default_task_still_goes_to_the_worker_queue_and_url() -> None:
    settings = _settings().model_copy(
        update={
            "flashcards_queue": "lemely-staging-flashcards",
            "backend_url": "https://backend.example",
        }
    )
    req, task = _post(TaskSpec(name="n", path="/p", payload={}), settings)
    assert "/queues/lemely-staging-worker/tasks" in str(req.url)
    assert task["httpRequest"]["url"] == "https://lemely-worker-staging-abc.a.run.app/p"  # type: ignore[index]


def test_a_backend_task_without_a_backend_url_is_refused_before_any_call() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={})

    enq = CloudTasksEnqueuer(
        _settings(), token=lambda: "tok", transport=httpx.MockTransport(handler)
    )
    with pytest.raises(TaskEnqueueError, match="backend_url"):
        enq.enqueue(TaskSpec(name="n", path="/p", payload={}, target="backend"))
    assert calls == []


def test_schedule_time_is_sent_as_rfc3339_utc_and_omitted_when_unset() -> None:
    at = datetime(2026, 11, 30, 12, 15, tzinfo=timezone(timedelta(hours=2)))
    _, task = _post(TaskSpec(name="n", path="/p", payload={}, schedule_time=at), _settings())
    assert task["scheduleTime"] == "2026-11-30T10:15:00Z"
    utc = datetime(2026, 11, 30, 10, 15, tzinfo=UTC)
    _, same = _post(TaskSpec(name="n", path="/p", payload={}, schedule_time=utc), _settings())
    assert same["scheduleTime"] == "2026-11-30T10:15:00Z"
    _, plain = _post(TaskSpec(name="n", path="/p", payload={}), _settings())
    assert "scheduleTime" not in plain


def test_a_serving_backend_needs_its_own_url() -> None:
    """The backend books flashcard and sweep tasks to itself; a missing URL must fail at boot."""
    s = _settings()
    assert "backend_url" not in tasks.missing_cloud_settings(s)
    serving = s.model_copy(update={"serve_task_routes": True})
    assert tasks.missing_cloud_settings(serving) == ["backend_url"]
    done = serving.model_copy(update={"backend_url": "https://b.example"})
    assert tasks.missing_cloud_settings(done) == []


def test_the_inline_name_memory_is_bounded() -> None:
    tasks.register_inline_handler("/api/internal/tasks/test-only", lambda _p: None)
    enq = InlineEnqueuer(max_names=3)
    for n in range(10):
        assert enq.enqueue(
            TaskSpec(name=f"n-{n}", path="/api/internal/tasks/test-only", payload={})
        )
    assert len(enq._seen) == 3
    assert (
        enq.enqueue(TaskSpec(name="n-9", path="/api/internal/tasks/test-only", payload={})) is False
    )


def test_the_cloud_tasks_call_has_a_short_timeout() -> None:
    """Enqueue runs inside the submit request, so a slow API must not hold the student for 10 s."""
    enq = CloudTasksEnqueuer(_settings(), token=lambda: "t")
    assert enq._client.timeout.read <= 3.0
