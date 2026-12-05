"""``scripts/scheduler_reconcile.py``: the Cloud Scheduler reconcile plan, apply and wiring.

No gcloud: actual state is plain dicts and commands go through a recording runner. The tests that
matter most are the ones that keep an unmanaged job alive; the ownership filter is the only
thing standing between a deploy and a stranger's job, so each is written to go red without it.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import yaml

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "scheduler_reconcile", ROOT / "scripts" / "scheduler_reconcile.py"
)
assert _spec is not None
assert _spec.loader is not None
rc = importlib.util.module_from_spec(_spec)
sys.modules["scheduler_reconcile"] = rc
_spec.loader.exec_module(rc)

HOST = "https://staging.lemelyig.com"
SECRETS = {"WAITLIST_DIGEST_SECRET": "digest-secret-value", "OTHER_SECRET": "other-secret-value"}


def desired(*ids: str, secret: str = "WAITLIST_DIGEST_SECRET") -> list[object]:
    return [
        rc.DesiredJob(
            id=i,
            schedule="0 7 * * *",
            time_zone="UTC",
            method="POST",
            path=f"/api/internal/{i}",
            secret=secret,
            description=f"job {i}",
        )
        for i in ids
    ]


def managed(env: str, job_id: str) -> dict[str, object]:
    return {
        "name": f"projects/p/locations/us-central1/jobs/lemely-{env}-{job_id}",
        "description": f"{rc.MARKER}; id={job_id}; whatever",
    }


def unmanaged(name: str, description: str = "made by hand") -> dict[str, object]:
    return {"name": f"projects/p/locations/us-central1/jobs/{name}", "description": description}


def make_plan(
    want: list[object], have: list[dict[str, object]], secrets: Mapping[str, str] = SECRETS
):
    return rc.plan(want, have, environment="staging", host=HOST, secrets=secrets)


def names(items: Sequence[object]) -> list[str]:
    return [getattr(i, "name", i) for i in items]  # type: ignore[misc]


# -- plan -------------------------------------------------------------------


def test_a_new_job_is_created_with_its_public_uri_and_the_marker() -> None:
    p = make_plan(desired("waitlist-digest"), [])

    assert names(p.create) == ["lemely-staging-waitlist-digest"]
    assert p.update == [] and p.delete == [] and p.skipped == [] and p.conflicts == []
    job = p.create[0]
    assert job.uri == "https://staging.lemelyig.com/api/internal/waitlist-digest"
    assert rc.MARKER in job.description
    assert SECRETS["WAITLIST_DIGEST_SECRET"] not in repr(job)  # the value never shows in a repr


def test_an_existing_managed_job_is_always_updated_so_a_rotated_secret_propagates() -> None:
    p = make_plan(desired("waitlist-digest"), [managed("staging", "waitlist-digest")])

    assert names(p.update) == ["lemely-staging-waitlist-digest"]
    assert p.create == [] and p.delete == []


def test_a_rename_creates_the_new_job_and_deletes_the_old_managed_one() -> None:
    p = make_plan(desired("digest-v2"), [managed("staging", "waitlist-digest")])

    assert names(p.create) == ["lemely-staging-digest-v2"]
    assert p.delete == ["lemely-staging-waitlist-digest"]


def test_a_job_removed_from_the_file_is_deleted() -> None:
    have = [managed("staging", "waitlist-digest"), managed("staging", "old-thing")]
    p = make_plan(desired("waitlist-digest"), have)

    assert p.delete == ["lemely-staging-old-thing"]
    assert names(p.update) == ["lemely-staging-waitlist-digest"]


def test_an_empty_secret_skips_the_job_and_never_deletes_or_touches_it() -> None:
    have = [managed("staging", "waitlist-digest")]
    for secrets in ({}, {"WAITLIST_DIGEST_SECRET": ""}, {"WAITLIST_DIGEST_SECRET": "   "}):
        p = make_plan(desired("waitlist-digest"), have, secrets)
        assert p.skipped == ["lemely-staging-waitlist-digest"]
        assert p.create == [] and p.update == [] and p.delete == []
    # Skipped and not yet existing: still just skipped.
    assert make_plan(desired("waitlist-digest"), [], {}).skipped == [
        "lemely-staging-waitlist-digest"
    ]


def test_an_empty_secret_on_one_job_does_not_stop_the_others() -> None:
    want = [*desired("a"), *desired("b", secret="OTHER_SECRET")]
    p = make_plan(want, [], {"OTHER_SECRET": "x"})
    assert names(p.create) == ["lemely-staging-b"]
    assert p.skipped == ["lemely-staging-a"]


@pytest.mark.parametrize(
    "survivor",
    [
        unmanaged("lemely-staging-handmade"),  # right prefix, no marker
        unmanaged("lemely-staging-handmade", description=""),
        {"name": "projects/p/locations/us-central1/jobs/lemely-staging-nodesc"},  # no description
        unmanaged("nightly-backup"),  # someone else's job
        unmanaged("nightly-backup", description=f"{rc.MARKER}; copied the marker"),  # wrong prefix
        managed("production", "waitlist-digest"),  # the other environment's job
        managed("production", "stray"),
    ],
    ids=[
        "no-marker",
        "empty-description",
        "no-description",
        "other-job",
        "marker-wrong-prefix",
        "other-env",
        "other-env-stray",
    ],
)
def test_jobs_this_deploy_does_not_own_are_never_deleted(survivor: dict[str, object]) -> None:
    p = make_plan(desired("waitlist-digest"), [survivor, managed("staging", "waitlist-digest")])

    assert p.delete == []
    assert str(survivor["name"]).rsplit("/", 1)[-1] not in names(p.update + p.create)


def test_an_unmanaged_job_with_a_desired_name_is_a_conflict_not_an_overwrite() -> None:
    p = make_plan(desired("waitlist-digest"), [unmanaged("lemely-staging-waitlist-digest")])

    assert p.conflicts == ["lemely-staging-waitlist-digest"]
    assert p.create == [] and p.update == [] and p.delete == []


def test_a_secret_that_would_break_gcloud_header_syntax_fails_loudly() -> None:
    for bad in ("a,b", "has space", 'quo"te'):
        p = make_plan(desired("x"), [], {"WAITLIST_DIGEST_SECRET": bad})
        assert p.create == [] and len(p.failed) == 1  # never written; apply raises on it
        with pytest.raises(rc.ReconcileError, match="WAITLIST_DIGEST_SECRET"):
            rc.apply(p, project="proj", location="us-central1", run=Runner(), log=print)


@pytest.mark.parametrize("bad", ["ok\n", "Bad", "x" * 42, "", "-lead", "a b", "a;b", "a/b"])
def test_the_plan_refuses_a_job_id_that_would_make_a_bad_scheduler_name(bad: str) -> None:
    # The plan is the last stop before the name reaches gcloud, and a job can be built without
    # going through the file loader, so the plan checks the id and the name again.
    with pytest.raises(rc.ReconcileError):
        make_plan(desired(bad), [])


def test_unknown_environment_is_refused() -> None:
    with pytest.raises(rc.ReconcileError):
        rc.plan([], [], environment="prod", host=HOST, secrets={})


# -- apply ------------------------------------------------------------------


class Runner:
    def __init__(self, fail_on: str | None = None, leak: str | None = None) -> None:
        self.commands: list[list[str]] = []
        self.fail_on = fail_on
        self.leak = leak

    def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        self.commands.append(list(command))
        if self.fail_on and self.fail_on in " ".join(command):
            return subprocess.CompletedProcess(command, 1, "", f"boom {self.leak or ''}")
        return subprocess.CompletedProcess(command, 0, "", "")


def test_apply_runs_creates_then_updates_then_deletes_with_the_right_flags() -> None:
    p = make_plan(
        desired("new", "kept"),
        [
            managed("staging", "kept"),
            managed("staging", "gone"),
            unmanaged("lemely-staging-handmade"),
        ],
    )
    run = Runner()
    logged: list[str] = []

    rc.apply(p, project="proj", location="us-central1", run=run, log=logged.append)

    verbs = [c[3] + " " + (c[4] if c[3] == "delete" else c[5]) for c in run.commands]
    assert verbs == [
        "create lemely-staging-new",
        "update lemely-staging-kept",
        "delete lemely-staging-gone",
    ]
    create, update, delete = run.commands
    assert "--headers=X-Cron-Secret=digest-secret-value" in create
    assert "--update-headers=X-Cron-Secret=digest-secret-value" in update  # rotation propagates
    assert "--uri=https://staging.lemelyig.com/api/internal/new" in create
    assert "--schedule=0 7 * * *" in create and "--time-zone=UTC" in create
    assert delete[:4] == ["gcloud", "scheduler", "jobs", "delete"]
    assert all("handmade" not in " ".join(c) for c in run.commands)
    assert all("digest-secret-value" not in line for line in logged)


def test_apply_warns_for_a_skipped_job_and_issues_no_command_for_it() -> None:
    p = make_plan(desired("waitlist-digest"), [managed("staging", "waitlist-digest")], {})
    run = Runner()
    logged: list[str] = []

    rc.apply(p, project="proj", location="us-central1", run=run, log=logged.append)

    assert run.commands == []
    assert any(
        line.startswith("::warning::") and "lemely-staging-waitlist-digest" in line
        for line in logged
    )


def test_any_gcloud_failure_raises_and_the_secret_is_redacted() -> None:
    p = make_plan(desired("a"), [])
    run = Runner(fail_on="create", leak="digest-secret-value")

    with pytest.raises(rc.ReconcileError) as caught:
        rc.apply(p, project="proj", location="us-central1", run=run, log=lambda _m: None)

    assert "digest-secret-value" not in str(caught.value)
    assert "boom ***" in str(caught.value)


def test_a_failed_create_stops_before_any_delete() -> None:
    p = make_plan(desired("new"), [managed("staging", "gone")])
    run = Runner(fail_on="create")
    with pytest.raises(rc.ReconcileError):
        rc.apply(p, project="proj", location="us-central1", run=run, log=lambda _m: None)
    assert all(c[3] != "delete" for c in run.commands)


def test_create_and_update_both_carry_the_retry_policy() -> None:
    p = make_plan(desired("new", "kept"), [managed("staging", "kept")])
    run = Runner()
    rc.apply(p, project="proj", location="us-central1", run=run, log=lambda _m: None)

    create, update = run.commands
    assert (create[3], update[3]) == ("create", "update")
    for command in (create, update):
        assert "--max-retry-attempts=3" in command
        assert "--min-backoff=6m" in command  # the first retry lands after the 5-minute lease
        assert "--max-backoff=30m" in command


def _update_command(job: object) -> list[str]:
    run = Runner()
    p = make_plan([job], [managed("staging", job.id)])  # type: ignore[attr-defined]
    rc.apply(p, project="proj", location="us-central1", run=run, log=lambda _m: None)
    (command,) = run.commands
    assert command[3] == "update"
    return command


def test_an_update_puts_back_the_default_deadline_once_the_file_drops_it() -> None:
    # gcloud has no flag that clears an attempt deadline, so a job whose attemptDeadline was
    # removed from the file is sent Scheduler's own default; otherwise the old one would stay.
    (job,) = desired("x")
    assert job.attempt_deadline is None  # type: ignore[attr-defined]

    assert "--attempt-deadline=180s" in _update_command(job)
    create = make_plan([job], [])
    run = Runner()
    rc.apply(create, project="proj", location="us-central1", run=run, log=lambda _m: None)
    assert not [f for f in run.commands[0] if f.startswith("--attempt-deadline")]


def test_an_update_to_no_retries_clears_the_backoff_the_job_had() -> None:
    (job,) = desired("x")
    no_retries = dataclasses.replace(job, max_retry_attempts=0)  # type: ignore[type-var]

    command = _update_command(no_retries)

    assert "--max-retry-attempts=0" in command
    assert "--clear-min-backoff" in command and "--clear-max-backoff" in command
    assert not [f for f in command if f.startswith(("--min-backoff", "--max-backoff"))]


@pytest.mark.parametrize("retries", [0, 3])
def test_a_managed_update_clears_any_retry_duration_set_by_hand(retries: int) -> None:
    # The file has no maxRetryDuration, so a value left on the job (set by hand or by an older
    # deploy) would silently cap the retries the file asks for. Every update clears it.
    (job,) = desired("x")
    with_retries = dataclasses.replace(job, max_retry_attempts=retries)  # type: ignore[type-var]

    assert "--clear-max-retry-duration" in _update_command(with_retries)
    run = Runner()
    rc.apply(make_plan([job], []), project="proj", location="us-central1", run=run, log=print)
    assert not [f for f in run.commands[0] if f.startswith("--clear-")]


def test_the_first_retry_waits_longer_than_the_digest_claim_lease() -> None:
    from lemely.db.waitlist_repo import PENDING_CLAIM_LEASE

    minutes = int(next(f for f in rc.RETRY_FLAGS if "min-backoff" in f).split("=")[1].rstrip("m"))
    assert minutes * 60 > PENDING_CLAIM_LEASE.total_seconds()


# -- main -------------------------------------------------------------------


def _jobs_file(tmp_path: Path) -> Path:
    path = tmp_path / "jobs.json"
    path.write_text(
        json.dumps(
            {
                "jobs": [
                    {
                        "id": "waitlist-digest",
                        "schedule": "0 7 * * *",
                        "path": "/api/x",
                        "secret": "WAITLIST_DIGEST_SECRET",
                    }
                ]
            }
        )
    )
    return path


def _list_runner(actual: list[dict[str, object]], fail_list: bool = False) -> Runner:
    class ListingRunner(Runner):
        def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
            if command[3] == "list":
                self.commands.append(list(command))
                if fail_list:
                    return subprocess.CompletedProcess(command, 1, "", "denied")
                return subprocess.CompletedProcess(command, 0, json.dumps(actual), "")
            return super().__call__(command)

    return ListingRunner()


ARGS = ["--environment", "staging", "--host", HOST, "--project", "proj"]


def test_main_reconciles_and_reads_secrets_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WAITLIST_DIGEST_SECRET", "from-env-secret")
    run = _list_runner([managed("staging", "stale")])

    code = rc.main([*ARGS, "--jobs-file", str(_jobs_file(tmp_path))], run=run)

    assert code == 0
    assert [c[3] for c in run.commands] == ["list", "create", "delete"]
    assert any("--headers=X-Cron-Secret=from-env-secret" in c for c in run.commands[1])


def test_main_dry_run_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WAITLIST_DIGEST_SECRET", "s")
    run = _list_runner([managed("staging", "stale")])
    assert rc.main([*ARGS, "--dry-run", "--jobs-file", str(_jobs_file(tmp_path))], run=run) == 0
    assert [c[3] for c in run.commands] == ["list"]


def test_main_fails_on_a_conflict_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WAITLIST_DIGEST_SECRET", "s")
    run = _list_runner([unmanaged("lemely-staging-waitlist-digest"), managed("staging", "stale")])

    assert rc.main([*ARGS, "--jobs-file", str(_jobs_file(tmp_path))], run=run) == 1

    assert [c[3] for c in run.commands] == ["list"]  # not even the stale managed job was deleted
    assert "::error::" in capsys.readouterr().out


def test_main_fails_when_listing_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WAITLIST_DIGEST_SECRET", "s")
    run = _list_runner([], fail_list=True)
    assert rc.main([*ARGS, "--jobs-file", str(_jobs_file(tmp_path))], run=run) == 1


def test_main_with_no_secret_warns_and_succeeds_without_deleting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("WAITLIST_DIGEST_SECRET", raising=False)
    run = _list_runner([managed("staging", "waitlist-digest")])

    assert rc.main([*ARGS, "--jobs-file", str(_jobs_file(tmp_path))], run=run) == 0

    assert [c[3] for c in run.commands] == ["list"]
    assert "::warning::" in capsys.readouterr().out


# -- the committed desired state and the workflow wiring --------------------

DEPLOY = (ROOT / ".github/workflows/deploy.yml").read_text(encoding="utf-8")


def test_the_committed_job_file_is_valid_and_starts_with_the_waitlist_digest() -> None:
    jobs = rc.load_desired(ROOT / ".github/scheduler-jobs.json")

    first = jobs[0]
    assert (first.id, first.schedule, first.time_zone, first.method) == (
        "waitlist-digest",
        "0 7 * * *",
        "UTC",
        "POST",
    )
    assert first.path == "/api/internal/waitlist/digest"
    assert first.secret == "WAITLIST_DIGEST_SECRET"
    assert len({j.id for j in jobs}) == len(jobs)


def test_the_committed_job_file_schedules_the_billing_sweep_every_minute() -> None:
    # Cloud Run runs at --min-instances=0, so the in-process sweep loop (60 s poll) sleeps
    # while idle; this job is what runs it. One minute is Scheduler's floor and the loop's
    # own interval. See docs/deployment.md.
    sweep = {j.id: j for j in rc.load_desired(ROOT / ".github/scheduler-jobs.json")}["sweep"]

    assert (sweep.schedule, sweep.time_zone, sweep.method) == ("* * * * *", "UTC", "POST")
    assert sweep.path == "/api/internal/jobs/sweep"
    assert sweep.secret == "SWEEP_JOBS_SECRET"


def test_the_sweep_secret_reaches_the_service_as_the_jobs_secret_setting() -> None:
    # The route reads settings.notifications.jobs_secret (LEMELY_NOTIFICATIONS__JOBS_SECRET).
    backend_env = _cloud_run_env()
    assert backend_env["LEMELY_NOTIFICATIONS__JOBS_SECRET"] == "${{ secrets.SWEEP_JOBS_SECRET }}"
    assert backend_env["LEMELY_WAITLIST__DIGEST_SECRET"] == "${{ secrets.WAITLIST_DIGEST_SECRET }}"


def test_worker_related_scheduler_jobs_use_the_backend_oidc_identity() -> None:
    jobs = rc.load_desired(ROOT / ".github/scheduler-jobs.json")
    plan = rc.plan(
        jobs,
        [],
        environment="staging",
        host="https://staging.lemelyig.com",
        oidc_origin="https://backend.run.app",
        oidc_service_account="runtime@p.iam.gserviceaccount.com",
        secrets={job.secret: SWEEP_SECRET for job in jobs},
    )
    for job in plan.create:
        flags = rc._command("create", job, "p", "us-central1")
        if not job.job.oidc:  # waitlist-digest, sweep, automations-tick: secret-guarded
            assert job.uri.startswith("https://staging.lemelyig.com/")
            assert all(not flag.startswith("--oidc-") for flag in flags)
        else:
            assert job.uri == "https://backend.run.app" + job.job.path
            assert "--oidc-token-audience=https://backend.run.app" in flags
            assert "--oidc-service-account-email=runtime@p.iam.gserviceaccount.com" in flags
    assert {job.job.id for job in plan.create} >= {"flashcard-generation", "sweep-heal"}


@pytest.mark.parametrize(
    ("origin", "account"),
    [(None, "runtime@p.iam.gserviceaccount.com"), ("https://backend.run.app", None), (None, None)],
)
def test_an_oidc_job_without_its_identity_is_skipped_never_created_unauthenticated(
    origin: str | None, account: str | None
) -> None:
    jobs = rc.load_desired(ROOT / ".github/scheduler-jobs.json")
    plan = rc.plan(
        jobs,
        [],
        environment="staging",
        host="https://staging.lemelyig.com",
        oidc_origin=origin,
        oidc_service_account=account,
        secrets={job.secret: SWEEP_SECRET for job in jobs},
    )
    assert [job.job.id for job in plan.create] == ["waitlist-digest", "sweep", "automations-tick"]
    assert sorted(plan.skipped) == [
        "lemely-staging-flashcard-generation",
        "lemely-staging-sweep-heal",
    ]


def test_an_oidc_audience_has_no_trailing_slash() -> None:
    jobs = [job for job in rc.load_desired(ROOT / ".github/scheduler-jobs.json") if job.oidc]
    plan = rc.plan(
        jobs,
        [],
        environment="staging",
        host="https://staging.lemelyig.com",
        oidc_origin="https://backend.run.app/",
        oidc_service_account="runtime@p.iam.gserviceaccount.com",
        secrets={job.secret: "test-secret" for job in jobs},
    )
    flags = rc._command("update", plan.create[0], "p", "us-central1")
    assert "--oidc-token-audience=https://backend.run.app" in flags


def _full_reconcile_start() -> int:
    """Where the full reconcile runs the script (the identity step runs it earlier)."""
    step = DEPLOY.index("- name: Reconcile Cloud Scheduler jobs")
    return DEPLOY.index("python3 scripts/scheduler_reconcile.py", step)


def test_the_deploy_hands_the_reconcile_the_backend_identity() -> None:
    start = _full_reconcile_start()
    step = DEPLOY[start : start + 1400]
    assert '--oidc-origin "' in step and '--oidc-service-account "' in step
    # The service must know its own URL whatever the queue backend is: the legacy scheduler
    # route verifies the token's audience against it.
    line = next(x for x in DEPLOY.splitlines() if "LEMELY_TASKS__BACKEND_URL=" in x)
    assert "TASKS_BACKEND" not in line


def test_every_job_secret_is_mapped_into_the_reconcile_step_of_deploy_yml() -> None:
    start = _full_reconcile_start()
    step = DEPLOY[DEPLOY.rindex("      - name:", 0, start) : start]
    for job in rc.load_desired(ROOT / ".github/scheduler-jobs.json"):
        assert f"{job.secret}: ${{{{ secrets.{job.secret} }}}}" in step, job.secret


def test_the_reconcile_step_targets_the_resolved_backend_url_after_the_serving_check() -> None:
    """A3: the host is the canonical Cloud Run URL, resolved (and checked) earlier in the job."""
    start = _full_reconcile_start()
    assert DEPLOY.index("Verify the serving revision runs this commit") < start
    resolve = DEPLOY.index("- name: Resolve the canonical backend URL\n        id: backend-url")
    assert DEPLOY.index("  deploy-backend:") < resolve < start
    step = DEPLOY[start : start + 600]
    assert '--host "${{ steps.backend-url.outputs.url }}"' in step
    assert "lemelyig.com" not in step.split("--project", 1)[0]
    assert "--environment" in step and "resolve-env.outputs.environment" in step


def _backend_url_step() -> str:
    start = DEPLOY.index("- name: Resolve the canonical backend URL\n        id: backend-url")
    end = DEPLOY.index("      - name:", start + 10)
    body = DEPLOY[DEPLOY.index("run: |", start, end) + len("run: |") : end]
    return "\n".join(line.removeprefix("          ") for line in body.splitlines())


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://lemely-backend-staging-123.us-central1.run.app", True),
        ("", False),
        ("https://debug238---lemely-backend-staging-abc.a.run.app", False),
    ],
    ids=["canonical", "empty", "tag"],
)
def test_the_host_handed_to_the_reconcile_is_never_empty_or_a_tag_url(
    tmp_path: Path, url: str, ok: bool
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gcloud = bin_dir / "gcloud"
    gcloud.write_text('#!/bin/sh\nprintf "%s\\n" "$FAKE_URL"\n', encoding="utf-8")
    gcloud.chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(
        _backend_url_step().replace("${{ needs.resolve-env.outputs.environment }}", "staging"),
        encoding="utf-8",
    )
    output = tmp_path / "out"
    output.write_text("", encoding="utf-8")
    proc = subprocess.run(  # noqa: S603 - fixed argv: bash and this repo's workflow step
        ["/bin/bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "FAKE_URL": url, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert (proc.returncode == 0) is ok, proc.stdout + proc.stderr
    assert output.read_text(encoding="utf-8") == (f"url={url}\n" if ok else "")


@pytest.mark.parametrize("host", ["", "http://backend.run.app", "https://t---svc.a.run.app"])
def test_main_refuses_an_unusable_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    calls: list[Sequence[str]] = []
    args = ["--environment", "staging", "--host", host, "--project", "proj"]
    rc_code = rc.main([*args, "--jobs-file", str(_jobs_file(tmp_path))], run=_recording(calls))
    assert rc_code == 1
    assert calls == []


@pytest.mark.parametrize(
    "host",
    [
        "https://",
        "https://lemely-backend-staging-abc.a.run.app/",
        "https://lemely-backend-staging-abc.a.run.app/api",
        "https://lemely-backend-staging-abc.a.run.app?x=1",
        "https://lemely-backend-staging-abc.a.run.app#x",
        "https://evil.example@lemely-backend-staging-abc.a.run.app",
        "https://user:pw@lemely-backend-staging-abc.a.run.app",
        "https://lemely-backend-staging-abc.a.run.app:8443",
        "https://lemely-backend-staging-abc.a.run.app:443",
        "https://evil.example\\@lemely-backend-staging-abc.a.run.app",
        "https://lemely backend.a.run.app",
        "HTTPS://lemely-backend-staging-abc.a.run.app",
        " https://lemely-backend-staging-abc.a.run.app",
        "https://pr-1---lemely-backend-staging-abc.a.run.app",
    ],
)
def test_check_host_accepts_only_a_bare_https_origin(host: str) -> None:
    with pytest.raises(rc.ReconcileError):
        rc.check_host(host)


def test_check_host_returns_the_origin() -> None:
    url = "https://lemely-backend-staging-abc-ew.a.run.app"
    assert rc.check_host(url) == url


def _recording(
    calls: list[Sequence[str]],
) -> Callable[[Sequence[str]], subprocess.CompletedProcess[str]]:
    def run(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "[]", "")

    return run


# -- per-environment jobs (A2) ---------------------------------------------------


def test_staging_only_job_is_absent_in_production_and_deleted_if_present() -> None:
    jobs = [*desired("waitlist-digest"), *desired("automations-tick", secret="OTHER_SECRET")]
    jobs[1] = rc.DesiredJob(**{**_fields(jobs[1]), "environments": ("staging",)})
    production = rc.plan(
        jobs,
        [managed("production", "automations-tick"), managed("production", "waitlist-digest")],
        environment="production",
        host=HOST,
        secrets=SECRETS,
    )
    assert names(production.update) == ["lemely-production-waitlist-digest"]
    assert production.create == [] and production.skipped == []
    assert production.delete == ["lemely-production-automations-tick"]
    fresh = rc.plan(jobs, [], environment="production", host=HOST, secrets=SECRETS)
    assert names(fresh.create) == ["lemely-production-waitlist-digest"]
    staging = rc.plan(jobs, [], environment="staging", host=HOST, secrets=SECRETS)
    assert names(staging.create) == [
        "lemely-staging-waitlist-digest",
        "lemely-staging-automations-tick",
    ]


def test_a_staging_only_job_never_deletes_an_unmanaged_production_namesake() -> None:
    jobs = [
        rc.DesiredJob(**{**_fields(desired("automations-tick")[0]), "environments": ("staging",)})
    ]
    hand_made = unmanaged("lemely-production-automations-tick")
    p = rc.plan(jobs, [hand_made], environment="production", host=HOST, secrets=SECRETS)
    assert p.delete == [] and p.conflicts == [] and p.create == []


def test_existing_jobs_keep_both_environments(tmp_path: Path) -> None:
    for job in rc.load_desired(ROOT / ".github/scheduler-jobs.json"):
        expected = ("staging",) if job.id == "automations-tick" else rc.ENVIRONMENTS
        assert job.environments == expected, job.id
    path = tmp_path / "jobs.json"
    path.write_text(
        json.dumps({"jobs": [{"id": "a", "schedule": "* * * * *", "path": "/a", "secret": "S"}]})
    )
    assert rc.load_desired(path)[0].environments == ("staging", "production")


@pytest.mark.parametrize(
    "environments", [["prod"], [], "staging", ["staging", "staging"], [1], None]
)
def test_unknown_or_malformed_environments_are_refused(
    tmp_path: Path, environments: object
) -> None:
    path = tmp_path / "jobs.json"
    job = {"id": "a", "schedule": "* * * * *", "path": "/a", "secret": "S"}
    path.write_text(json.dumps({"jobs": [{**job, "environments": environments}]}))
    with pytest.raises(rc.ReconcileError):
        rc.load_desired(path)


def test_the_committed_automations_tick_entry() -> None:
    raw = json.loads((ROOT / ".github/scheduler-jobs.json").read_text(encoding="utf-8"))
    entry = next(j for j in raw["jobs"] if j["id"] == "automations-tick")
    assert {k: v for k, v in entry.items() if k != "description"} == {
        "id": "automations-tick",
        "schedule": "* * * * *",
        "timeZone": "UTC",
        "method": "POST",
        "path": "/api/internal/automations/tick",
        "secret": "AUTOMATION_SECRET",
        "environments": ["staging"],
    }


def _fields(job: object) -> dict[str, object]:
    return {name: getattr(job, name) for name in rc.DesiredJob.__dataclass_fields__}


# -- the automation secret in the deploy (A2) ------------------------------------

_STAGING_ONLY_SECRET = (
    "${{ needs.resolve-env.outputs.environment == 'staging' && secrets.AUTOMATION_SECRET || '' }}"
)


def _render_staging_only(expression: str, environment: str, secret: str) -> str:
    """GitHub's ``a && b || c`` for this one shape: ``b`` when ``a`` holds and ``b`` is truthy."""
    assert expression == _STAGING_ONLY_SECRET
    return secret if environment == "staging" and secret else ""


