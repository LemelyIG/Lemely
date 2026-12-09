"""The deploy job ships an IAM-only Cloud Run worker for Cloud Tasks and stays inert without it.

Every new step is gated on ``vars.TASKS_BACKEND == 'cloud'``, so a deploy before the manual
GCP setup behaves exactly as it did: backend ``inline``, no worker service, no queue.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

_DEPLOY = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "deploy.yml"
_GATE = "vars.TASKS_BACKEND == 'cloud'"


def _steps() -> list[dict[str, Any]]:
    workflow = yaml.safe_load(_DEPLOY.read_text())
    steps: list[dict[str, Any]] = workflow["jobs"]["deploy-backend"]["steps"]
    return steps


def _worker_step() -> dict[str, Any]:
    matches = [s for s in _steps() if "lemely-worker-" in str(s.get("with", {}).get("service", ""))]
    assert len(matches) == 1
    return matches[0]


def _backend_step() -> dict[str, Any]:
    return next(s for s in _steps() if s.get("id") == "deploy")


def _env(step: dict[str, Any]) -> dict[str, str]:
    lines = [ln for ln in step["with"]["env_vars"].splitlines() if ln.strip()]
    return dict(ln.split("=", 1) for ln in lines)


def test_worker_is_iam_only_single_request_and_scales_to_zero() -> None:
    flags = _worker_step()["with"]["flags"]
    for expected in (
        "--no-allow-unauthenticated",
        "--min-instances=0",
        "--concurrency=1",
        "--timeout=1800",
        "--execution-environment=gen2",
        "--max-instances=3",
        "--memory=2Gi",
        "--cpu=1",
    ):
        assert expected in flags.split()
    assert "--allow-unauthenticated" not in flags.split()
    assert any(f.startswith("--service-account=lemely-backend-") for f in flags.split())


def test_no_step_disables_cpu_throttling() -> None:
    workflow = yaml.safe_load(_DEPLOY.read_text())
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            assert "--no-cpu-throttling" not in str(step.get("with", {}).get("flags", ""))
            assert "--no-cpu-throttling" not in str(step.get("run", ""))


def test_worker_serves_task_routes_and_does_not_sweep() -> None:
    env = _env(_worker_step())
    assert env["LEMELY_TASKS__SERVE_WORKER_ROUTES"] == "true"
    assert env["LEMELY_NOTIFICATIONS__SWEEPER_ENABLED"] == "false"
    assert env["LEMELY_TASKS__SECRET"] == "${{ secrets.TASKS_SECRET }}"
    assert "LEMELY_AUTOMATION__SECRET" not in env
    assert _worker_step()["with"]["revision_traffic"] == "LATEST=100"
    # Shared runtime settings match; payment and scheduler credentials stay on the backend.
    worker_only = {
        "LEMELY_TASKS__SERVE_WORKER_ROUTES",
        "LEMELY_TASKS__SECRET",
        "LEMELY_NOTIFICATIONS__SWEEPER_ENABLED",
    }
    backend_only = {
        "LEMELY_AUTOMATION__SECRET",
        "LEMELY_FLASHCARD_WORKER_SECRET",
        "LEMELY_NOTIFICATIONS__JOBS_SECRET",
        "LEMELY_NOTIFICATIONS__JOBS_SECRET_PREVIOUS",
    }
    backend = _env(_backend_step())
    assert {k: v for k, v in env.items() if k not in worker_only} == {
        k: v
        for k, v in backend.items()
        if not k.startswith(("LEMELY_TASKS__", "LEMELY_PAYMOB__"))
        and k not in backend_only | worker_only
    }


def test_every_new_step_is_gated_on_the_tasks_backend() -> None:
    steps = _steps()
    new = [s for s in steps if "worker" in str(s.get("name", "")).lower() or s is _worker_step()]
    assert len(new) >= 5  # reconcile queue, deploy, grant, read URL, smoke
    for step in new:
        assert _GATE in str(step.get("if")), step.get("name")


def test_worker_deploys_before_the_backend_which_consumes_its_url() -> None:
    steps = _steps()
    assert steps.index(_worker_step()) < steps.index(_backend_step())
    assert "steps.worker-url.outputs.url" in _env(_backend_step())["LEMELY_TASKS__WORKER_URL"]


def test_backend_env_is_inline_unless_the_variable_says_cloud() -> None:
    env = _env(_backend_step())
    assert env["LEMELY_TASKS__BACKEND"] == f"${{{{ {_GATE} && 'cloud' || 'inline' }}}}"
    assert _GATE in env["LEMELY_TASKS__MARKING_VIA_TASKS"]
    assert _GATE in env["LEMELY_TASKS__SECRET"]
    assert _GATE in env["LEMELY_TASKS__WORKER_URL"]
    assert env["LEMELY_TASKS__QUEUE"].startswith("lemely-")


def test_smoke_step_masks_and_never_traces_the_secret() -> None:
    smoke = next(s for s in _steps() if s.get("name") == "Smoke the Cloud Tasks worker")
    run = smoke["run"]
    assert "::add-mask::$TASKS_SECRET" in run
    assert "set -x" not in run.replace("set +x", "")
    assert smoke["env"]["TASKS_SECRET"] == "${{ secrets.TASKS_SECRET }}"
    assert "${{" not in run  # the secret reaches the shell only as an env var


def test_smoke_token_comes_from_the_auth_action_not_gcloud() -> None:
    steps = _steps()
    mint = next(s for s in steps if s.get("id") == "worker-token")
    assert str(mint["uses"]).startswith("google-github-actions/auth@")
    with_ = mint["with"]
    assert with_["token_format"] == "id_token"
    assert with_["id_token_audience"] == "${{ steps.worker-url.outputs.url }}"
    assert with_["create_credentials_file"] is False
    assert with_["export_environment_variables"] is False
    assert _GATE in str(mint["if"])
    smoke = next(s for s in steps if s.get("name") == "Smoke the Cloud Tasks worker")
    assert smoke["env"]["ID_TOKEN"] == "${{ steps.worker-token.outputs.id_token }}"
    assert "print-identity-token" not in smoke["run"]
    assert steps.index(mint) < steps.index(smoke)


def _smoke_run(
    *, curl_codes: list[str], tmp: Path, step: str = "Smoke the Cloud Tasks worker"
) -> tuple[int, int]:
    """Run a smoke step's shell against a fake curl/sleep; return (exit code, curl calls)."""
    import os
    import subprocess

    run = next(s for s in _steps() if s.get("name") == step)["run"]
    counter = tmp / "calls"
    codes = tmp / "codes"
    codes.write_text("\n".join(curl_codes) + "\n")
    counter.write_text("0")
    fake = tmp / "bin"
    fake.mkdir()
    (fake / "curl").write_text(
        f"#!/bin/sh\nn=$(($(cat {counter}) + 1)); echo $n > {counter}\n"
        f'echo "$@" >> {tmp / "argv"}\n'
        f'c=$(sed -n "${{n}}p" {codes}); printf "%s" "${{c:-503}}"\n'
    )
    (fake / "sleep").write_text(f'#!/bin/sh\necho "$1" >> {tmp / "sleeps"}\n')
    for f in fake.iterdir():
        f.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{fake}:{os.environ['PATH']}",
        "TASKS_SECRET": "s",
        "ID_TOKEN": "t",
        "WORKER_URL": "https://w.run.app",
    }
    proc = subprocess.run(["bash", "-c", run], env=env, capture_output=True, text=True, check=False)  # noqa: S603, S607
    return proc.returncode, int(counter.read_text())


