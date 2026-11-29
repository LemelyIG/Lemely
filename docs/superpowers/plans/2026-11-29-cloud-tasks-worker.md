# Cloud Tasks Worker Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run AI marking (student, teacher, quiz) and flashcard generation as Cloud Tasks
requests on a second Cloud Run service, so the work keeps full CPU without
`--no-cpu-throttling`, never runs a paid model call twice, and no longer depends on the
browser or on Cloudflare's request limit.

**Architecture:** One shared enqueue helper (`lemely/web/tasks.py`) creates a named HTTP
task per job. Cloud Tasks calls `POST /api/internal/tasks/...` on the `lemely-worker-<env>`
service's `run.app` URL (same image, routes mounted only there), authenticated by Cloud Run
IAM (OIDC) plus the `X-Cron-Secret` header. Each handler claims its job with a database
fence first, then runs the existing job body, and always answers 2xx so Cloud Tasks only
retries when the handler never ran. Clients follow progress from the database
(`/marking/{id}/events`), not from the request that started the job.

**Tech Stack:** FastAPI, SQLAlchemy 2, Alembic, httpx, google-auth (already installed with
`google-cloud-storage`), Cloud Tasks REST v2, Cloud Run gen2, GitHub Actions, React/TS.

## Global Constraints

- No cost increase beyond what each section states. `--no-cpu-throttling` is rejected. Both
  services stay `--min-instances=0`.
- No paid model call runs twice for one job. Every handler claims before any paid call.
- PR 1 queues use `maxAttempts=1`. Retries only arrive in PR 2, after per-question results are saved.
- Never print, log or commit a secret. New secrets are GitHub environment secrets mapped in `deploy.yml`.
- Signed commits only, with an explicit path list: `git commit -S -m "<type>(<scope>): ..." -- <paths>`.
- Run `pre-commit run --files <changed files>` before every commit. Never run the full test
  suite locally (CI does): run only the touched test files plus `tests/test_authz_matrix_complete.py`
  whenever a route is added, removed or re-guarded.
- Run `graphify query "<question>"` before grep or raw source reads. Run `graphify update .` after code changes.
- Conventional commits with scopes: `feat(tasks):`, `feat(marking):`, `ci(deploy):`, `test(tasks):`, `docs(ci):`.
- Do not push or open PRs unless the lead asks.
- Region `us-central1`. Service, queue and job names follow `lemely-<environment>-*` / `lemely-worker-<environment>`.

---

## Audit summary (why these candidates, and not others)

Facts confirmed on 2026-11-29 (sources at the end of this section):
- Cloud Tasks: 1,000,000 billable operations per month free per billing account, then
  $0.40 per million. An operation is an API call or a push delivery attempt (chunked at 32 KB).
- HTTP-target dispatch deadline: default 10 minutes, allowed range 15 s to 30 minutes.
- Max schedule time 30 days ahead. Task-name dedup lasts up to 24 hours after the task is deleted.
- Cloud Scheduler: $0.10 per job per 31 days, billed per job (not per run). 3 jobs per month
  free per billing account.
- Cloud Run request-based billing: CPU is allocated only while a request is being processed.
  Idle instances that are not min instances are not charged. Free tier per billing account:
  180,000 vCPU-seconds, 360,000 GiB-seconds and 2 million requests a month.

Not confirmed (treat as estimates): Tier 1 prices of $0.000024 per vCPU-second, $0.0000025
per GiB-second and $0.40 per million requests; whether container startup time is billed;
how long Cloud Run keeps an idle instance (believed to be up to 15 minutes); Cloudflare's
roughly 100 s proxy limit; whether the Cloud Tasks service agent needs an explicit
`roles/iam.serviceAccountTokenCreator` grant for OIDC (newer projects have it through the
service-agent role).

Unit cost used below: a 1 vCPU / 2 GiB instance costs about $0.000029 per billed second past
the free tier.

| # | Candidate | Current mechanism | Problem | Cloud Tasks effect | Verdict |
|---|---|---|---|---|---|
| 1 | Student marking | Whole run inside the SSE response of `POST /student/correct` (`student.py:1059` on L6, `:1031` on develop) | Dropped client means CPU is throttled mid-run. 300 s request timeout. Cloudflare limit on the streamed response. Paid work lost | Same CPU-seconds (the request is already billed for the whole run) plus about 2 free task ops | **Do (approved)** |
| 2 | Teacher marking | `_grading_pool` thread after the response (`teacher.py:341`, `_start_run_if_claimed` `:665`, `_run_grading_job` `:520`) | Runs with throttled CPU from the first second. Lost on scale-down ("lost run" after 20 min) | Bills the run's CPU, which today is mostly starved: about +$0.007 per 4-minute paper past the free tier, $0 inside it | **Do (approved)**. Flag the small rise |
| 3 | Quiz marking | Daemon `threading.Thread` after the submit response (`quiz.py:461-506`, called at `:913`) | Same throttling as #2. **No claim fence**: two runs of `mark_submission` (`quiz_marking_repo.py:173`) both pay | +about $0.0009 per 30 s submission past the free tier. Needs a new claim column | **Do**. Flag the small rise |
| 4 | Flashcard generation (#381) | Cloud Scheduler `* * * * *` → `POST /api/internal/flashcards/generate` through the public host (`flashcards.py:97-107`, `run_generation` `flashcard_repo.py:484`, 90 s timeout `:268`) | Up to 60 s start delay. A 90 s generation plus overhead through Cloudflare is close to its limit. 43,200 ticks a month, and it uses the second of 3 free Scheduler jobs. Correction to the brief: ticks one minute apart keep an instance warm, so these are about 43k *warm* requests, not 43k cold starts | Lower: removes about 8,600 vCPU-s, 17,000 GiB-s and 43k requests a month (about $0.25 past the free tier) and frees a Scheduler job ($0.10 if it was the 4th). Starts immediately. Bypasses Cloudflare | **Do** (after #381) |
| 5 | Notification sweeper (announcements, 19:00 streak warnings, 08:00 study-plan reminders, paper purge, tutoring email) | In-process `asyncio` loop started in lifespan (`app.py:157`, `run_sweeper` `scheduled_notifications.py:546`) | Gets CPU only while some request is open. Does not run when scaled to zero, so reminders fire late or never on quiet days | Correct, but adds idle wake-ups: one every 15 min is about 2,976 a month, at most about $1/month past the free tier (cold starts dominate) | **User decision**: optional Phase S, not started without approval |
| 6 | Waitlist confirmation mail | `BackgroundTasks` after the response (`waitlist.py:211-213`) | Throttled after the response, so mail can be late | Same cost. Low volume. Payload would hold an email address at rest in the queue | Does not clearly qualify. Deferred |
| 7 | Waitlist digest | Daily Scheduler job (`.github/scheduler-jobs.json`) | None: synchronous request with full CPU | None | Does not help |
| 8 | Teacher scheme upload parse | In-request deterministic parse with a bounded timeout (`teacher.py:1370-1440`) | None (no model call) | None | Does not help |
| 9 | Teacher quiz generation | In-request Gemini call (`teacher.py:1768`) | Only a risk if it passes ~100 s. No evidence it does | Would need a UI rewrite | Does not help now. Revisit if 524s appear in logs |
| 10 | Paper check / detect (L6 `marking.py:338`) | In-request, short | None | None | Does not help |
| 11 | Account purge | Manual CLI (`purge_cli.py:182`) | Not deployed | None | Does not help |
| 12 | In-run thread pools (`io/gemini.py:946`, `answer_extraction.py:873`, `binding/orchestrate.py:492`) | Parallelism inside one run | Covered by moving the run | None separately | Not a candidate |

Sources: cloud.google.com/tasks/pricing; docs.cloud.google.com/tasks/docs/reference/rest/v2beta3 (Task.dispatchDeadline);
cloud.google.com/tasks/docs/quotas; cloud.google.com/scheduler/pricing; cloud.google.com/run/pricing.

### Monthly cost before and after (assumed volume: 1,000 student papers, 500 teacher papers, 2,000 quiz submissions, 1,000 decks a month; ~4 min per paper, ~30 s per quiz, ~60 s per deck)

| Item | Before | After | Note |
|---|---|---|---|
| Student marking | 240,000 vCPU-s billed in SSE requests ≈ $7.0 past free tier | Same ≈ $7.0, plus ~2,000 task ops ($0) and occasional worker cold starts (~$0.0004 each, unconfirmed) | Unchanged |
| Teacher marking | Mostly unbilled but starved, so runs stall or are lost | 120,000 vCPU-s ≈ $3.5 past free tier | The CPU the run should have had |
| Quiz marking | Mostly unbilled but starved | 60,000 vCPU-s ≈ $1.7 past free tier | Same reason |
| Flashcards | 43,200 ticks ≈ $0.25 + Scheduler job $0–0.10 + generation CPU | Generation CPU only, 2,000 task ops ($0) | −$0.25 to −$0.35 |
| Cloud Tasks | — | ~7,000 ops ≪ 1M free | $0 |

The free tier (180k vCPU-s) covers about 750 four-minute papers a month across everything. At
low volume every row above is $0.

---

## Dependencies and order

| Phase | Tasks | Depends on | Can start |
|---|---|---|---|
| 0 Shared infra | T1–T6 | develop only | **Now** |
| Q Quiz marking | T7–T8 | T1–T4 | **Now** (after T4) |
| M PR 1 marking | T9–T14 | T1–T6 and **L6** (`redesign/l06-upload`: `marking_progress`, `claim_delivery`, `/marking/{id}/events`) | Blocked on L6 merge |
| M PR 2 retries | T15–T17 | PR 1 merged and soaked for a week | Blocked on PR 1 |
| F Flashcards | T18 | T1–T6 and **#381** (`redesign/l10-flashcards`) | Blocked on #381 merge |
| S Sweeper | T19 | T1–T6 and **user approval** | Blocked on approval |

PR split: **PR A** = T1–T8 (shared infra, quiz marking; ships dark until the user does the
manual GCP steps). **PR 1** = T9–T14. **PR 2** = T15–T17. **PR F** = T18. **PR S** = T19 (optional).

Migration numbers: develop's head is `0060`. #381 adds `0061`, and L6 adds `0056` (renumbered
when it merges). Every new migration here takes the next free number from
`alembic -c lemely/db/alembic.ini heads` at implementation time and sets `down_revision` to
the current head. If another branch merges first, rebase and renumber.