def test_production_renders_a_blank_automation_secret() -> None:
    lines = [x.strip() for x in DEPLOY.splitlines() if "LEMELY_AUTOMATION__SECRET=" in x]
    assert len(lines) == 1, "set on the backend service only (not the worker)"
    expression = lines[0].split("=", 1)[1]
    assert _render_staging_only(expression, "production", "s3cret") == ""
    assert _render_staging_only(expression, "staging", "s3cret") == "s3cret"
    backend = DEPLOY[DEPLOY.index("      - id: deploy\n") :]
    assert backend.index("LEMELY_AUTOMATION__SECRET=") < backend.index("\n      - name:")


def test_validation_rejects_bad_job_files(tmp_path: Path) -> None:
    def load(job: dict[str, object]) -> None:
        path = tmp_path / "bad.json"
        path.write_text(json.dumps({"jobs": [job]}))
        rc.load_desired(path)

    base: dict[str, object] = {
        "id": "ok",
        "schedule": "* * * * *",
        "path": "/x",
        "secret": "SOME_SECRET",
    }
    load(base)
    patches: list[dict[str, object]] = [
        {"id": "Bad_Id"},
        {"path": "no-slash"},
        {"secret": "lower"},
        {"method": "FETCH"},
        # A trailing newline passes a ``$``-anchored ``match``; every check must be a full match.
        {"id": "ok\n"},
        {"secret": "SOME_SECRET\n"},
        {"attemptDeadline": "90s\n"},
        {"id": "x" * 42},
    ]
    for patch in patches:
        with pytest.raises(rc.ReconcileError):
            load({**base, **patch})
    path = tmp_path / "dup.json"
    path.write_text(json.dumps({"jobs": [base, base]}))
    with pytest.raises(rc.ReconcileError):
        rc.load_desired(path)