def test_smoke_retries_auth_errors_then_succeeds(tmp_path: Path) -> None:
    code, calls = _smoke_run(curl_codes=["403", "403", "200"], tmp=tmp_path)
    assert (code, calls) == (0, 3)


def test_smoke_retry_window_is_bounded(tmp_path: Path) -> None:
    code, calls = _smoke_run(curl_codes=["403"] * 50, tmp=tmp_path)
    assert code != 0
    assert 2 <= calls <= 10


def test_each_smoke_attempt_is_bounded_and_so_is_the_whole_retry_budget(tmp_path: Path) -> None:
    """A stalled connection must not outlast its attempt, or the six-attempt loop bounds nothing."""
    code, calls = _smoke_run(curl_codes=["000"] * 50, tmp=tmp_path)
    assert code != 0
    argv = (tmp_path / "argv").read_text().splitlines()
    assert len(argv) == calls
    spent = 0
    for line in argv:
        args = line.split()
        assert "--connect-timeout" in args
        assert "--max-time" in args
        connect = int(args[args.index("--connect-timeout") + 1])
        total = int(args[args.index("--max-time") + 1])
        assert 0 < connect <= total
        spent += total
    spent += sum(int(n) for n in (tmp_path / "sleeps").read_text().split())
    assert spent <= 300  # five minutes at the very worst, a stalled connection every time


def test_smoke_fails_fast_on_a_non_auth_error(tmp_path: Path) -> None:
    code, calls = _smoke_run(curl_codes=["404"], tmp=tmp_path)
    assert (code, calls) == (1, 1)


