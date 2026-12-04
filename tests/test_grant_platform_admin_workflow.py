"""``grant-platform-admin.yml``: manual, gated, least-privilege, and quiet about the address."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
TEXT = (ROOT / ".github/workflows/grant-platform-admin.yml").read_text(encoding="utf-8")
WORKFLOW: dict[Any, Any] = yaml.safe_load(TEXT)
# YAML 1.1 reads a bare ``on`` key as the boolean True.
TRIGGERS: dict[str, Any] = WORKFLOW[True]
JOBS: dict[str, Any] = WORKFLOW["jobs"]
GRANT_STEPS: list[dict[str, Any]] = JOBS["grant"]["steps"]


def _step(job: str, name: str) -> dict[str, Any]:
    return next(s for s in JOBS[job]["steps"] if s.get("name") == name)


def _bash(script: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    bash = shutil.which("bash")
    assert bash
    return subprocess.run(  # noqa: S603 - the workflow's own script, fixed inputs
        [bash, "-eo", "pipefail", "-c", script],
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        check=False,
    )


def test_is_dispatch_only() -> None:
    assert set(TRIGGERS) == {"workflow_dispatch"}


def test_inputs() -> None:
    inputs = TRIGGERS["workflow_dispatch"]["inputs"]
    assert set(inputs) == {
        "environment",
        "mode",
        "email",
        "dry_run",
        "expected_user_id",
        "revoke_to_role",
        "allow_last_admin",
    }
    assert inputs["environment"]["type"] == "choice"
    assert inputs["environment"]["options"] == ["staging", "production"]
    assert inputs["environment"]["required"] is True
    assert inputs["email"]["type"] == "string"
    assert inputs["email"]["required"] is True
    assert inputs["dry_run"]["type"] == "boolean"
    assert inputs["dry_run"]["default"] is True
    # Only a dry run can tell you the id, so GitHub cannot require it; the guard job does.
    assert inputs["expected_user_id"]["type"] == "string"
    assert inputs["expected_user_id"]["required"] is False
    assert inputs["mode"] == {
        "description": inputs["mode"]["description"],
        "type": "choice",
        "required": True,
        "default": "grant",
        "options": ["grant", "revoke"],
    }
    # The role before the grant is not stored, so a revoke must be told; no silent default.
    assert inputs["revoke_to_role"]["type"] == "choice"
    assert inputs["revoke_to_role"]["options"] == ["none", "student", "teacher"]
    assert inputs["revoke_to_role"]["default"] == "none"
    assert inputs["allow_last_admin"]["type"] == "boolean"
    assert inputs["allow_last_admin"]["default"] is False


def test_permissions_are_read_only_everywhere() -> None:
    assert WORKFLOW["permissions"] == {"contents": "read"}
    assert all("permissions" not in job for job in JOBS.values())


def test_runs_one_at_a_time_per_environment() -> None:
    assert WORKFLOW["concurrency"] == {
        "group": "grant-platform-admin-${{ inputs.environment }}",
        "cancel-in-progress": False,
    }


def test_production_is_gated_exactly_as_data_ingest() -> None:
    ingest = yaml.safe_load(
        (ROOT / ".github/workflows/data-ingest.yml").read_text(encoding="utf-8")
    )
    assert JOBS["approve"]["environment"] == ingest["jobs"]["approve"]["environment"]
    assert JOBS["approve"]["needs"] == "guard"
    assert JOBS["grant"]["needs"] == "approve"
    assert JOBS["grant"]["environment"] == "${{ inputs.environment }}"


def test_no_job_can_skip_a_failed_dependency() -> None:
    for job in JOBS.values():
        assert "if" not in job
        assert "continue-on-error" not in job
        for step in job["steps"]:
            assert "if" not in step
            assert "continue-on-error" not in step


def test_secrets_are_only_in_the_gated_job() -> None:
    for name, job in JOBS.items():
        if name != "grant":
            assert "secrets." not in json.dumps(job)


def test_no_expression_reaches_a_shell() -> None:
    for job in JOBS.values():
        for step in job["steps"]:
            assert "${{" not in step.get("run", "")


def test_only_the_dry_run_flag_and_email_reach_the_grant_step() -> None:
    for job in JOBS.values():
        assert "env" not in job
    assert "env" not in WORKFLOW
    holders = [s["name"] for s in GRANT_STEPS if "inputs.email" in json.dumps(s.get("env", {}))]
    assert holders == ["Grant platform admin"]
    # Not in a run name, job name or any other rendered text.
    assert TEXT.count("inputs.email }}") == 1


def test_the_run_title_says_where_what_and_whether_it_writes() -> None:
    dry = "${{ format('{0}', inputs.dry_run) == 'false' && '' || ', dry run' }}"
    assert WORKFLOW["run-name"] == (
        f"Grant platform admin: ${{{{ inputs.environment }}}} (${{{{ inputs.mode }}}}{dry})"
    )


def test_inputs_reach_steps_only_through_env() -> None:
    for job in JOBS.values():
        for step in job["steps"]:
            rest = {key: value for key, value in step.items() if key != "env"}
            assert not re.search(r"\$\{\{[^}]*inputs\.", json.dumps(rest))


def test_the_request_is_summarised_before_approval() -> None:
    guard = JOBS["guard"]
    assert "environment" not in guard
    assert "needs" not in guard
    step = _step("guard", "Summarise the request")
    assert step["env"] == {
        "TARGET": "${{ inputs.environment }}",
        "MODE": "${{ inputs.mode }}",
        "DRY_RUN": "${{ inputs.dry_run }}",
        "EXPECTED_USER_ID": "${{ inputs.expected_user_id }}",
        "REVOKE_TO_ROLE": "${{ inputs.revoke_to_role }}",
        "ALLOW_LAST_ADMIN": "${{ inputs.allow_last_admin }}",
    }
    run = step["run"]
    assert run.index("::add-mask::") < run.index("GITHUB_STEP_SUMMARY")
    # Everything is validated before it reaches the summary's markdown.
    names = [s["name"] for s in guard["steps"]]
    assert names.index("Check the expected user id") < names.index("Summarise the request")
    assert names.index("Check the mode") < names.index("Summarise the request")


USER_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
@pytest.mark.parametrize("dry_run", ["true", "false"])
@pytest.mark.parametrize(
    ("mode", "revoke_to", "allow_last"), [("grant", "none", "false"), ("revoke", "teacher", "true")]
)
def test_the_summary_has_only_the_masked_address(
    tmp_path: Path, dry_run: str, mode: str, revoke_to: str, allow_last: str
) -> None:
    event, summary = tmp_path / "event.json", tmp_path / "summary.md"
    event.write_text(json.dumps({"inputs": {"email": "Owner@LemelyIG.com"}}), encoding="utf-8")
    env = {"GITHUB_EVENT_PATH": str(event), "GITHUB_STEP_SUMMARY": str(summary)}
    env |= {"TARGET": "production", "DRY_RUN": dry_run, "EXPECTED_USER_ID": USER_ID}
    env |= {"MODE": mode, "REVOKE_TO_ROLE": revoke_to, "ALLOW_LAST_ADMIN": allow_last}
    result = _bash(_step("guard", "Summarise the request")["run"], env)
    assert result.returncode == 0
    assert result.stdout.splitlines() == [
        "::add-mask::Owner@LemelyIG.com",
        "::add-mask::owner@lemelyig.com",
    ]
    text = summary.read_text(encoding="utf-8")
    assert "o***@lemelyig.com" in text
    assert f"mode: {mode}" in text
    assert f"dry_run: {dry_run}" in text
    assert ("(dry run)" in text) is (dry_run == "true")
    assert (f"revoke to: {revoke_to}" in text) is (mode == "revoke")
    assert (f"allow last admin: {allow_last}" in text) is (mode == "revoke")
    assert "environment: production" in text
    assert USER_ID in text
    assert "owner@" not in text.lower()


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
def test_an_unmaskable_address_is_never_summarised(tmp_path: Path) -> None:
    event, summary = tmp_path / "event.json", tmp_path / "summary.md"
    event.write_text(json.dumps({"inputs": {"email": "a@x.com\n::notice::hi"}}), encoding="utf-8")
    env = {"GITHUB_EVENT_PATH": str(event), "GITHUB_STEP_SUMMARY": str(summary)}
    env |= {"TARGET": "staging", "DRY_RUN": "true", "EXPECTED_USER_ID": ""}
    env |= {"MODE": "grant", "REVOKE_TO_ROLE": "none", "ALLOW_LAST_ADMIN": "false"}
    assert _bash(_step("guard", "Summarise the request")["run"], env).returncode != 0
    assert not summary.exists()


@pytest.mark.parametrize(
    ("dry_run", "value", "ok"),
    [
        ("false", USER_ID, True),
        ("false", USER_ID.upper(), True),
        ("false", "", False),
        ("false", USER_ID.replace("-", ""), False),
        ("false", f"{{{USER_ID}}}", False),
        ("false", f"{USER_ID}\n", False),
        ("false", f"x\n{USER_ID}", False),
        ("true", "", True),
        ("true", USER_ID, True),
        ("true", "**bold**", False),
    ],
)
def test_the_expected_user_id_is_checked_before_approval(
    dry_run: str, value: str, ok: bool
) -> None:
    step = _step("guard", "Check the expected user id")
    assert step["env"] == {
        "DRY_RUN": "${{ inputs.dry_run }}",
        "EXPECTED_USER_ID": "${{ inputs.expected_user_id }}",
    }
    result = _bash(step["run"], {"DRY_RUN": dry_run, "EXPECTED_USER_ID": value})
    assert (result.returncode == 0) is ok


@pytest.mark.parametrize(
    ("mode", "revoke_to", "allow_last", "ok"),
    [
        ("grant", "none", "false", True),
        ("grant", "student", "false", False),
        ("grant", "none", "true", False),
        ("revoke", "student", "false", True),
        ("revoke", "teacher", "true", True),
        ("revoke", "none", "false", False),
        ("revoke", "", "false", False),
        ("revoke", "parent", "false", False),
        ("revoke", "platform_admin", "false", False),
        ("Revoke", "student", "false", False),
        ("", "none", "false", False),
    ],
)
def test_the_mode_is_checked_before_approval(
    mode: str, revoke_to: str, allow_last: str, ok: bool
) -> None:
    step = _step("guard", "Check the mode")
    assert step["env"] == {
        "MODE": "${{ inputs.mode }}",
        "REVOKE_TO_ROLE": "${{ inputs.revoke_to_role }}",
        "ALLOW_LAST_ADMIN": "${{ inputs.allow_last_admin }}",
    }
    env = {"MODE": mode, "REVOKE_TO_ROLE": revoke_to, "ALLOW_LAST_ADMIN": allow_last}
    assert (_bash(step["run"], env).returncode == 0) is ok


def test_the_address_is_masked_before_anything_else_runs() -> None:
    first = GRANT_STEPS[0]
    assert first["name"] == "Mask the email address"
    # Passing it through env would print it in the step header before the mask exists.
    assert "env" not in first
    assert "::add-mask::" in first["run"]
    assert "GITHUB_EVENT_PATH" in first["run"]


def _mask(tmp_path: Path, email: object) -> subprocess.CompletedProcess[str]:
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"inputs": {"email": email}}), encoding="utf-8")
    return _bash(GRANT_STEPS[0]["run"], {"GITHUB_EVENT_PATH": str(event)})


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
@pytest.mark.parametrize("typed", ["Owner@LemelyIG.com", "  Owner@LemelyIG.com "])
def test_masks_both_the_typed_and_the_normalised_address(tmp_path: Path, typed: str) -> None:
    result = _mask(tmp_path, typed)
    assert result.returncode == 0
    assert result.stdout.splitlines() == [
        "::add-mask::Owner@LemelyIG.com",
        "::add-mask::owner@lemelyig.com",
    ]


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
@pytest.mark.parametrize(
    "typed",
    ["", "a@x.com\n::notice::hi", "::notice::hi\na@x.com", "a b@x.com", "a%0Ab@x.com", None],
)
def test_refuses_an_address_that_cannot_be_masked(tmp_path: Path, typed: str | None) -> None:
    result = _mask(tmp_path, typed)
    assert result.returncode != 0
    assert "add-mask" not in result.stdout
    if typed:
        assert typed not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("target", "ref", "ok"),
    [
        ("production", "refs/heads/main", True),
        ("production", "refs/heads/develop", False),
        ("production", "refs/tags/main", False),
        ("staging", "refs/heads/feature", True),
    ],
)
def test_production_only_runs_from_main(target: str, ref: str, ok: bool) -> None:
    step = _step("guard", "Production only from main")
    assert step["env"] == {"TARGET": "${{ inputs.environment }}", "REF": "${{ github.ref }}"}
    assert (_bash(step["run"], {"TARGET": target, "REF": ref}).returncode == 0) is ok


@pytest.mark.parametrize(
    ("dry_run", "expected"), [("true", "--dry-run"), ("false", ""), ("", "--dry-run")]
)
def test_only_an_explicit_false_writes(tmp_path: Path, dry_run: str, expected: str) -> None:
    step = _step("grant", "Grant platform admin")
    assert step["env"] == {
        "ADMIN_EMAIL": "${{ inputs.email }}",
        "DRY_RUN": "${{ inputs.dry_run }}",
        "EXPECTED_USER_ID": "${{ inputs.expected_user_id }}",
        "MODE": "${{ inputs.mode }}",
        "REVOKE_TO_ROLE": "${{ inputs.revoke_to_role }}",
        "ALLOW_LAST_ADMIN": "${{ inputs.allow_last_admin }}",
        "LEMELY_SUPABASE__URL": "${{ secrets.SUPABASE_URL }}",
        "LEMELY_SUPABASE__SERVICE_ROLE_KEY": "${{ secrets.SUPABASE_SERVICE_ROLE_KEY }}",
    }
    fake = tmp_path / "python"
    fake.write_text('#!/bin/sh\necho "$@"\n', encoding="utf-8")
    fake.chmod(0o755)
    result = _bash(step["run"], {"PATH": f"{tmp_path}:{os.environ['PATH']}", "DRY_RUN": dry_run})
    assert result.returncode == 0
    assert result.stdout.split() == f"-m scripts.grant_platform_admin {expected}".split()


def test_database_url_is_masked_and_shaped_as_in_data_ingest() -> None:
    step = _step("grant", "Configure database URL")
    assert step["env"] == {"RAW_DB_URL": "${{ secrets.SUPABASE_DB_URL }}"}
    lines = step["run"].splitlines()
    mask = next(i for i, line in enumerate(lines) if "::add-mask::" in line)
    export = next(i for i, line in enumerate(lines) if "GITHUB_ENV" in line)
    assert mask < export


def test_checkout_leaves_no_token_behind() -> None:
    checkout = next(s for s in GRANT_STEPS if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["persist-credentials"] is False


def test_actions_are_version_pinned() -> None:
    uses = re.findall(r"uses:\s*(\S+)", TEXT)
    assert uses
    assert all(re.fullmatch(r"actions/[\w-]+@v\d+", u) for u in uses)


def test_the_service_role_key_reaches_only_the_grant_step() -> None:
    holders = [s.get("name") for s in GRANT_STEPS if "SERVICE_ROLE_KEY" in json.dumps(s)]
    assert holders == ["Grant platform admin"]


def test_gotrue_secrets_are_the_ones_the_deploy_uses() -> None:
    deploy = (ROOT / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
    env = _step("grant", "Grant platform admin")["env"]
    for name in ("LEMELY_SUPABASE__URL", "LEMELY_SUPABASE__SERVICE_ROLE_KEY"):
        assert f"{name}={env[name]}" in deploy