# -- per-job delivery policy and required secrets (review round 2) ------------

COMMITTED = ROOT / ".github/scheduler-jobs.json"
SWEEP_SECRET = "sweep-secret-" + "x" * 40
BOTH = {"WAITLIST_DIGEST_SECRET": "digest-secret-value", "SWEEP_JOBS_SECRET": SWEEP_SECRET}


def _committed_commands(*, existing: bool) -> dict[str, list[str]]:
    jobs = rc.load_desired(COMMITTED)
    have = [managed("staging", j.id) for j in jobs] if existing else []
    run = Runner()
    rc.apply(
        make_plan(jobs, have, BOTH),  # type: ignore[arg-type]
        project="proj",
        location="us-central1",
        run=run,
        log=lambda _m: None,
    )
    return {c[5]: c for c in run.commands}


@pytest.mark.parametrize("existing", [False, True], ids=["create", "update"])
def test_the_sweep_job_gets_no_retries_and_an_explicit_attempt_deadline(existing: bool) -> None:
    # A retry of a pass that overran would land while the first still holds the lock, and
    # Scheduler skips later runs while an execution is outstanding. The deadline sits under
    # Cloud Run's 300 s request timeout and above the pass budget.
    command = _committed_commands(existing=existing)["lemely-staging-sweep"]

    assert "--max-retry-attempts=0" in command
    assert "--attempt-deadline=90s" in command
    assert not [f for f in command if f.startswith(("--min-backoff", "--max-backoff"))]