---

## Manual one-time steps for the user (per environment: staging, then production)

These need an owner account. The deploy service account cannot grant project IAM.

```bash
PROJECT_ID=...            # the GCP project
ENV=staging               # then production
DEPLOYER=$(gh variable get GCP_SERVICE_ACCOUNT)   # deploy SA email
RUNTIME=lemely-backend-$ENV@$PROJECT_ID.iam.gserviceaccount.com

gcloud services enable cloudtasks.googleapis.com --project=$PROJECT_ID

# Deploy SA may create and update queues (narrow custom role, same pattern as the Scheduler role in docs/ci-cd.md)
gcloud iam roles create lemelyDeployTasksManager --project=$PROJECT_ID \
  --title="Lemely deploy: manage Cloud Tasks queues" --stage=GA \
  --permissions=cloudtasks.queues.create,cloudtasks.queues.update,cloudtasks.queues.get,cloudtasks.queues.list,cloudtasks.locations.get
gcloud projects add-iam-policy-binding $PROJECT_ID --member="serviceAccount:$DEPLOYER" \
  --role="projects/$PROJECT_ID/roles/lemelyDeployTasksManager" --condition=None

# Backend runtime SA may create tasks, and may mint the OIDC token as itself
gcloud projects add-iam-policy-binding $PROJECT_ID --member="serviceAccount:$RUNTIME" \
  --role=roles/cloudtasks.enqueuer --condition=None
gcloud iam service-accounts add-iam-policy-binding $RUNTIME --project=$PROJECT_ID \
  --member="serviceAccount:$RUNTIME" --role=roles/iam.serviceAccountUser
```

GitHub, per environment:
- Secret `TASKS_SECRET`: a random string (`openssl rand -hex 32`, pasted into the GitHub UI, never echoed into logs).
- Variable `TASKS_BACKEND`: leave unset (`inline`) until the steps above are done, then set it to `cloud`.
- Variable `MARKING_VIA_TASKS`: set to `true` only after PR 1 deploys (T14).

`run.invoker` on the worker for the runtime SA is granted by `deploy.yml` (the deployer has `roles/run.admin`).

---

## Phase 0: shared infrastructure (start now)

### Task 1: `TasksSettings`

**Files:**
- Modify: `lemely/runtime/config.py` (new `TasksSettings` class after `WaitlistSettings`, about line 1300; new field `tasks: TasksSettings = TasksSettings()` in `Settings` after `waitlist:`, about line 1466)
- Modify: `lemely/runtime/example_toml.py` (a commented `[tasks]` block after the waitlist block, about line 620)
- Test: `tests/test_tasks_settings.py`

**Interfaces:**
- Produces: `Settings.tasks.backend: Literal["inline", "cloud"]`, `.secret: OptionalSecret`,
  `.project: str | None`, `.location: str`, `.queue: str`, `.worker_url: str | None`,
  `.invoker_service_account: str | None`, `.serve_worker_routes: bool`, `.marking_via_tasks: bool`,
  `.dispatch_deadline_seconds: int`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_tasks_settings.py
from __future__ import annotations

import pytest
from pydantic import ValidationError

from lemely.runtime.config import Settings, TasksSettings


def test_defaults_are_local_inline_and_off() -> None:
    s = TasksSettings()
    assert s.backend == "inline"
    assert s.secret is None
    assert s.serve_worker_routes is False
    assert s.marking_via_tasks is False
    assert s.location == "us-central1"
    assert s.dispatch_deadline_seconds == 1800


def test_env_maps_nested_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LEMELY_TASKS__BACKEND", "cloud")
    monkeypatch.setenv("LEMELY_TASKS__SECRET", "s3cret")
    monkeypatch.setenv("LEMELY_TASKS__QUEUE", "lemely-staging-worker")
    s = Settings().tasks
    assert s.backend == "cloud"
    assert s.secret is not None and s.secret.get_secret_value() == "s3cret"
    assert s.queue == "lemely-staging-worker"


def test_deadline_is_bounded_by_cloud_tasks_limits() -> None:
    with pytest.raises(ValidationError):
        TasksSettings(dispatch_deadline_seconds=1801)
    with pytest.raises(ValidationError):
        TasksSettings(dispatch_deadline_seconds=14)


def test_unknown_backend_is_refused() -> None:
    with pytest.raises(ValidationError):
        TasksSettings(backend="celery")  # type: ignore[arg-type]
```

- [ ] **Step 2: Run it and see it fail**

Run: `source .venv/bin/activate && pytest tests/test_tasks_settings.py -v`
Expected: FAIL, `ImportError: cannot import name 'TasksSettings'`.

- [ ] **Step 3: Implement**

```python
class TasksSettings(BaseModel):
    """Background work run as Cloud Tasks requests on the ``lemely-worker`` service.

    ``backend="inline"`` (the default, and the only mode for local dev and tests) runs a
    job on a daemon thread in this process, which is today's behaviour. ``"cloud"`` creates
    an HTTP task that Cloud Tasks delivers to ``worker_url`` with an OIDC token for
    ``invoker_service_account`` and the ``X-Cron-Secret`` header set to ``secret``.
    ``serve_worker_routes`` mounts ``/api/internal/tasks/*`` and is true only on the worker
    service. Deployed, every field is a ``LEMELY_TASKS__*`` environment variable; never put
    ``secret`` in ``lemely.toml``.
    """

    model_config = ConfigDict(extra="forbid")
    backend: Literal["inline", "cloud"] = "inline"
    secret: OptionalSecret = None
    project: str | None = None
    location: str = "us-central1"
    queue: str = "lemely-local-worker"
    worker_url: str | None = None
    invoker_service_account: str | None = None
    serve_worker_routes: bool = False
    marking_via_tasks: bool = False
    # Cloud Tasks allows 15 s to 30 min for HTTP targets; the worker's --timeout matches.
    dispatch_deadline_seconds: int = Field(default=1800, ge=15, le=1800)
```

Add `tasks: TasksSettings = TasksSettings()` to `Settings`. In `example_toml.py`, append
commented lines only (`# [tasks]`, `# backend = "inline"`, and a note that the secret is
`LEMELY_TASKS__SECRET`, never in the file), following the waitlist block's style.

- [ ] **Step 4: Run it and see it pass**

Run: `pytest tests/test_tasks_settings.py tests/test_example_toml*.py -v`
Expected: PASS. If an example-toml drift test fails, regenerate the example the way that test's message says.