def test_worker_revision_is_verified_against_this_commit() -> None:
    steps = _steps()
    check = next(
        s for s in steps if s.get("name") == "Verify the worker serving revision runs this commit"
    )
    assert _GATE in str(check["if"])
    assert "metadata.labels.commit-sha" in check["run"]
    assert steps.index(_worker_step()) < steps.index(check) < steps.index(_backend_step())


def test_rollout_failure_report_covers_the_worker() -> None:
    why = next(s for s in _steps() if s.get("name") == "Why the rollout failed")
    assert "lemely-worker-" in why["run"]
    assert _GATE in why["run"]


# --- student paper marking on the queue (off by default) ------------------------------------

_STUDENT_FLAG = "LEMELY_TASKS__STUDENT_MARKING_VIA_TASKS"
_STUDENT_STEP = "Smoke the student marking worker route"
_STUDENT_ROUTE = "/api/internal/tasks/student-marking"


def test_the_backend_student_marking_flag_is_off_unless_its_own_variable_says_true() -> None:
    line = _env(_backend_step())[_STUDENT_FLAG]
    assert line == (
        f"${{{{ {_GATE} && vars.STUDENT_MARKING_VIA_TASKS == 'true' && 'true' || 'false' }}}}"
    )
    # Its own switch: the quiz variable neither turns it on nor off.
    assert "vars.MARKING_VIA_TASKS" not in line
    assert (
        "STUDENT_MARKING_VIA_TASKS" not in _env(_backend_step())["LEMELY_TASKS__MARKING_VIA_TASKS"]
    )


def test_the_worker_carries_no_student_marking_flag() -> None:
    """The worker runs whatever is delivered, so queued runs still finish after a rollback."""
    assert _STUDENT_FLAG not in _env(_worker_step())
    assert "STUDENT_MARKING_VIA_TASKS" not in str(_worker_step())


def test_the_student_route_smoke_runs_only_when_the_flag_is_on_and_before_the_backend() -> None:
    steps = _steps()
    smoke = next(s for s in steps if s.get("name") == _STUDENT_STEP)
    assert _GATE in str(smoke["if"])
    assert "vars.STUDENT_MARKING_VIA_TASKS == 'true'" in str(smoke["if"])
    ping = next(s for s in steps if s.get("name") == "Smoke the Cloud Tasks worker")
    assert steps.index(_worker_step()) < steps.index(ping) < steps.index(smoke)
    assert steps.index(smoke) < steps.index(_backend_step())
    assert smoke["env"]["TASKS_SECRET"] == "${{ secrets.TASKS_SECRET }}"
    assert smoke["env"]["ID_TOKEN"] == "${{ steps.worker-token.outputs.id_token }}"
    run = smoke["run"]
    assert "::add-mask::$TASKS_SECRET" in run
    assert "set -x" not in run.replace("set +x", "")
    assert "${{" not in run  # the secret reaches the shell only as an env var
    assert f'"$WORKER_URL{_STUDENT_ROUTE}"' in run
    assert "--data '{}'" in run  # an empty payload: validation refuses it, nothing runs


def test_student_smoke_passes_on_422_and_stops_at_once(tmp_path: Path) -> None:
    code, calls = _smoke_run(curl_codes=["422"], tmp=tmp_path, step=_STUDENT_STEP)
    assert (code, calls) == (0, 1)
    argv = (tmp_path / "argv").read_text()
    assert _STUDENT_ROUTE in argv
    assert "X-Cron-Secret" in argv and "Authorization: Bearer" in argv


def test_student_smoke_retries_auth_and_server_errors_then_passes(tmp_path: Path) -> None:
    code, calls = _smoke_run(
        curl_codes=["403", "000", "503", "422"], tmp=tmp_path, step=_STUDENT_STEP
    )
    assert (code, calls) == (0, 4)


@pytest.mark.parametrize("answer", ["404", "200", "204", "400", "405"])
def test_student_smoke_fails_at_once_on_anything_but_422(tmp_path: Path, answer: str) -> None:
    """A 404 (route not mounted) or a 2xx (the empty payload was accepted) must stop the deploy."""
    code, calls = _smoke_run(curl_codes=[answer], tmp=tmp_path, step=_STUDENT_STEP)
    assert (code, calls) == (1, 1)


def test_student_smoke_retry_window_is_bounded(tmp_path: Path) -> None:
    code, calls = _smoke_run(curl_codes=["403"] * 50, tmp=tmp_path, step=_STUDENT_STEP)
    assert code != 0
    assert 2 <= calls <= 10
    spent = sum(int(n) for n in (tmp_path / "sleeps").read_text().split())
    for line in (tmp_path / "argv").read_text().splitlines():
        args = line.split()
        spent += int(args[args.index("--max-time") + 1])
    assert spent <= 300