@pytest.mark.parametrize("existing", [False, True], ids=["create", "update"])
def test_the_digest_keeps_its_retry_policy_exactly(existing: bool) -> None:
    command = _committed_commands(existing=existing)["lemely-staging-waitlist-digest"]

    flags = [f for f in command if f.startswith(("--max-", "--min-", "--attempt", "--clear-"))]
    # The digest sets no deadline: an update sends Scheduler's default, which it already has.
    reset = ["--clear-max-retry-duration", "--attempt-deadline=180s"] if existing else []
    assert flags == ["--max-retry-attempts=3", "--min-backoff=6m", "--max-backoff=30m", *reset]
    assert tuple(flags[:3]) == rc.RETRY_FLAGS


def test_the_sweep_pass_budget_fits_inside_the_attempt_deadline() -> None:
    from lemely.runtime.config import NotificationsSettings

    sweep = {j.id: j for j in rc.load_desired(COMMITTED)}["sweep"]
    deadline = int(sweep.attempt_deadline.rstrip("s"))  # type: ignore[union-attr]
    budget = NotificationsSettings().sweep_pass_budget_seconds
    # Headroom for the cold start, the proxy, and the one job that is mid-flight at the budget,
    # and a deadline short enough that a stuck pass is reported well inside the minute after next.
    assert budget + 30 <= deadline <= 100