- [ ] **Step 5: Commit**

```bash
pre-commit run --files lemely/runtime/config.py lemely/runtime/example_toml.py tests/test_tasks_settings.py
git commit -S -m "feat(tasks): add tasks settings for the cloud tasks worker" -- lemely/runtime/config.py lemely/runtime/example_toml.py tests/test_tasks_settings.py lemely.toml.example
```
(Include `lemely.toml.example` only if the generator changed it.)

### Task 2: shared internal-route secret check

**Files:**
- Create (only if absent on develop): `lemely/web/cron_auth.py`
- Test: `tests/test_cron_auth.py` (create only if absent)

`require_cron_secret` lands with #381. Develop does not have it yet. To avoid blocking on
#381, create the file with **byte-identical** content to `git show redesign/l10-flashcards:lemely/web/cron_auth.py`
so the later merge is clean. Do not change `waitlist.py` here (#381 does that).

- [ ] **Step 1: Check**

Run: `test -f lemely/web/cron_auth.py && echo present || echo absent`
If `present`, skip to Task 3.

- [ ] **Step 2: Write the failing test**

```python
# tests/test_cron_auth.py
from __future__ import annotations

import pytest
from fastapi import HTTPException
from pydantic import SecretStr

from lemely.web.cron_auth import require_cron_secret


def test_unset_secret_hides_the_route() -> None:
    with pytest.raises(HTTPException) as exc:
        require_cron_secret(None, "anything")
    assert exc.value.status_code == 404


@pytest.mark.parametrize("presented", [None, "", "wrong"])
def test_missing_or_wrong_secret_is_forbidden(presented: str | None) -> None:
    with pytest.raises(HTTPException) as exc:
        require_cron_secret(SecretStr("right"), presented)
    assert exc.value.status_code == 403


def test_empty_configured_secret_never_matches() -> None:
    with pytest.raises(HTTPException) as exc:
        require_cron_secret(SecretStr(""), "")
    assert exc.value.status_code == 403


def test_matching_secret_passes() -> None:
    require_cron_secret(SecretStr("right"), "right")
```

- [ ] **Step 3: Run it and see it fail** (`ModuleNotFoundError`).
- [ ] **Step 4: Create the file**

```bash
git show redesign/l10-flashcards:lemely/web/cron_auth.py > lemely/web/cron_auth.py
```

- [ ] **Step 5: Run it and see it pass**: `pytest tests/test_cron_auth.py -v`.
- [ ] **Step 6: Commit**

```bash
pre-commit run --files lemely/web/cron_auth.py tests/test_cron_auth.py
git commit -S -m "feat(tasks): shared secret check for internal routes" -- lemely/web/cron_auth.py tests/test_cron_auth.py
```

### Task 3: the enqueue helper

**Files:**
- Create: `lemely/web/tasks.py`
- Modify: `lemely/web/deps.py` (add `get_task_enqueuer`)
- Test: `tests/test_web_tasks.py`

**Interfaces:**
- Produces:
  - `TaskSpec(name: str, path: str, payload: Mapping[str, str | int])` (frozen dataclass).
    `name` must match `^[A-Za-z0-9_-]{1,500}$`.
  - `class TaskEnqueuer(Protocol): def enqueue(self, spec: TaskSpec) -> bool` → `True` if
    created, `False` if a task with that name already exists. Raises `TaskEnqueueError` on any other failure.
  - `register_inline_handler(path: str, handler: Callable[[Mapping[str, str | int]], None]) -> None`
  - `InlineEnqueuer`, `CloudTasksEnqueuer`, `get_task_enqueuer() -> TaskEnqueuer`
  - `TASK_RETRY_HEADER = "X-CloudTasks-TaskRetryCount"`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_web_tasks.py
from __future__ import annotations

import json
import threading

import httpx
import pytest
from pydantic import SecretStr

from lemely.runtime.config import TasksSettings
from lemely.web import tasks
from lemely.web.tasks import CloudTasksEnqueuer, InlineEnqueuer, TaskEnqueueError, TaskSpec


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

    enq = CloudTasksEnqueuer(_settings(), token=lambda: "tok", transport=httpx.MockTransport(handler))
    created = enq.enqueue(TaskSpec(name="quiz-mark-abc", path="/api/internal/tasks/quiz-marking", payload={"submissionId": "abc"}))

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
    assert http["url"] == "https://lemely-worker-staging-abc.a.run.app/api/internal/tasks/quiz-marking"
    assert http["httpMethod"] == "POST"
    assert http["headers"]["X-Cron-Secret"] == "s3cret"
    assert http["headers"]["Content-Type"] == "application/json"
    assert http["oidcToken"] == {
        "serviceAccountEmail": "lemely-backend-staging@proj.iam.gserviceaccount.com",
        "audience": "https://lemely-worker-staging-abc.a.run.app",
    }


def test_existing_name_is_not_an_error() -> None:
    transport = httpx.MockTransport(lambda r: httpx.Response(409, json={"error": {"status": "ALREADY_EXISTS"}}))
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
```

- [ ] **Step 2: Run it and see it fail**: `pytest tests/test_web_tasks.py -v` → `ModuleNotFoundError`.

- [ ] **Step 3: Implement `lemely/web/tasks.py`**

```python
"""Create background jobs as Cloud Tasks HTTP tasks, or run them inline in dev.

A job is named (``TaskSpec.name``), so creating it twice is a no-op: Cloud Tasks refuses a
second task with a live or recently deleted name (up to 24 hours after deletion), and
:class:`InlineEnqueuer` remembers names for the life of the process. A name is a
duplicate-*enqueue* guard only. Delivery is at least once, so every handler still claims its
job in the database before any paid call.

Cloud Tasks calls the worker service's ``run.app`` URL directly. Cloudflare's request limit
does not apply, and Cloud Run IAM checks the OIDC token before the container sees the request.
The ``X-Cron-Secret`` header is the second check, made by the route itself.
"""

from __future__ import annotations

import contextvars
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final, Protocol

import httpx
import structlog

from lemely.runtime.config import TasksSettings  # noqa: TC001 - used at runtime

log = structlog.get_logger(__name__)

TASK_RETRY_HEADER: Final = "X-CloudTasks-TaskRetryCount"
SECRET_HEADER: Final = "X-Cron-Secret"  # noqa: S105 - a header name
_NAME = re.compile(r"^[A-Za-z0-9_-]{1,500}$")
_API: Final = "https://cloudtasks.googleapis.com/v2"

Payload = Mapping[str, str | int]


class TaskEnqueueError(RuntimeError):
    """The task could not be created (not a duplicate). The message never holds the secret."""


@dataclass(frozen=True, slots=True)
class TaskSpec:
    name: str
    path: str
    payload: Payload

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.name):
            raise ValueError(f"invalid task name: {self.name!r}")
        if not self.path.startswith("/"):
            raise ValueError(f"task path must be absolute: {self.path!r}")


class TaskEnqueuer(Protocol):
    def enqueue(self, spec: TaskSpec) -> bool: ...


_inline_handlers: dict[str, Callable[[Payload], None]] = {}


def register_inline_handler(path: str, handler: Callable[[Payload], None]) -> None:
    """Map a task path to the function the inline backend runs for it."""
    _inline_handlers[path] = handler


class InlineEnqueuer:
    """Local-dev and test backend: runs the handler on a daemon thread, once per name.

    This is today's behaviour (a thread after the response). Deployed with
    ``backend="inline"`` it inherits today's CPU throttling, which is why deploys set ``cloud``.
    """

    def __init__(self) -> None:
        self._seen: set[str] = set()
        self._lock = threading.Lock()

    def enqueue(self, spec: TaskSpec) -> bool:
        with self._lock:
            if spec.name in self._seen:
                return False
            self._seen.add(spec.name)
        handler = _inline_handlers.get(spec.path)
        if handler is None:
            raise TaskEnqueueError(f"no inline handler for {spec.path}")
        ctx = contextvars.copy_context()

        def run() -> None:
            try:
                ctx.run(handler, spec.payload)
            except Exception:
                log.exception("inline_task_failed", task=spec.name)

        threading.Thread(target=run, name=f"task-{spec.name}", daemon=True).start()
        return True


def _default_token() -> str:
    import google.auth
    import google.auth.transport.requests

    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    credentials.refresh(google.auth.transport.requests.Request())
    return str(credentials.token)


