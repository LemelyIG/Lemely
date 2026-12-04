"""Create background jobs as Cloud Tasks HTTP tasks, or run them inline in dev.

A job is named (``TaskSpec.name``), so creating it twice is a no-op: Cloud Tasks refuses a
second task with a live or recently deleted name (up to 24 hours after deletion), and
:class:`InlineEnqueuer` remembers names for the life of the process. A name is a
duplicate-*enqueue* guard only. Delivery is at least once, so every handler still claims its
job in the database before any paid call.

Cloud Tasks calls the target service's ``run.app`` URL directly: the worker for marking, the
backend (its own queue) for flashcard decks. Cloudflare's request limit
does not apply, and Cloud Run IAM checks the OIDC token before the container sees the request.
The ``X-Cron-Secret`` header is the second check, made by the route itself.
"""

from __future__ import annotations

import contextvars
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, Literal, Protocol

import httpx
import structlog

from lemely.runtime.config import TasksSettings  # noqa: TC001 - used at runtime

if TYPE_CHECKING:
    from google.auth.credentials import Credentials

log = structlog.get_logger(__name__)

SECRET_HEADER: Final = "X-Cron-Secret"  # noqa: S105 - a header name
_NAME = re.compile(r"^[A-Za-z0-9_-]{1,500}$")
_API: Final = "https://cloudtasks.googleapis.com/v2"

Payload = Mapping[str, str | int]

#: Where a task runs. ``worker`` is the marking worker on its own queue; ``backend`` is the API
#: service on the flashcards queue, so deck generation never waits behind marking.
TaskTarget = Literal["worker", "backend"]


class TaskEnqueueError(RuntimeError):
    """The task could not be created (not a duplicate). The message never holds the secret."""


@dataclass(frozen=True, slots=True)
class TaskSpec:
    name: str
    path: str
    payload: Payload
    target: TaskTarget = "worker"
    #: Earliest delivery (timezone-aware); ``None`` means as soon as possible.
    schedule_time: datetime | None = None

    def __post_init__(self) -> None:  # noqa: D105 - validation hook
        if self.schedule_time is not None and self.schedule_time.tzinfo is None:
            raise ValueError("schedule_time must be timezone-aware")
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

    def __init__(self, max_names: int = 10_000) -> None:
        # Bounded (oldest name forgotten first): a long-lived process sees one name per
        # submission and deck, and a repeat is only ever sent within moments of the first.
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._max_names = max_names
        self._lock = threading.Lock()

    def enqueue(self, spec: TaskSpec) -> bool:
        with self._lock:
            handler = _inline_handlers.get(spec.path)
            if handler is None:
                raise TaskEnqueueError(f"no inline handler for {spec.path}")
            if spec.name in self._seen:
                self._seen.move_to_end(spec.name)
                return False
            self._seen[spec.name] = None
            while len(self._seen) > self._max_names:
                self._seen.popitem(last=False)
        ctx = contextvars.copy_context()

        def run() -> None:
            try:
                ctx.run(handler, spec.payload)
            except Exception:
                log.exception("inline_task_failed", task=spec.name)

        try:
            threading.Thread(target=run, name=f"task-{spec.name}", daemon=True).start()
        except Exception as exc:
            # No thread means no handler ran: free the name so a retry can still run it.
            with self._lock:
                self._seen.pop(spec.name, None)
            raise TaskEnqueueError(f"inline task could not start: {spec.name}") from exc
        return True


class _CredentialToken:
    """Application-default credentials, loaded once and refreshed only when invalid."""

    def __init__(self) -> None:
        self._credentials: Credentials | None = None
        self._lock = threading.Lock()

    def __call__(self) -> str:
        import google.auth
        import google.auth.transport.requests

        with self._lock:
            credentials = self._credentials
            if credentials is None:
                credentials, _ = google.auth.default(
                    scopes=["https://www.googleapis.com/auth/cloud-platform"]
                )
                self._credentials = credentials
            if not credentials.valid:
                credentials.refresh(  # type: ignore[no-untyped-call]
                    google.auth.transport.requests.Request()
                )
            return str(credentials.token)