def test_the_committed_sweep_job_is_required_and_the_digest_is_not() -> None:
    jobs = {j.id: j for j in rc.load_desired(COMMITTED)}
    assert jobs["sweep"].required is True
    assert jobs["waitlist-digest"].required is False


def test_a_missing_secret_for_a_required_job_is_an_error_not_a_warning() -> None:
    jobs = rc.load_desired(COMMITTED)

    with pytest.raises(rc.ReconcileError, match="SWEEP_JOBS_SECRET"):
        make_plan(jobs, [], {"WAITLIST_DIGEST_SECRET": "d"})  # type: ignore[arg-type]
    with pytest.raises(rc.ReconcileError, match="SWEEP_JOBS_SECRET"):
        make_plan(jobs, [], {**BOTH, "SWEEP_JOBS_SECRET": "   "})  # type: ignore[arg-type]
    # The digest stays optional: it is still skipped with a warning.
    only_digest = make_plan(jobs[:1], [], {})  # type: ignore[arg-type]
    assert only_digest.skipped == ["lemely-staging-waitlist-digest"]


def test_main_exits_nonzero_when_the_required_secret_is_missing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WAITLIST_DIGEST_SECRET", "d")
    monkeypatch.delenv("SWEEP_JOBS_SECRET", raising=False)
    run = _list_runner([])

    assert rc.main([*ARGS, "--jobs-file", str(COMMITTED)], run=run) == 1

    assert "::error::" in capsys.readouterr().out
    assert [c[3] for c in run.commands] == ["list"]  # nothing was created


# -- the preflight that runs before the traffic switch ------------------------