class CloudTasksEnqueuer:
    """Creates HTTP tasks through the Cloud Tasks REST API as the runtime service account."""

    def __init__(
        self,
        settings: TasksSettings,
        *,
        token: Callable[[], str] = _default_token,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        missing = [
            n
            for n in ("project", "worker_url", "invoker_service_account", "secret")
            if not getattr(settings, n)
        ]
        if missing:
            raise ValueError(f"[tasks] backend=cloud needs: {', '.join(missing)}")
        self._s = settings
        self._token = token
        self._client = httpx.Client(transport=transport, timeout=10.0)

    def _queue_path(self) -> str:
        s = self._s
        return f"projects/{s.project}/locations/{s.location}/queues/{s.queue}"

    def enqueue(self, spec: TaskSpec) -> bool:
        s = self._s
        assert s.secret is not None and s.worker_url is not None  # checked in __init__
        worker = s.worker_url.rstrip("/")
        body = {
            "task": {
                "name": f"{self._queue_path()}/tasks/{spec.name}",
                "dispatchDeadline": f"{s.dispatch_deadline_seconds}s",
                "httpRequest": {
                    "url": f"{worker}{spec.path}",
                    "httpMethod": "POST",
                    "headers": {
                        "Content-Type": "application/json",
                        SECRET_HEADER: s.secret.get_secret_value(),
                    },
                    "body": _b64_json(spec.payload),
                    "oidcToken": {
                        "serviceAccountEmail": s.invoker_service_account,
                        "audience": worker,
                    },
                },
            }
        }
        response = self._client.post(
            f"{_API}/{self._queue_path()}/tasks",
            json=body,
            headers={"Authorization": f"Bearer {self._token()}"},
        )
        if response.status_code == 409:
            log.info("task_already_exists", task=spec.name)
            return False
        if response.status_code >= 400:
            raise TaskEnqueueError(f"Cloud Tasks refused {spec.name}: HTTP {response.status_code}")
        log.info("task_created", task=spec.name, path=spec.path)
        return True


def _b64_json(payload: Payload) -> str:
    import base64
    import json

    return base64.b64encode(json.dumps(dict(payload)).encode()).decode()
```

Note for the test: `http["body"]` is base64. Add an assertion that decodes it:
`assert json.loads(base64.b64decode(http["body"])) == {"submissionId": "abc"}` (add `import base64`).

- [ ] **Step 4: Add the dependency in `lemely/web/deps.py`**

```python
@lru_cache(maxsize=1)
def _task_enqueuer() -> TaskEnqueuer:
    settings = get_settings()
    if settings.tasks.backend == "cloud":
        return CloudTasksEnqueuer(settings.tasks)
    return InlineEnqueuer()


def get_task_enqueuer() -> TaskEnqueuer:
    """The process-wide enqueuer (FastAPI dependency; override it in tests)."""
    return _task_enqueuer()
```

Use the module's existing caching style if it differs (check how `get_email_provider` is cached).

- [ ] **Step 5: Run the tests**: `pytest tests/test_web_tasks.py -v` → PASS.
- [ ] **Step 6: Commit**

```bash
pre-commit run --files lemely/web/tasks.py lemely/web/deps.py tests/test_web_tasks.py
git commit -S -m "feat(tasks): named cloud tasks enqueue helper with an inline dev backend" -- lemely/web/tasks.py lemely/web/deps.py tests/test_web_tasks.py
```

### Task 4: worker-only internal router, auth and authz matrix

**Files:**
- Create: `lemely/web/routers/internal_tasks.py`
- Modify: `lemely/web/app.py` (mount the router only when `settings.tasks.serve_worker_routes`, next to the other `include_router` calls, about line 256; add a startup log line)
- Modify: `tests/test_authz_matrix_complete.py` (see below)
- Test: `tests/test_web_internal_tasks.py`

**Interfaces:**
- Produces: `router = APIRouter(prefix="/api/internal/tasks", include_in_schema=False, dependencies=[Depends(require_task_secret)])`;
  `require_task_secret(settings, x_cron_secret)`; `delivery_count(request) -> int` (reads `X-CloudTasks-TaskRetryCount`, default 0).
  Later tasks add their handlers to this router. A handler always returns 200 with
  `{"outcome": "<ran|skipped|failed>"}`, so Cloud Tasks retries only when the handler never ran.
- Add a placeholder-free health route used by deploy smoke checks: `POST /api/internal/tasks/ping` → `{"outcome": "ok"}`.

The authz matrix enumerates routes from the app the test builds. Because these routes mount
only on the worker, the default test app has none of them. Add a second check in the same file:

```python
WORKER_EXPECTED: dict[tuple[str, str], str] = {
    # Cloud Tasks worker routes (lemely/web/routers/internal_tasks.py): mounted only on the
    # lemely-worker service (tasks.serve_worker_routes), behind Cloud Run IAM (OIDC) and the
    # X-Cron-Secret header. Not user routes.
    ("POST", "/api/internal/tasks/ping"): PUBLIC,
}
```

and a test that builds the app with `serve_worker_routes=True` and asserts its route set
equals `EXPECTED | WORKER_EXPECTED`. Each later task that adds a handler adds its row here.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_web_internal_tasks.py
from __future__ import annotations

import pytest


def test_backend_service_has_no_worker_routes(worker_app_factory) -> None:
    client = worker_app_factory(worker=False, secret="s")
    assert client.post("/api/internal/tasks/ping", headers={"X-Cron-Secret": "s"}).status_code == 404


@pytest.mark.parametrize("header", [None, "", "wrong"])
def test_worker_refuses_a_bad_secret(worker_app_factory, header: str | None) -> None:
    client = worker_app_factory(worker=True, secret="s")
    headers = {} if header is None else {"X-Cron-Secret": header}
    assert client.post("/api/internal/tasks/ping", headers=headers).status_code == 403


def test_worker_without_secret_hides_routes(worker_app_factory) -> None:
    client = worker_app_factory(worker=True, secret=None)
    assert client.post("/api/internal/tasks/ping", headers={"X-Cron-Secret": "x"}).status_code == 404


def test_worker_accepts_the_secret(worker_app_factory) -> None:
    client = worker_app_factory(worker=True, secret="s")
    r = client.post("/api/internal/tasks/ping", headers={"X-Cron-Secret": "s"})
    assert r.status_code == 200
    assert r.json() == {"outcome": "ok"}
```

Mounting is decided inside `create_app()`, so `worker_app_factory` must set the env vars
(`LEMELY_TASKS__SERVE_WORKER_ROUTES`, `LEMELY_TASKS__SECRET`) with `monkeypatch`, clear the
`get_settings` cache, then call `create_app()`. Put the fixture in `tests/conftest.py` next to
the existing app fixtures, following how they reset cached settings:

```python
@pytest.fixture
def worker_app_factory(monkeypatch: pytest.MonkeyPatch):
    from fastapi.testclient import TestClient

    from lemely.web.app import create_app
    from lemely.web.deps import get_settings

    def build(*, worker: bool, secret: str | None) -> TestClient:
        monkeypatch.setenv("LEMELY_TASKS__SERVE_WORKER_ROUTES", "true" if worker else "false")
        if secret is None:
            monkeypatch.delenv("LEMELY_TASKS__SECRET", raising=False)
        else:
            monkeypatch.setenv("LEMELY_TASKS__SECRET", secret)
        get_settings.cache_clear()
        return TestClient(create_app())

    yield build
    get_settings.cache_clear()
```

- [ ] **Step 2: Run and see them fail** (404 on the worker routes).

- [ ] **Step 3: Implement the router**

```python
"""Cloud Tasks handlers, mounted only on the lemely-worker service.

Every route here: (1) is reached only through Cloud Run IAM (the worker service is
``--no-allow-unauthenticated``; the task carries an OIDC token), (2) checks ``X-Cron-Secret``,
(3) claims its job in the database before any paid call, and (4) answers 200 whatever the job's
outcome (the outcome is recorded on the job's own row). A non-2xx answer makes Cloud Tasks
retry, which is only safe for a delivery that never reached the claim.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request

from lemely.runtime.config import Settings  # noqa: TC001 - FastAPI resolves it at runtime
from lemely.web.cron_auth import require_cron_secret
from lemely.web.deps import get_settings
from lemely.web.tasks import TASK_RETRY_HEADER


def require_task_secret(
    settings: Annotated[Settings, Depends(get_settings)],
    x_cron_secret: Annotated[str | None, Header()] = None,
) -> None:
    require_cron_secret(settings.tasks.secret, x_cron_secret)


def delivery_count(request: Request) -> int:
    raw = request.headers.get(TASK_RETRY_HEADER, "0")
    return int(raw) if raw.isdigit() else 0


router = APIRouter(
    prefix="/api/internal/tasks",
    include_in_schema=False,
    dependencies=[Depends(require_task_secret)],
)


@router.post("/ping")
def ping() -> dict[str, str]:
    return {"outcome": "ok"}
```

In `create_app()`: `if settings.tasks.serve_worker_routes: app.include_router(internal_tasks.router)`.
In `_lifespan`, add next to the mock-email check:

```python
if os.environ.get("K_SERVICE") and settings.tasks.backend == "inline" and settings.tasks.marking_via_tasks:
    raise RuntimeError("[tasks] marking_via_tasks needs backend=cloud on a deployed service: refusing to start.")
```

Also skip starting the notification sweeper on the worker (`if settings.notifications.sweeper_enabled and not settings.tasks.serve_worker_routes:`),
so two services do not both sweep.

- [ ] **Step 4: Update the authz matrix** as described above. Run:
`pytest tests/test_web_internal_tasks.py tests/test_authz_matrix_complete.py -v` → PASS.
- [ ] **Step 5: Commit**

```bash
pre-commit run --files lemely/web/routers/internal_tasks.py lemely/web/app.py tests/test_web_internal_tasks.py tests/test_authz_matrix_complete.py tests/conftest.py
git commit -S -m "feat(tasks): worker-only internal task router behind the cron secret" -- lemely/web/routers/internal_tasks.py lemely/web/app.py tests/test_web_internal_tasks.py tests/test_authz_matrix_complete.py tests/conftest.py
```

### Task 5: queue reconcile script

**Files:**
- Create: `.github/tasks-queues.json`
- Create: `scripts/tasks_queue_reconcile.py` (model it on `scripts/scheduler_reconcile.py`: same `Runner` injection, `--dry-run`, `--environment`, `--project`, `--location`)
- Test: `tests/test_tasks_queue_reconcile.py` (model it on `tests/test_scheduler_reconcile.py`)

**Interfaces:**
- Produces: queue `lemely-<environment>-worker`. Reconciled settings come from the JSON.

```json
{
  "_comment": "Desired Cloud Tasks queues, reconciled on every deploy by scripts/tasks_queue_reconcile.py as lemely-<environment>-<id>. Created when missing, updated when present, never deleted. maxConcurrentDispatches must not exceed the worker's max-instances x concurrency (3 x 1), or Cloud Run answers 429 and, with maxAttempts 1, the task is dropped. maxAttempts stays 1 until PR 2 saves per-question results. See docs/ci-cd.md.",
  "queues": [
    {
      "id": "worker",
      "maxConcurrentDispatches": 3,
      "maxDispatchesPerSecond": 1,
      "maxAttempts": 1,
      "minBackoff": "10s",
      "maxBackoff": "300s"
    }
  ]
}
```

- [ ] **Step 1: Failing tests**: with a fake runner, (a) a missing queue → one
  `gcloud tasks queues create lemely-staging-worker --location=us-central1 --project=p --max-concurrent-dispatches=3 --max-dispatches-per-second=1 --max-attempts=1 --min-backoff=10s --max-backoff=300s`;
  (b) an existing queue → the same flags with `update`; (c) `--dry-run` runs nothing and prints both plans;
  (d) a JSON entry with `maxConcurrentDispatches` > 3 is refused with exit code 2;
  (e) the script never runs `delete`.
- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement** (`describe` to decide create vs update: exit code 0 means it exists, a `NOT_FOUND` error means create; any other error fails the step).
- [ ] **Step 4: Run** `pytest tests/test_tasks_queue_reconcile.py -v` → PASS.
- [ ] **Step 5: Commit**

```bash
pre-commit run --files .github/tasks-queues.json scripts/tasks_queue_reconcile.py tests/test_tasks_queue_reconcile.py
git commit -S -m "ci(deploy): reconcile the cloud tasks worker queue" -- .github/tasks-queues.json scripts/tasks_queue_reconcile.py tests/test_tasks_queue_reconcile.py
```

### Task 6: deploy the worker service and wire the backend

**Files:**
- Modify: `.github/workflows/deploy.yml` (job `deploy-backend`: add steps after "Verify the serving revision runs this commit", before the Scheduler reconcile)
- Modify: `docs/ci-cd.md` (new "Cloud Tasks worker" section after "Cloud Scheduler jobs", about line 952, holding the manual steps from the top of this plan)
- Modify: `docs/deployment.md` (one paragraph: the second service, why it is IAM-only, and its timeout)
- Test: `tests/test_deploy_workflow.py` if it exists (follow its pattern for asserting deploy flags); otherwise add `tests/test_deploy_worker_flags.py` that loads the YAML and asserts the worker flags below.

Steps to add (all gated on `vars.TASKS_BACKEND == 'cloud'` so the workflow keeps working before the manual steps):

1. **Reconcile queue**: `python3 scripts/tasks_queue_reconcile.py --environment "$ENV" --project "${{ vars.GCP_PROJECT_ID }}" --location us-central1`.
2. **Deploy worker** with `google-github-actions/deploy-cloudrun@v3`, the same `${{ env.IMAGE }}`, `service: lemely-worker-${{ env }}`, and
   `flags: --no-allow-unauthenticated --service-account=lemely-backend-<env>@<project>.iam.gserviceaccount.com --max-instances=3 --min-instances=0 --concurrency=1 --memory=2Gi --cpu=1 --timeout=1800 --port=8000 --execution-environment=gen2`.
   `env_vars`: the backend's full list (copy it, do not reference it, since YAML anchors are not supported in Actions), plus
   `LEMELY_TASKS__SERVE_WORKER_ROUTES=true`, `LEMELY_TASKS__SECRET=${{ secrets.TASKS_SECRET }}`,
   `LEMELY_NOTIFICATIONS__SWEEPER_ENABLED=false`, and `revision_traffic: LATEST=100`.
   Comment why: `--concurrency=1` because one marking run sits near the 2 GiB budget (see the backend's memory comment); `--timeout=1800` matches the 30-minute Cloud Tasks maximum.
3. **Grant invoker**: `gcloud run services add-iam-policy-binding lemely-worker-$ENV --region=us-central1 --member=serviceAccount:lemely-backend-$ENV@$PROJECT.iam.gserviceaccount.com --role=roles/run.invoker` (idempotent).
4. **Read worker URL** (`gcloud run services describe ... --format='value(status.url)'`, refusing a tag URL exactly like the existing backend step).
5. **Backend env**: add to the backend deploy's `env_vars`:
   `LEMELY_TASKS__BACKEND=${{ vars.TASKS_BACKEND || 'inline' }}`, `LEMELY_TASKS__SECRET=${{ secrets.TASKS_SECRET }}`,
   `LEMELY_TASKS__PROJECT=${{ vars.GCP_PROJECT_ID }}`, `LEMELY_TASKS__QUEUE=lemely-<env>-worker`,
   `LEMELY_TASKS__INVOKER_SERVICE_ACCOUNT=lemely-backend-<env>@<project>.iam.gserviceaccount.com`,
   `LEMELY_TASKS__MARKING_VIA_TASKS=${{ vars.MARKING_VIA_TASKS || 'false' }}`, and
   `LEMELY_TASKS__WORKER_URL`. The worker URL is stable per service (`https://lemely-worker-<env>-<hash>.<region>.run.app`).
   Order the steps so the worker deploys first and its URL is an output the backend deploy consumes. That means moving the worker
   deploy before the backend deploy, which is fine: the worker serves no user traffic.
6. **Smoke**: from the runner, `curl -sf -X POST -H "Authorization: Bearer $(gcloud auth print-identity-token --audiences=$WORKER_URL)" -H "X-Cron-Secret: $TASKS_SECRET" $WORKER_URL/api/internal/tasks/ping`.
   This needs the deployer to hold `run.invoker` on the worker too: add it in step 3. Mask the secret with `::add-mask::`.

- [ ] **Step 1: Failing test** asserting the worker step's flags contain `--no-allow-unauthenticated`, `--min-instances=0`, `--concurrency=1`, `--timeout=1800`, and that **no** step anywhere contains `--no-cpu-throttling`.
- [ ] **Step 2: Run and see it fail.**
- [ ] **Step 3: Edit `deploy.yml` and the docs.**
- [ ] **Step 4: Run** the test and `actionlint .github/workflows/deploy.yml` if installed → PASS.
- [ ] **Step 5: Commit**

```bash
pre-commit run --files .github/workflows/deploy.yml docs/ci-cd.md docs/deployment.md tests/test_deploy_worker_flags.py
git commit -S -m "ci(deploy): deploy the lemely-worker service for cloud tasks" -- .github/workflows/deploy.yml docs/ci-cd.md docs/deployment.md tests/test_deploy_worker_flags.py
```

---

## Phase Q: quiz marking (start after T4)

### Task 7: quiz marking claim fence

**Files:**
- Create: `lemely/db/migrations/versions/00NN_quiz_marking_claim.py` (next free number; see "Migration numbers")
- Modify: `lemely/db/models/quizzes.py` (`QuizSubmission`, next to `marking_error` at about line 446)
- Modify: `lemely/db/quiz_marking_repo.py` (new `claim_marking`, beside `mark_submission` at line 173)
- Test: `tests/test_quiz_marking_claim.py`

**Interfaces:**
- Produces: `QuizSubmission.marking_claimed_at: datetime | None`;
  `QuizMarkingService.claim_marking(submission_id: uuid.UUID | str) -> bool`, which is `True` for exactly one caller per submission.

- [ ] **Step 1: Failing tests** (DB-backed, using the existing quiz fixtures in `tests/test_web_quiz.py` / `tests/conftest.py`):

```python
def test_only_the_first_claim_wins(quiz_marking_service, submitted_submission_id) -> None:
    assert quiz_marking_service.claim_marking(submitted_submission_id) is True
    assert quiz_marking_service.claim_marking(submitted_submission_id) is False


def test_a_marked_submission_cannot_be_claimed(quiz_marking_service, marked_submission_id) -> None:
    assert quiz_marking_service.claim_marking(marked_submission_id) is False


def test_an_in_progress_submission_cannot_be_claimed(quiz_marking_service, in_progress_submission_id) -> None:
    assert quiz_marking_service.claim_marking(in_progress_submission_id) is False
```

Build the three submission fixtures from the existing quiz test helpers. Do not invent new seeding.

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement**

Migration: `op.add_column("quiz_submissions", sa.Column("marking_claimed_at", sa.DateTime(timezone=True), nullable=True))`; downgrade drops it.
Model: `marking_claimed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)`.

```python
    def claim_marking(self, submission_id: uuid.UUID | str) -> bool:
        """Claim the one marking run this submission gets; ``True`` for exactly one caller.

        One conditional UPDATE, before any paid call. Cloud Tasks delivers at least once,
        and a second delivery (or a second submit racing the first) finds the claim taken.
        A run that dies after claiming leaves the submission ``submitted``, the same as a
        dead thread does today; recovery is out of scope for this change.
        """
        stmt = (
            sa.update(QuizSubmission)
            .where(
                QuizSubmission.id == _as_uuid(submission_id),
                QuizSubmission.status == QuizSubmissionStatus.submitted,
                QuizSubmission.marking_claimed_at.is_(None),
            )
            .values(marking_claimed_at=sa.func.now())
        )
        with self._sessionmaker.begin() as session:
            return int(getattr(session.execute(stmt), "rowcount", 0) or 0) == 1
```

- [ ] **Step 4: Run** `pytest tests/test_quiz_marking_claim.py -v` and the migration round-trip test the repo uses for new migrations (`pytest tests/test_migrations*.py -k quiz -v`) → PASS.
- [ ] **Step 5: Commit**

```bash
pre-commit run --files <the four files>
git commit -S -m "feat(quiz): claim a quiz submission before marking it" -- <the four files>
```

### Task 8: quiz marking via a task

**Files:**
- Modify: `lemely/web/routers/quiz.py` (`_trigger_marking_in_background` at 461–506 and its call at 913)
- Modify: `lemely/web/routers/internal_tasks.py` (add the handler)
- Modify: `tests/test_authz_matrix_complete.py` (`WORKER_EXPECTED` row `("POST", "/api/internal/tasks/quiz-marking"): PUBLIC`)
- Test: `tests/test_web_quiz_marking_task.py`

**Interfaces:**
- Consumes: `TaskSpec`, `get_task_enqueuer`, `register_inline_handler` (T3); `require_task_secret` router (T4); `claim_marking` (T7).
- Produces: `run_quiz_marking(submission_id: str, marking_service: QuizMarkingService) -> str` returning `"ran" | "skipped"`;
  task name `quiz-mark-{submission_id}`; route `POST /api/internal/tasks/quiz-marking` with body `{"submissionId": "<uuid>"}`.

- [ ] **Step 1: Failing tests**
  1. Submitting a quiz calls the enqueuer once with `TaskSpec(name=f"quiz-mark-{sid}", path="/api/internal/tasks/quiz-marking", payload={"submissionId": sid})` (override `get_task_enqueuer` with a recording fake).
  2. If the enqueuer raises `TaskEnqueueError`, submit still returns 200 with `submissionStatus="submitted"`, and the error is logged (`quiz_marking_enqueue_failed`).
  3. The handler, given a fake `QuizMarkingService` whose `claim_marking` returns `False`, answers 200 `{"outcome": "skipped"}` and never calls `mark_submission`.
  4. With `claim_marking` returning `True`, it calls `mark_submission` once and answers `{"outcome": "ran"}`. If `mark_submission` raises, it still answers 200 `{"outcome": "failed"}`.
- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.** Replace the thread body with:

```python
def run_quiz_marking(submission_id: str, marking_service: QuizMarkingService) -> str:
    token = current_run_id.set(f"quiz:{submission_id}")
    try:
        if not marking_service.claim_marking(submission_id):
            log.info("quiz_marking_skipped_already_claimed", submission_id=submission_id)
            return "skipped"
        marking_service.mark_submission(submission_id)
        return "ran"
    finally:
        current_run_id.reset(token)


def _enqueue_quiz_marking(enqueuer: TaskEnqueuer, submission_id: uuid.UUID) -> None:
    spec = TaskSpec(
        name=f"quiz-mark-{submission_id}",
        path=QUIZ_MARKING_TASK_PATH,
        payload={"submissionId": str(submission_id)},
    )
    try:
        enqueuer.enqueue(spec)
    except TaskEnqueueError:
        log.exception("quiz_marking_enqueue_failed", submission_id=str(submission_id))
```

Keep the existing `QuizMarkingError` / `Exception` logging from today's thread inside the
handler (wrap `run_quiz_marking`, map exceptions to `"failed"`). Register the inline handler at
module import: `register_inline_handler(QUIZ_MARKING_TASK_PATH, lambda p: run_quiz_marking(str(p["submissionId"]), get_quiz_marking_service()))`.
`QUIZ_MARKING_TASK_PATH = "/api/internal/tasks/quiz-marking"` lives in `internal_tasks.py`.
Add `enqueuer: Annotated[TaskEnqueuer, Depends(get_task_enqueuer)]` to `submit_student_quiz`.

- [ ] **Step 4: Run** `pytest tests/test_web_quiz_marking_task.py tests/test_web_quiz.py tests/test_authz_matrix_complete.py -v` → PASS.
- [ ] **Step 5: Commit**

```bash
pre-commit run --files lemely/web/routers/quiz.py lemely/web/routers/internal_tasks.py tests/test_web_quiz_marking_task.py tests/test_authz_matrix_complete.py
git commit -S -m "feat(quiz): mark quiz submissions on the cloud tasks worker" -- lemely/web/routers/quiz.py lemely/web/routers/internal_tasks.py tests/test_web_quiz_marking_task.py tests/test_authz_matrix_complete.py
```

---

## Phase M, PR 1: marking on the worker (blocked on L6 merging to develop)

Before starting: `git merge origin/develop` and confirm these exist:
`lemely/db/marking_progress_repo.py` (`claim_delivery`, `begin_attempt_statement`), `lemely/web/routers/marking.py`
(`GET /marking/{paper_id}/events`), `StudentUploadRepository.claim_run -> int | None`. Re-run
`graphify query "student_correct run body"` for current line numbers. The numbers below are from
`redesign/l06-upload` @ 5ade030f.

### Task 9: extract the student run body (pure refactor)

**Files:**
- Create: `lemely/web/services/marking_run.py`
- Modify: `lemely/web/routers/student.py` (`student_correct` at 1059, run body at about 1180–1500)
- Test: existing `tests/test_web_student*.py` correct-route tests (unchanged, must stay green); new `tests/test_marking_run.py`

**Interfaces:**
- Produces: `@dataclass(frozen=True) class StudentRunDeps` with exactly the dependencies `student_correct` takes today
  (`upload_repo`, `attempt_repo`, `gemini_client`, `settings`, `storage_backend`, `corpus`, `xp_service`,
  `notification_service`, `progress_repo`, and any others on the L6 signature), and
  `run_student_marking(upload_id: uuid.UUID, attempt: int, user_id: str, deps: StudentRunDeps) -> None`.
  It is everything after `claim_run` succeeds: the recorder, download, detect, scheme, extract,
  grade, persist, and terminal status. It never raises. It publishes bus events exactly as today.

- [ ] **Step 1:** Write `tests/test_marking_run.py::test_run_student_marking_writes_failed_status_when_scheme_missing`, using the existing fakes from the student correct tests. It calls `run_student_marking` directly with a claimed attempt and asserts the upload ends `failed` with the existing no-scheme message.
- [ ] **Step 2:** Run it and see it fail (ImportError).
- [ ] **Step 3:** Move the body. `student_correct` keeps `claim_run` and its refusal path, then calls `run_student_marking` inside the existing SSE worker thread. No behaviour change.
- [ ] **Step 4:** Run the new test plus every existing student-correct test file → all PASS.
- [ ] **Step 5:** Commit `refactor(marking): move the student run body into a service function`.

### Task 10: student task handler with the delivery fence

**Files:**
- Modify: `lemely/web/routers/internal_tasks.py`
- Modify: `tests/test_authz_matrix_complete.py` (`WORKER_EXPECTED` row `("POST", "/api/internal/tasks/marking/student"): PUBLIC`)
- Test: `tests/test_web_marking_task.py`

**Interfaces:**
- Consumes: `run_student_marking` (T9), `MarkingProgressRepository.claim_delivery(paper_id, *, attempt, delivery) -> bool` (L6).
- Produces: `POST /api/internal/tasks/marking/student` with body `{"uploadId": str, "attempt": int, "userId": str}`.
  `STUDENT_MARKING_TASK_PATH`.

PR 1 fence: call `claim_delivery(upload_id, attempt=attempt, delivery=0)`. Passing a constant 0
means only the first delivery claims (`delivery IS NULL`), and every later delivery, retry or
duplicate, is refused. So even a misconfigured queue cannot cause a second paid run. PR 2
switches to the real retry count once saved results make a takeover cheap.

- [ ] **Step 1: Failing tests**
  1. A first delivery claims and calls `run_student_marking` once, answering `{"outcome": "ran"}`.
  2. A second identical delivery answers `{"outcome": "skipped"}` and does not call it.
  3. A delivery with `X-CloudTasks-TaskRetryCount: 1` after a claimed first delivery is still `skipped` (the PR 1 rule).
  4. A delivery for an older attempt (row attempt is 3, task says 2) is `skipped`.
  5. `run_student_marking` raising still answers 200 `{"outcome": "failed"}`.
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3:** Implement the handler (`def`, not `async def`, so FastAPI runs it on a thread). Build `StudentRunDeps` from the same `Depends(...)` providers `student_correct` uses. Set `current_run_id` to `f"student:{upload_id}"` for the call, matching the scope the L6 recorder expects.
- [ ] **Step 4:** Run the tests and the authz matrix → PASS.
- [ ] **Step 5:** Commit `feat(marking): student marking task handler fenced by claim_delivery`.

### Task 11: `POST /student/correct` enqueues when `marking_via_tasks` is on

**Files:**
- Modify: `lemely/web/routers/student.py` (`student_correct`)
- Test: `tests/test_web_student_correct_tasks.py`

**Interfaces:**
- Produces: with `settings.tasks.marking_via_tasks` true, `POST /student/correct` answers
  **202** `application/json` `{"paperId": str, "attempt": int}` after `claim_run` and enqueue.
  Task name `mark-student-{upload_id}-{attempt}`. With the flag false, the route is unchanged (SSE).
  A refused claim answers 409 `{"detail": BEING_MARKED_MESSAGE}` when the flag is on.
  An enqueue failure marks the upload failed through the attempt-fenced `set_status` path with
  the message "Marking could not start. Try again." and answers 503.

- [ ] **Step 1: Failing tests** for the 202 body, the task name and payload (recording fake enqueuer),
  the 409 on a second concurrent POST, the 503 path and its fenced failure write, and the flag-off path still returning `text/event-stream`.
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3:** Implement the flag branch at the top of `student_correct`, after ownership and verified-email checks and before any thread or stream is created.
- [ ] **Step 4:** Run them plus the existing student-correct tests → PASS.
- [ ] **Step 5:** Commit `feat(marking): start student marking as a cloud task behind marking_via_tasks`.

### Task 12: teacher marking via a task

**Files:**
- Modify: `lemely/db/teacher_paper_repo.py` (`claim_run` at about line 325 on L6)
- Modify: `lemely/web/routers/teacher.py` (`_start_run_if_claimed` at 671, `_run_grading_job` at 520; callers in `/papers/upload` 885 and `/papers/{id}/regrade` 1041)
- Modify: `lemely/web/routers/internal_tasks.py`, `tests/test_authz_matrix_complete.py` (`("POST", "/api/internal/tasks/marking/teacher"): PUBLIC`)
- Test: `tests/test_teacher_paper_claim_attempt.py`, `tests/test_web_teacher_marking_task.py`

**Interfaces:**
- Produces: `TeacherPaperRepository.claim_run(paper_id) -> int | None`. It returns the new
  `marking_progress` attempt in the same transaction as the `processing` UPDATE, using
  `begin_attempt_statement(paper_id, owner_kind="teacher", stage=None)` exactly as
  `StudentUploadRepository.claim_run` does. Every caller that tested truthiness keeps working (`None` is refusal; attempts start at 1).
  Route `POST /api/internal/tasks/marking/teacher` with body `{"paperId": str, "attempt": int}`. Task name `mark-teacher-{paper_id}-{attempt}`.

- [ ] **Step 1: Failing tests**: the claim returns 1 then `None` on a race, and 2 after the run finishes and is re-claimed. The handler skips a duplicate or old-attempt delivery (same five cases as T10). With the flag on, `_start_run_if_claimed` enqueues instead of `_grading_pool.submit`. With it off, it submits to the pool as today.
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3:** Implement. The handler calls `claim_delivery(paper_id, attempt=attempt, delivery=0)` then `_run_grading_job(...)` (which already never raises). If the enqueue fails, call `repo.fail(paper_id, "Marking could not start. Try again.")`.
- [ ] **Step 4:** Run the new tests and the existing teacher upload/regrade tests → PASS.
- [ ] **Step 5:** Commit `feat(marking): run teacher marking on the cloud tasks worker`.

### Task 13: client follows the events stream

**Files:**
- Modify: `web/src/portals/student/screens/MarkingPaper.tsx` (`startRun`, about lines 53–90 on L6)
- Modify: `web/src/lib/api.ts` (`runCorrection`)
- Modify: `web/src/lib/hooks/useMarkingApi.ts` (`useMarkingProgress` already follows `/marking/{id}/events` through `followProgress`)
- Test: `web/src/portals/student/screens/MarkingPaper.test.tsx`, `web/src/lib/api.test.ts`

**Interfaces:**
- Consumes: T11's contract. 202 JSON means queued, `text/event-stream` means the legacy stream.
- Produces: `startCorrection(paperId): Promise<{ kind: "queued"; attempt: number } | { kind: "stream"; frames: AsyncIterable<Frame> }>`.

Behaviour: on `queued`, call `live.retry()` (restart the follower now the run is admitted, as
`whenAdmitted` does today) and let `useMarkingProgress` drive the board. When progress reports
`complete`, navigate to `/student/result/{paperId}` and let the result screen fetch
`/student/result` (no `assembleResult(frame)` state). On 409, show the existing being-marked
copy. On 503, show "Marking could not start. Try again." with the retry button. On `stream`,
keep today's loop unchanged, so the server flag alone switches behaviour and rolls back.

- [ ] **Step 1: Failing tests** (Vitest + MSW, as the existing tests do): a 202 makes the screen follow progress and navigate on complete; a 409 shows the being-marked message; an SSE response still drives today's path.
- [ ] **Step 2:** `cd web && npx vitest run src/portals/student/screens/MarkingPaper.test.tsx src/lib/api.test.ts` → FAIL.
- [ ] **Step 3:** Implement. Teacher screens already poll the row, so nothing changes there.
- [ ] **Step 4:** Re-run → PASS. Run `npm run lint` and `npm run typecheck` in `web/`, plus `npm run check:copy` if the copy gate covers the new string (check `ci.yml`).
- [ ] **Step 5:** Commit `feat(web): follow marking progress after a queued correction`.

### Task 14: rollout switch and runbook

**Files:**
- Modify: `docs/ci-cd.md` (Cloud Tasks section: rollout and rollback below)
- Modify: `.github/workflows/deploy.yml` only if T6 did not already map `MARKING_VIA_TASKS`

Rollout (staging, then production):
1. The user completes the manual steps and sets `TASKS_BACKEND=cloud`. Deploy. Quiz marking now runs on the worker. Check one quiz in staging.
2. Set `MARKING_VIA_TASKS=true` and deploy. Mark one student paper and one teacher paper in staging.
   Check `gcloud tasks queues describe`, the worker logs (`task_created`, then the handler outcome), and that the result appears.
3. Watch for a week: any "lost run" errors, 429s in the worker's request logs, and the billing report's Cloud Run line.
4. Repeat in production.

Rollback, fastest first:
- `MARKING_VIA_TASKS=false` and redeploy: student back to SSE, teacher back to the pool. Quiz stays on tasks.
- `TASKS_BACKEND=inline` and redeploy: everything back to in-process threads (today's behaviour).
- Revert the PR.

- [ ] **Step 1:** Write the doc section. **Step 2:** Commit `docs(ci): cloud tasks worker rollout and rollback`.

---

## Phase M, PR 2: save per-question work, then allow retries (blocked on PR 1)

### Task 15: `marking_results` table

**Files:**
- Create: `lemely/db/migrations/versions/00NN_marking_results.py`; `lemely/db/models/marking.py` (add `MarkingResult`); `lemely/db/marking_results_repo.py`
- Test: `tests/test_marking_results_repo.py`

Schema: `paper_id UUID`, `attempt INT`, `kind VARCHAR(16)` (`extraction` | `mark`),
`question_id VARCHAR(64)` (`''` for extraction), `payload JSONB NOT NULL`, `created_at`.
Primary key `(paper_id, attempt, kind, question_id)`. Add the table to `lemely/db/user_purge.py`'s
cascade list the same way #381 added its columns.

Repo: `save(paper_id, attempt, kind, question_id, payload) -> None`, using
`INSERT ... ON CONFLICT DO NOTHING` so the first writer wins; and
`load(paper_id, attempt) -> dict[tuple[str, str], dict]`.

- [ ] Failing tests: save then load round-trips; a second save for the same key keeps the first payload; another attempt's rows are invisible. Then implement, run, and commit `feat(marking): persist per-question marking results per attempt`.

### Task 16: reuse saved work on redelivery

**Files:**
- Modify: `lemely/web/services/grading.py` (`extract_answers`, `grade_paper`: accept an optional `saved: Mapping[(kind, qid), payload]` and an `on_saved(kind, qid, payload)` callback)
- Modify: `lemely/web/services/marking_run.py`, and teacher `_run_grading_job`
- Test: `tests/test_marking_resume.py`

- [ ] Failing tests: with a saved extraction, the extractor fake is not called. With 3 of 5 leaf marks saved, the grader fake is called for exactly the other 2. The final correction equals a fresh run's, given the same fakes.
- [ ] Implement, run, and commit `feat(marking): skip saved extraction and marks when a run is redelivered`.

### Task 17: allow retries

**Files:**
- Modify: `lemely/web/routers/internal_tasks.py` (pass `delivery=delivery_count(request)` to `claim_delivery` for student and teacher; quiz keeps first-claim-wins, since it has no saved results)
- Modify: `.github/tasks-queues.json` (`maxAttempts: 3`)
- Test: update T10 and T12 case 3. A retry with count 1 after a claimed count 0 now **claims** and resumes from saved results. A duplicate of count 1 is still skipped.

Commit `feat(marking): let cloud tasks retry a marking run that died`.

---

## Phase F: flashcard generation per deck (blocked on #381)

### Task 18: one task per deck instead of the minute scheduler

**Files:**
- Modify: `lemely/db/flashcard_repo.py` (`start_generation` about line 438 and `retry_generation` about line 638 on #381; `run_generation(deck_id)` at 484 already exists)
- Modify: `lemely/web/routers/flashcards.py` (`generate_deck` at 295 and `retry_generation` at 369 enqueue after commit; remove the `/api/internal/flashcards/generate` worker route at 97–107 and `_require_worker_secret`)
- Modify: `lemely/web/routers/internal_tasks.py` (handler `POST /api/internal/tasks/flashcards/generate` with body `{"deckId": str, "attemptId": str}`)
- Modify: `.github/scheduler-jobs.json` (delete the `flashcard-generation` entry; the reconcile deletes the managed job), `.github/workflows/deploy.yml` (drop `FLASHCARD_WORKER_SECRET` from both places), `lemely/runtime/config.py` (drop `flashcard_worker_secret`), `tests/test_authz_matrix_complete.py` (remove the old row, add the worker row)
- Test: `tests/test_web_flashcard_generation_task.py`

**Interfaces:**
- Task name `flashcards-{deck_id}-{generation_attempt_id}` (a retry mints a new `generation_attempt_id`, so it gets a new task).
- The handler calls `service.run_generation(deck_id)`. Its existing `SKIP LOCKED` claim with `generation_deadline_at IS NULL` is the fence: a second delivery finds nothing to claim and returns `{"outcome": "skipped"}`.

An enqueue failure leaves the deck queued. #381's stale rule (`generation_started_at + GENERATION_STALE_AFTER`) already reports it as failed with retry enabled, so no work is silently lost.

- [ ] Failing tests: generate enqueues exactly one task with that name. Retry enqueues one with the new attempt id. A duplicate delivery is skipped without a model call (fake generator call count 1). The old internal route is gone (404 on the backend app).
- [ ] Implement, run the touched tests plus the authz matrix, and commit `feat(flashcards): generate each deck on the cloud tasks worker`.

Cost effect: removes 43,200 scheduled requests a month and a Scheduler job. Generation starts within seconds instead of up to 60 s, and no longer passes through Cloudflare.

---

## Phase S (optional, needs user approval): notification sweeper

### Task 19: self-rescheduling sweep task

Only if the user accepts up to about $1/month past the free tier (about 2,976 wake-ups a month, mostly cold-start time; unconfirmed whether startup is billed).

**Files:** `lemely/web/routers/internal_tasks.py` (`POST /api/internal/tasks/sweep`), `lemely/web/app.py` (stop the in-process loop when `tasks.backend == "cloud"`), `.github/workflows/deploy.yml` (seed step), test `tests/test_web_sweep_task.py`.

Design: the handler runs `get_sweeper().sweep_once()` and then enqueues the next sweep
`sweep-{next_quarter_hour_utc:%Y%m%dT%H%M}` with `scheduleTime` set to that quarter hour (add an
optional `schedule_time` to `TaskSpec`). The name makes double seeding harmless. Each deploy seeds
the next one, so a broken chain heals on the next deploy. Every job is already idempotent
(migration 0018's dedupe keys). Quarter-hour ticks cover zones with :30 and :45 offsets.

- [ ] Failing tests: the handler sweeps once and enqueues exactly the next quarter-hour name; a second delivery of the same tick re-enqueues the same name (returns `False`) and sweeps harmlessly; the lifespan does not start the loop when `backend == "cloud"`.
- [ ] Implement, run, and commit `feat(tasks): run the notification sweep as a self-rescheduling task`.

---

## Self-review notes

- Every paid path claims first: quiz (`claim_marking`), student and teacher (`claim_run` admission, then `claim_delivery` with delivery 0 in PR 1), flashcards (`SKIP LOCKED` plus a deadline).
- Handlers answer 2xx on job failure, so Cloud Tasks retries only for deliveries that never reached the handler (429 or 5xx from Cloud Run). With `maxAttempts=1` such a delivery is dropped, and the existing 20-minute lost-run detection shows it. That is why queue concurrency is capped at the worker's capacity (3).
- The worker never sweeps notifications and never serves user routes' traffic (IAM-only).
- Local dev and tests use `backend="inline"`: no GCP needed.
