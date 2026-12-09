"""A deploy with ``TASKS_BACKEND`` unset must keep working exactly as before.

Static guards over the committed deploy config (``.github/*.json``, ``deploy.yml``), and the
legacy flashcard scheduler route, which stays until an environment runs ``TASKS_BACKEND=cloud``.
No database and no network.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from pydantic import SecretStr

from lemely.runtime.config import UsageSettings
from lemely.web.deps import get_flashcard_service, get_settings

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = (ROOT / ".github/workflows/deploy.yml").read_text()
JOBS = {j["id"]: j for j in json.loads((ROOT / ".github/scheduler-jobs.json").read_text())["jobs"]}
QUEUES = {
    q["id"]: q for q in json.loads((ROOT / ".github/tasks-queues.json").read_text())["queues"]
}
LEGACY_PATH = "/api/internal/flashcards/generate"


def test_the_flashcard_scheduler_job_is_kept() -> None:
    job = JOBS["flashcard-generation"]
    assert job["path"] == LEGACY_PATH
    assert job["secret"] == "FLASHCARD_WORKER_SECRET"
    assert job["schedule"] == "* * * * *"


def test_deploy_still_passes_the_flashcard_secret_to_the_service_and_the_reconcile() -> None:
    line = "LEMELY_FLASHCARD_WORKER_SECRET=${{ secrets.FLASHCARD_WORKER_SECRET }}"
    assert DEPLOY.count(line) == 1  # the backend only: the worker cannot serve that route
    reconcile = DEPLOY[DEPLOY.index("Reconcile Cloud Scheduler jobs") :]
    assert "FLASHCARD_WORKER_SECRET: ${{ secrets.FLASHCARD_WORKER_SECRET }}" in reconcile[:600]


def test_the_checklist_tells_an_operator_to_create_the_flashcard_secret() -> None:
    """The default (`inline`) deploy needs it; the reconcile skips a job with an empty secret."""
    docs = (ROOT / "docs/ci-cd.md").read_text()
    rows = [r for r in docs.splitlines() if r.startswith("| `FLASHCARD_WORKER_SECRET`")]
    assert len(rows) == 1
    assert "Env secret (staging + production)" in rows[0]
    assert "LEMELY_FLASHCARD_WORKER_SECRET" in rows[0]
    assert LEGACY_PATH in rows[0]


def test_the_docs_pair_pausing_the_sweep_healer_with_resuming_it() -> None:
    """The reconcile never changes a job's state, so a job paused by hand stays paused."""
    docs = (ROOT / "docs/ci-cd.md").read_text()
    assert "gcloud scheduler jobs pause lemely-<environment>-sweep-heal" in docs
    assert "gcloud scheduler jobs resume lemely-<environment>-sweep-heal" in docs


class _Service:
    def __init__(self) -> None:
        self.calls = 0

    def run_generation(self, deck_id: object = None) -> bool:
        self.calls += 1
        return True


def test_the_legacy_scheduler_route_needs_the_secret_and_an_oidc_token_and_runs_a_batch(
    worker_app_factory: Callable[..., TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    from google.oauth2 import id_token

    audience, invoker = "https://backend.run.app", "runtime@p.iam.gserviceaccount.com"
    client = worker_app_factory(worker=False, secret=None)
    service = _Service()
    client.app.dependency_overrides[get_flashcard_service] = lambda: service  # type: ignore[union-attr]
    client.app.dependency_overrides[get_settings] = lambda: SimpleNamespace(  # type: ignore[union-attr]
        flashcard_worker_secret=SecretStr("s3cret"),
        tasks=SimpleNamespace(backend_url=audience + "/", invoker_service_account=invoker),
        usage=UsageSettings(enforce=False),
    )
    monkeypatch.setattr(
        id_token,
        "verify_oauth2_token",
        lambda token, request, audience: {
            "iss": "accounts.google.com",
            "email": invoker,
            "email_verified": True,
        },
    )
    assert client.post(LEGACY_PATH).status_code == 403
    assert client.post(LEGACY_PATH, headers={"x-cron-secret": "wrong"}).status_code == 403
    # The secret alone is not enough.
    assert client.post(LEGACY_PATH, headers={"x-cron-secret": "s3cret"}).status_code == 403
    assert service.calls == 0
    ok = client.post(LEGACY_PATH, headers={"x-cron-secret": "s3cret", "authorization": "Bearer t"})
    assert ok.status_code == 200
    assert ok.json() == {"claimed": 4}


@pytest.mark.parametrize("queue", ["worker", "flashcards"])
def test_queues_retry_a_delivery_that_never_reached_its_claim(queue: str) -> None:
    """Every handler claims before any paid call, so a retry is a no-op skip, never a double."""
    assert QUEUES[queue]["maxAttempts"] >= 5


def test_a_scheduler_job_heals_the_sweep_chain_only_when_cloud_serves_it() -> None:
    job = JOBS["sweep-heal"]
    assert job["path"] == "/api/internal/tasks/sweep"
    assert job["secret"] == "TASKS_SECRET"
    reconcile = DEPLOY[DEPLOY.index("Reconcile Cloud Scheduler jobs") :]
    window = reconcile[:1200]
    assert "TASKS_SECRET: ${{ secrets.TASKS_SECRET }}" in window
    assert 'if [ "${{ vars.TASKS_BACKEND }}" != "cloud" ]; then' in window
    assert 'export TASKS_SECRET=""' in window


def test_the_sweep_seed_runs_the_healer_job_and_mints_nothing() -> None:
    """The Scheduler job already holds the secret and the identity: no impersonation grant."""
    start = DEPLOY.index("  seed-sweep:")
    seed = DEPLOY[start:]
    assert "gcloud scheduler jobs run" in seed and "sweep-heal" in seed
    assert "secrets." not in seed
    for gone in ("impersonate-service-account", "print-identity-token", "backend_audience"):
        assert gone not in seed
    # A missing grant is a warning (the hourly healer covers it); anything else is an error.
    assert "PERMISSION_DENIED" in seed and "::warning::" in seed and "exit 1" in seed
    outputs = DEPLOY[DEPLOY.index("  deploy-backend:") :]
    outputs = outputs[: outputs.index("    steps:")]
    assert "backend_audience:" not in outputs and "invoker_service_account:" not in outputs


def test_the_deploy_account_is_asked_for_no_impersonation_role() -> None:
    docs = (ROOT / "docs/ci-cd.md").read_text()
    setup = docs[docs.index("### Cloud Tasks worker") : docs.index("### IndexNow after")]
    commands = [c for c in setup.replace("\\\n", " ").splitlines() if "add-iam-policy" in c]
    assert commands
    for command in commands:
        if "serviceAccount:$DEPLOYER" in command:
            assert "iam.serviceAccount" not in command.split("--role=")[1]
    assert "cloudscheduler.jobs.run" in docs


def test_the_docs_cover_the_student_marking_switch_and_its_route_smoke() -> None:
    """The variable is off by default and its smoke step is named where the operator reads it."""
    docs = (ROOT / "docs/ci-cd.md").read_text()
    assert "`STUDENT_MARKING_VIA_TASKS`" in docs
    assert "Smoke the student marking worker route" in docs
    assert "STUDENT_MARKING_VIA_TASKS" in DEPLOY
    assert "Smoke the student marking worker route" in DEPLOY