def _preflight(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], **env: str | None
) -> tuple[int, str]:
    for name in ("SWEEP_JOBS_SECRET", "SWEEP_JOBS_SECRET_PREVIOUS", "AUTOMATION_SECRET"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        if value is not None:
            monkeypatch.setenv(name, value)
    code = rc.main(["--preflight", "--jobs-file", str(COMMITTED)])
    return code, capsys.readouterr().out


def test_the_preflight_passes_with_a_well_formed_secret(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _out = _preflight(monkeypatch, capsys, SWEEP_JOBS_SECRET=SWEEP_SECRET)
    assert code == 0


def test_the_preflight_fails_when_the_secret_is_missing_or_blank(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for value in (None, "", "   "):
        code, out = _preflight(monkeypatch, capsys, SWEEP_JOBS_SECRET=value)
        assert code == 1, value
        assert "::error::" in out and "SWEEP_JOBS_SECRET" in out


@pytest.mark.parametrize(
    "bad",
    [
        "short-but-fine-chars",  # under 32 characters
        "x" * 31,
        "has a space " + "x" * 40,
        "x" * 40 + "\n",  # a stray trailing newline from a pasted secret
        "x" * 40 + ",comma",  # breaks gcloud's --headers syntax
        "x" * 40 + "é",  # not printable ASCII
        "x" * 40 + "\t",
    ],
)
def test_the_preflight_fails_on_a_malformed_secret_and_never_prints_it(
    bad: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = _preflight(monkeypatch, capsys, SWEEP_JOBS_SECRET=bad)

    assert code == 1
    assert "::error::" in out
    assert bad.strip() not in out or not bad.strip()
    assert "x" * 10 not in out


def test_the_preflight_checks_the_previous_secret_when_one_is_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    old = "old-secret-" + "y" * 40
    ok, _ = _preflight(
        monkeypatch, capsys, SWEEP_JOBS_SECRET=SWEEP_SECRET, SWEEP_JOBS_SECRET_PREVIOUS=old
    )
    blank, _ = _preflight(
        monkeypatch, capsys, SWEEP_JOBS_SECRET=SWEEP_SECRET, SWEEP_JOBS_SECRET_PREVIOUS=""
    )
    bad, out = _preflight(
        monkeypatch, capsys, SWEEP_JOBS_SECRET=SWEEP_SECRET, SWEEP_JOBS_SECRET_PREVIOUS="a b"
    )
    same, _ = _preflight(
        monkeypatch, capsys, SWEEP_JOBS_SECRET=SWEEP_SECRET, SWEEP_JOBS_SECRET_PREVIOUS=SWEEP_SECRET
    )

    assert (ok, blank) == (0, 0)  # optional: unset or blank means no rotation in progress
    assert bad == 1 and "SWEEP_JOBS_SECRET_PREVIOUS" in out
    assert same == 1  # a "previous" equal to the current one means the rotation was not staged


@pytest.mark.parametrize("value", [" ", "\n", "  \t ", "old-secret\n"])
def test_a_previous_secret_of_whitespace_is_set_and_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    # A whitespace-only PREVIOUS is not "unset": deploy.yml forwards it to the service as it is.
    # Only an empty value means no rotation is in progress.
    code, out = _preflight(
        monkeypatch, capsys, SWEEP_JOBS_SECRET=SWEEP_SECRET, SWEEP_JOBS_SECRET_PREVIOUS=value
    )

    assert code == 1 and "SWEEP_JOBS_SECRET_PREVIOUS" in out
    assert value.strip() == "" or value.strip() not in out


def test_the_plan_holds_a_required_secret_to_the_minimum_length() -> None:
    # The plan is the last check before the value is written into the Scheduler job, so it
    # enforces what the preflight enforces, even when the preflight was skipped.
    jobs = rc.load_desired(COMMITTED)
    short = "s" * (rc.REQUIRED_SECRET_MIN_LENGTH - 1)

    with pytest.raises(rc.ReconcileError, match="SWEEP_JOBS_SECRET") as caught:
        make_plan(jobs, [], {**BOTH, "SWEEP_JOBS_SECRET": short})  # type: ignore[arg-type]
    assert short not in str(caught.value)
    with pytest.raises(rc.ReconcileError, match="SWEEP_JOBS_SECRET"):
        make_plan(jobs, [], {**BOTH, "SWEEP_JOBS_SECRET": f" {SWEEP_SECRET}\n"})  # type: ignore[arg-type]
    exact = "s" * rc.REQUIRED_SECRET_MIN_LENGTH
    assert make_plan(jobs, [], {**BOTH, "SWEEP_JOBS_SECRET": exact}).create  # type: ignore[arg-type]


def _workflow_jobs() -> dict[str, dict[str, object]]:
    return yaml.safe_load(DEPLOY)["jobs"]


def _needs(job: Mapping[str, object]) -> set[str]:
    needs = job.get("needs", [])
    return {needs} if isinstance(needs, str) else set(needs)  # type: ignore[arg-type]


def test_the_preflight_runs_in_the_migrate_job_before_any_migration() -> None:
    # A bad sweep secret must stop the deploy before the schema moves and before any job that
    # ships code: a failed migrate job skips deploy-backend, edge-secret and deploy-frontend.
    jobs = _workflow_jobs()
    steps = jobs["migrate"]["steps"]
    runs = [str(step.get("run", "")) for step in steps]  # type: ignore[union-attr]
    preflight = next(i for i, run in enumerate(runs) if "scheduler_reconcile.py --preflight" in run)
    migration = next(i for i, run in enumerate(runs) if "alembic upgrade head" in run)

    every_run = [
        str(step.get("run", ""))  # type: ignore[union-attr]
        for job in jobs.values()
        for step in job.get("steps", [])  # type: ignore[union-attr]
    ]
    assert preflight < migration
    assert sum("--preflight" in run for run in every_run) == 1  # once, here, not in deploy-backend
    for shipping in ("deploy-backend", "edge-secret", "deploy-frontend"):
        assert "migrate" in _needs(jobs[shipping]), shipping


def test_the_preflight_step_maps_the_secrets_and_prints_no_value() -> None:
    start = DEPLOY.index("scheduler_reconcile.py --preflight")
    step = DEPLOY[DEPLOY.rindex("      - name:", 0, start) : DEPLOY.index("\n\n", start)]

    assert DEPLOY.index("scheduler_reconcile.py --preflight") < DEPLOY.index("      - id: deploy")
    assert "SWEEP_JOBS_SECRET: ${{ secrets.SWEEP_JOBS_SECRET }}" in step
    assert "SWEEP_JOBS_SECRET_PREVIOUS: ${{ secrets.SWEEP_JOBS_SECRET_PREVIOUS }}" in step
    assert "echo" not in step.replace("::error", "")  # nothing in the step prints a value


def _cloud_run_env() -> dict[str, str]:
    steps = _workflow_jobs()["deploy-backend"]["steps"]
    deploy = next(step for step in steps if step.get("id") == "deploy")  # type: ignore[union-attr]
    lines = deploy["with"]["env_vars"].splitlines()  # type: ignore[index]
    return dict(line.split("=", 1) for line in lines if line)


def _sweep_job(**overrides: object) -> dict[str, object]:
    """The staging sweep job as ``gcloud scheduler jobs list --format=json`` reports it."""
    job: dict[str, object] = {
        **managed("staging", "sweep"),
        "state": "ENABLED",
        "httpTarget": {
            "uri": f"{HOST}/api/internal/jobs/sweep",
            "httpMethod": "POST",
            "headers": {"X-Cron-Secret": "an-older-secret-from-before-a-rotation"},
        },
    }
    job.update(overrides)
    return job


def _driver_ready(actual: list[dict[str, object]]) -> bool:
    return rc.sweep_driver_ready(
        rc.load_desired(COMMITTED), actual, environment="staging", host=HOST
    )


def test_the_loop_is_switched_off_only_once_a_working_sweep_job_exists() -> None:
    assert _driver_ready([_sweep_job()]) is True
    # A rotation changes only the job's header, which the check does not look at, so a
    # rotation never turns the loop back on.
    assert _driver_ready([_sweep_job(httpTarget={"uri": f"{HOST}/api/internal/jobs/sweep"})])


@pytest.mark.parametrize(
    "actual",
    [
        pytest.param([], id="first-cutover-no-job"),
        pytest.param([managed("staging", "waitlist-digest")], id="other-jobs-only"),
        pytest.param([_sweep_job(state="PAUSED")], id="paused"),
        pytest.param([_sweep_job(description="made by hand")], id="no-marker"),
        pytest.param(
            [_sweep_job(httpTarget={"uri": "https://lemelyig.com/api/internal/jobs/sweep"})],
            id="other-environment-host",
        ),
        pytest.param(
            [_sweep_job(httpTarget={"uri": f"{HOST}/api/internal/jobs/digest"})],
            id="other-path",
        ),
        pytest.param([_sweep_job(httpTarget=None)], id="not-http"),
        pytest.param(
            [
                {
                    **_sweep_job(),
                    "name": "projects/p/locations/us-central1/jobs/lemely-production-sweep",
                }
            ],
            id="other-environment-name",
        ),
    ],
)
def test_without_a_working_sweep_job_the_loop_stays_on(actual: list[dict[str, object]]) -> None:
    assert _driver_ready(actual) is False


def _driver_main(runner: object, capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    code = rc.main(
        [
            "--sweep-driver",
            "--environment=staging",
            f"--host={HOST}",
            "--project=p",
            f"--jobs-file={COMMITTED}",
        ],
        run=runner,  # type: ignore[arg-type]
    )
    out, err = capsys.readouterr()
    return code, out, err


def test_the_driver_check_prints_the_setting_for_the_deploy_step(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def listing(jobs: list[dict[str, object]]) -> object:
        def run(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
            assert list(command[:4]) == ["gcloud", "scheduler", "jobs", "list"]
            return subprocess.CompletedProcess(command, 0, json.dumps(jobs), "")

        return run

    assert _driver_main(listing([_sweep_job()]), capsys)[:2] == (0, "sweeper_enabled=false\n")
    code, out, err = _driver_main(listing([]), capsys)
    assert (code, out) == (0, "sweeper_enabled=true\n")
    assert "lemely-staging-sweep" in err


def test_a_failed_listing_keeps_the_loop_on_rather_than_leave_no_driver(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, "", "PERMISSION_DENIED")

    code, out, err = _driver_main(broken, capsys)
    assert (code, out) == (0, "sweeper_enabled=true\n")
    assert "::warning::" in err


def _backend_steps() -> list[dict[str, object]]:
    return _workflow_jobs()["deploy-backend"]["steps"]  # type: ignore[return-value]


def test_the_deploy_decides_the_loop_setting_before_the_revision_is_made() -> None:
    steps = _backend_steps()
    ids = [step.get("id") for step in steps]
    decide = ids.index("sweep-driver")
    run = str(steps[decide]["run"])

    assert decide < ids.index("deploy")
    assert "scheduler_reconcile.py --sweep-driver" in run
    assert '>> "$GITHUB_OUTPUT"' in run
    assert "SWEEP_JOBS_SECRET" not in str(steps[decide])  # the decision never reads a secret
    value = _cloud_run_env()["LEMELY_NOTIFICATIONS__SWEEPER_ENABLED"]
    assert value == "${{ steps.sweep-driver.outputs.sweeper_enabled }}"


@pytest.mark.parametrize(("decided", "enabled"), [("false", False), ("true", True)])
def test_both_decisions_reach_the_service_as_its_setting(
    decided: str, enabled: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Read through the real settings model, so a renamed field or env var name goes red here.
    from lemely.runtime.config import Settings

    monkeypatch.setenv("LEMELY_NOTIFICATIONS__SWEEPER_ENABLED", decided)
    assert Settings().notifications.sweeper_enabled is enabled


def test_a_failed_reconcile_with_the_loop_off_names_the_missing_driver_and_the_fix() -> None:
    steps = _backend_steps()
    ids = [step.get("id") for step in steps]
    reconcile = ids.index("reconcile")
    report = next(
        i for i, step in enumerate(steps) if "billing sweep driver absent" in str(step.get("run"))
    )
    step = steps[report]

    assert reconcile < report
    condition = str(step["if"])
    assert "failure()" in condition
    assert "steps.reconcile.outcome == 'failure'" in condition
    assert "steps.sweep-driver.outputs.sweeper_enabled == 'false'" in condition
    run = str(step["run"])
    assert "gcloud run services update" in run
    assert "LEMELY_NOTIFICATIONS__SWEEPER_ENABLED=true" in run
    assert "exit 1" in run


def test_the_previous_secret_reaches_the_service_as_its_setting() -> None:
    assert (
        _cloud_run_env()["LEMELY_NOTIFICATIONS__JOBS_SECRET_PREVIOUS"]
        == "${{ secrets.SWEEP_JOBS_SECRET_PREVIOUS }}"
    )
    steps = _backend_steps()
    deploy = next(i for i, step in enumerate(steps) if step.get("id") == "deploy")
    verify = next(
        i
        for i, step in enumerate(steps)
        if step.get("name") == "Verify the serving revision runs this commit"
    )
    assert deploy < verify


# -- identity before traffic moves ------------------------------------------

OIDC_ARGS = [
    "--oidc-origin",
    "https://backend.run.app/",
    "--oidc-service-account",
    "runtime@p.iam.gserviceaccount.com",
]


def _identity(
    actual: list[dict[str, object]], monkeypatch: pytest.MonkeyPatch, *args: str
) -> tuple[int, list[list[str]]]:
    monkeypatch.delenv("FLASHCARD_WORKER_SECRET", raising=False)
    run = _list_runner(actual)
    jobs_file = str(ROOT / ".github/scheduler-jobs.json")
    code = rc.main([*ARGS, "--identity-only", *args, "--jobs-file", jobs_file], run=run)
    return code, run.commands


def test_identity_only_gives_the_existing_job_its_token_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both revisions must accept the job it leaves: the secret header is not touched."""
    actual = [
        managed("staging", "flashcard-generation"),
        managed("staging", "waitlist-digest"),
        managed("staging", "gone"),
    ]
    code, commands = _identity(actual, monkeypatch, *OIDC_ARGS)
    assert code == 0
    assert [c[3] for c in commands] == ["list", "update"]  # no create, no delete
    assert commands[1] == [
        "gcloud",
        "scheduler",
        "jobs",
        "update",
        "http",
        "lemely-staging-flashcard-generation",
        "--project=proj",
        "--location=us-central1",
        "--uri=https://backend.run.app/api/internal/flashcards/generate",
        "--oidc-service-account-email=runtime@p.iam.gserviceaccount.com",
        "--oidc-token-audience=https://backend.run.app",
        "--quiet",
    ]


def test_identity_only_with_no_existing_job_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code, commands = _identity([], monkeypatch, *OIDC_ARGS)
    assert code == 0
    assert [c[3] for c in commands] == ["list"]


def test_identity_only_fails_on_a_job_it_does_not_own(monkeypatch: pytest.MonkeyPatch) -> None:
    code, commands = _identity(
        [unmanaged("lemely-staging-flashcard-generation")], monkeypatch, *OIDC_ARGS
    )
    assert code == 1
    assert [c[3] for c in commands] == ["list"]


def test_identity_only_needs_an_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    code, commands = _identity([managed("staging", "flashcard-generation")], monkeypatch)
    assert code == 1
    assert all(c[3] == "list" for c in commands)


def test_the_jobs_get_their_identity_before_the_new_revision_takes_traffic() -> None:
    """The new revision refuses a secret-only call; the old one ignores the extra token."""
    identity = DEPLOY.index("--identity-only")
    assert DEPLOY.index("  deploy-backend:") < identity < DEPLOY.index("      - id: deploy\n")
    step = DEPLOY[DEPLOY.rindex("      - name:", 0, identity) : identity + 900]
    step = step[: step.index("\n\n")]
    assert "continue-on-error" not in step and "TASKS_BACKEND" not in step  # inline deploys too
    assert "secrets." not in step
    full = DEPLOY[_full_reconcile_start() :]
    for flag in ("--oidc-origin ", "--oidc-service-account "):
        value = next(x for x in full.splitlines() if flag in x).strip().rstrip("\\").strip()
        assert value in step  # the same identity the full reconcile keeps


# -- an optional job's failure never blocks the other jobs (Phase 4 review) ----

TICK = "lemely-staging-automations-tick"


def test_an_unusable_optional_secret_fails_only_its_own_job() -> None:
    jobs = rc.load_desired(COMMITTED)
    have = [managed("staging", "waitlist-digest"), managed("staging", "sweep")]

    p = make_plan(jobs, have, {**BOTH, "AUTOMATION_SECRET": "x" * 40 + ",comma"})  # type: ignore[arg-type]

    assert names(p.update) == ["lemely-staging-waitlist-digest", "lemely-staging-sweep"]
    assert TICK not in names(p.create) + names(p.update) + p.delete
    assert len(p.failed) == 1 and "AUTOMATION_SECRET" in p.failed[0]
    assert ",comma" not in p.failed[0]


def test_a_failed_create_still_updates_the_other_jobs_but_deletes_nothing() -> None:
    jobs = [j for j in rc.load_desired(COMMITTED) if j.id in ("sweep", "automations-tick")]
    secrets = {"SWEEP_JOBS_SECRET": SWEEP_SECRET, "AUTOMATION_SECRET": "a" * 40}
    p = make_plan(jobs, [managed("staging", "sweep"), managed("staging", "gone")], secrets)  # type: ignore[arg-type]
    run = Runner(fail_on=TICK, leak="a" * 40)

    with pytest.raises(rc.ReconcileError) as caught:
        rc.apply(p, project="proj", location="us-central1", run=run, log=lambda _m: None)

    assert [(c[3], c[5]) for c in run.commands] == [
        ("create", TICK),
        ("update", "lemely-staging-sweep"),
    ]
    assert TICK in str(caught.value) and "a" * 40 not in str(caught.value)


def test_a_plan_failure_is_raised_after_the_other_jobs_and_blocks_deletes() -> None:
    jobs = [j for j in rc.load_desired(COMMITTED) if j.id in ("sweep", "automations-tick")]
    secrets = {"SWEEP_JOBS_SECRET": SWEEP_SECRET, "AUTOMATION_SECRET": "a b"}
    p = make_plan(jobs, [managed("staging", "sweep"), managed("staging", "gone")], secrets)  # type: ignore[arg-type]
    run = Runner()

    with pytest.raises(rc.ReconcileError, match="AUTOMATION_SECRET"):
        rc.apply(p, project="proj", location="us-central1", run=run, log=lambda _m: None)

    assert [(c[3], c[5]) for c in run.commands] == [("update", "lemely-staging-sweep")]


def test_main_updates_the_existing_jobs_and_exits_nonzero_on_a_bad_automation_secret(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in {**BOTH, "AUTOMATION_SECRET": "x" * 40 + ",comma"}.items():
        monkeypatch.setenv(name, value)
    for name in ("FLASHCARD_WORKER_SECRET", "TASKS_SECRET"):
        monkeypatch.delenv(name, raising=False)
    run = _list_runner([managed("staging", "waitlist-digest"), managed("staging", "sweep")])

    assert rc.main([*ARGS, "--jobs-file", str(COMMITTED)], run=run) == 1

    assert [(c[3], c[5]) for c in run.commands[1:]] == [
        ("update", "lemely-staging-waitlist-digest"),
        ("update", "lemely-staging-sweep"),
    ]
    out = capsys.readouterr().out
    assert "::error::" in out and "AUTOMATION_SECRET" in out and ",comma" not in out


@pytest.mark.parametrize("bad", ["x" * 40 + ",comma", "has a space " + "x" * 40, "x" * 40 + "\n"])
def test_the_preflight_rejects_a_set_but_unusable_automation_secret_in_staging(
    bad: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SWEEP_JOBS_SECRET", SWEEP_SECRET)
    monkeypatch.setenv("AUTOMATION_SECRET", bad)
    staging = ["--preflight", "--environment", "staging", "--jobs-file", str(COMMITTED)]

    assert rc.main(staging) == 1
    out = capsys.readouterr().out
    assert "AUTOMATION_SECRET" in out and "x" * 10 not in out
    # The tick runs in staging only, so production does not judge the value.
    production = ["--preflight", "--environment", "production", "--jobs-file", str(COMMITTED)]
    assert rc.main(production) == 0


@pytest.mark.parametrize("value", ["", "   ", "a" * 40])
def test_the_preflight_accepts_an_unset_or_usable_automation_secret(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SWEEP_JOBS_SECRET", SWEEP_SECRET)
    monkeypatch.setenv("AUTOMATION_SECRET", value)
    staging = ["--preflight", "--environment", "staging", "--jobs-file", str(COMMITTED)]
    assert rc.main(staging) == 0


def test_the_preflight_step_checks_the_automation_secret_for_the_deployed_environment() -> None:
    start = DEPLOY.index("scheduler_reconcile.py --preflight")
    step = DEPLOY[DEPLOY.rindex("      - name:", 0, start) : DEPLOY.index("\n\n", start)]
    assert "AUTOMATION_SECRET: ${{ secrets.AUTOMATION_SECRET }}" in step
    assert '--environment "${{ needs.resolve-env.outputs.environment }}"' in step