def missing_cloud_settings(settings: TasksSettings) -> list[str]:
    """Names of the fields ``backend="cloud"`` needs that are not set (empty when complete)."""
    required = ["project", "worker_url", "invoker_service_account", "secret"]
    if settings.serve_task_routes:
        # This service books flashcard and sweep tasks to itself, so it must know its own URL.
        required.append("backend_url")
    return [n for n in required if not getattr(settings, n)]


class CloudTasksEnqueuer:
    """Creates HTTP tasks through the Cloud Tasks REST API as the runtime service account."""

    def __init__(
        self,
        settings: TasksSettings,
        *,
        token: Callable[[], str] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        missing = missing_cloud_settings(settings)
        if missing:
            raise ValueError(f"[tasks] backend=cloud needs: {', '.join(missing)}")
        self._s = settings
        self._token = token if token is not None else _CredentialToken()
        self._client = httpx.Client(transport=transport, timeout=3.0)

    def close(self) -> None:
        """Release the pooled HTTP connections."""
        self._client.close()

    def _route(self, spec: TaskSpec) -> tuple[str, str]:
        """The queue path and base URL a task goes to, by its target service."""
        s = self._s
        if spec.target == "backend":
            if not s.backend_url:
                raise TaskEnqueueError(f"tasks settings incomplete: backend_url ({spec.name})")
            queue, url = s.flashcards_queue, s.backend_url
        else:
            queue, url = s.queue, s.worker_url or ""
        return f"projects/{s.project}/locations/{s.location}/queues/{queue}", url.rstrip("/")

    def enqueue(self, spec: TaskSpec) -> bool:
        s = self._s
        if s.secret is None or s.worker_url is None:  # unreachable: checked in __init__
            raise TaskEnqueueError("tasks settings incomplete")
        queue_path, base = self._route(spec)
        task: dict[str, object] = {
            "name": f"{queue_path}/tasks/{spec.name}",
            "dispatchDeadline": f"{s.dispatch_deadline_seconds}s",
            "httpRequest": {
                "url": f"{base}{spec.path}",
                "httpMethod": "POST",
                "headers": {
                    "Content-Type": "application/json",
                    SECRET_HEADER: s.secret.get_secret_value(),
                },
                "body": _b64_json(spec.payload),
                "oidcToken": {
                    "serviceAccountEmail": s.invoker_service_account,
                    "audience": base,
                },
            },
        }
        if spec.schedule_time is not None:
            task["scheduleTime"] = spec.schedule_time.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        body = {"task": task}
        try:
            bearer = self._token()
            response = self._client.post(
                f"{_API}/{queue_path}/tasks",
                json=body,
                headers={"Authorization": f"Bearer {bearer}"},
            )
        except Exception as exc:
            # Message names only the task and exception type: never headers, token or secret.
            raise TaskEnqueueError(
                f"Cloud Tasks call failed for {spec.name}: {type(exc).__name__}"
            ) from exc
        if response.status_code == 409 and _error_status(response) == "ALREADY_EXISTS":
            log.info("task_already_exists", task=spec.name)
            return False
        if response.status_code >= 400:
            raise TaskEnqueueError(f"Cloud Tasks refused {spec.name}: HTTP {response.status_code}")
        log.info("task_created", task=spec.name, path=spec.path)
        return True


def _error_status(response: httpx.Response) -> str | None:
    """The Google API error ``status`` string, or None when the body is not that shape."""
    try:
        status = response.json()["error"]["status"]
    except (ValueError, KeyError, TypeError):
        return None
    return status if isinstance(status, str) else None


def _b64_json(payload: Payload) -> str:
    import base64
    import json

    return base64.b64encode(json.dumps(dict(payload)).encode()).decode()
