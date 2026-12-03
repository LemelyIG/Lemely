"""The admin Worker's deploy wiring: one Access-protected hostname, opt-in, two fixed backends.

The admin Worker can reach both environments, so it must be reachable only on the hostname
Cloudflare Access protects, must never be deployed by accident, and a deploy that Access does not
intercept must turn the run red. It also refuses every request until it knows the Access
application, so a deploy without one stops early. It holds no secret.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_deploy_headers import _strip_jsonc_comments

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
TEXT = (ROOT / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
JOBS: dict[str, Any] = yaml.safe_load(TEXT)["jobs"]
ADMIN: dict[str, Any] = json.loads(
    _strip_jsonc_comments((WEB / "wrangler.jsonc").read_text(encoding="utf-8"))
)["env"]["admin"]


def test_the_admin_worker_is_reachable_only_on_its_access_protected_hostname() -> None:
    assert ADMIN["name"] == "lemely-web-admin"
    assert ADMIN["main"] == "worker/admin.ts"
    assert ADMIN["workers_dev"] is False
    assert ADMIN["preview_urls"] is False
    assert ADMIN["routes"] == [{"pattern": "admin.lemelyig.com", "custom_domain": True}]
    assert set(ADMIN["vars"]) == {
        "STAGING_BACKEND_URL",
        "PRODUCTION_BACKEND_URL",
        "ACCESS_TEAM_DOMAIN",
        "ACCESS_AUD",
    }
    assert ADMIN["vars"]["STAGING_BACKEND_URL"].endswith(".invalid")
    assert ADMIN["vars"]["PRODUCTION_BACKEND_URL"].endswith(".invalid")


def test_the_committed_admin_config_refuses_every_request() -> None:
    assert ADMIN["vars"]["ACCESS_TEAM_DOMAIN"] == ""
    assert ADMIN["vars"]["ACCESS_AUD"] == ""


def test_deploy_admin_is_production_only_opt_in_and_after_the_smoke_test() -> None:
    job = JOBS["deploy-admin"]
    assert set(job["needs"]) == {"resolve-env", "smoke-test"}
    assert "needs.resolve-env.outputs.environment == 'production'" in job["if"]
    assert "vars.ADMIN_CONSOLE_ENABLED == 'true'" in job["if"]
    # A status function would replace the implicit success() and run it after a failed deploy.
    for token in ("always()", "failure()", "cancelled()"):
        assert token not in job["if"]
    assert job["permissions"] == {"contents": "read", "id-token": "write"}


def test_deploy_admin_passes_two_different_canonical_urls() -> None:
    text = json.dumps(JOBS["deploy-admin"])
    assert "lemely-backend-staging" in text and "lemely-backend-production" in text
    assert "deploy --env admin" in text
    assert "--var STAGING_BACKEND_URL:" in text and "--var PRODUCTION_BACKEND_URL:" in text
    assert "*---*" in text  # tag URLs refused, as in deploy-frontend


def test_deploy_admin_gives_each_variable_its_own_environments_url() -> None:
    steps = JOBS["deploy-admin"]["steps"]
    deploy = next(s for s in steps if str(s.get("uses", "")).startswith("cloudflare/wrangler"))
    command = deploy["with"]["command"]
    assert "STAGING_BACKEND_URL:${{ steps.backend-urls.outputs.staging }}" in command
    assert "PRODUCTION_BACKEND_URL:${{ steps.backend-urls.outputs.production }}" in command


def test_deploy_admin_interpolates_nothing_into_shell() -> None:
    for step in JOBS["deploy-admin"]["steps"]:
        assert "${{" not in step.get("run", ""), step.get("name")


def test_no_admin_secret_is_pushed() -> None:
    pushes = [
        line.strip()
        for job in JOBS.values()
        for step in job.get("steps", [])
        for line in step.get("run", "").splitlines()
        if "secret put" in line or "secret bulk" in line
    ]
    assert len(pushes) == 1, pushes
    assert pushes[0].endswith('secret put ORIGIN_SECRET --env "$DEPLOY_ENV"')
    assert "STAGING_ORIGIN_SECRET" not in TEXT and "PRODUCTION_ORIGIN_SECRET" not in TEXT
    assert "EDGE_ORIGIN_SECRET" not in json.dumps(JOBS["deploy-admin"])
    for path in (WEB / "worker").glob("admin*.ts"):
        assert "ORIGIN_SECRET" not in path.read_text(encoding="utf-8"), path.name


# --- The two shell steps, run for real -------------------------------------------------------

TEAM = "lemely-test.cloudflareaccess.com"
AUD = "a1" * 32
LOGIN = f"302 https://{TEAM}/cdn-cgi/access/login/admin.lemelyig.com?kid=x"
PATHS = ("/", "/api/staging/health", "/api/production/health")


def _step(name: str) -> dict[str, Any]:
    return next(s for s in JOBS["deploy-admin"]["steps"] if s.get("name") == name)


def _run(
    step: dict[str, Any], env: dict[str, str], tmp_path: Path, stubs: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    for name, body in (stubs or {}).items():
        stub = tmp_path / name
        stub.write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
        stub.chmod(0o755)
    return subprocess.run(  # noqa: S603 - the workflow's own step, with fixed arguments
        ["/bin/bash", "-e", "-c", step["run"]],
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", **env},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _check_config(
    team: str,
    aud: str,
    tmp_path: Path,
    *,
    response_aud: str = AUD,
    domain: str = "admin.lemelyig.com",
    curl_status: int = 0,
) -> tuple[int, str]:
    output = tmp_path / "output"
    output.touch()
    response = json.dumps(
        {
            "success": True,
            "result": [
                {"type": "self_hosted", "domain": domain, "aud": response_aud},
            ],
        }
    )
    done = _run(
        _step("Check the Access settings"),
        {
            "TEAM_DOMAIN": team,
            "AUD": aud,
            "ACCOUNT_ID": "1" * 32,
            "API_TOKEN": "test-token",
            "GITHUB_OUTPUT": str(output),
        },
        tmp_path,
        {"curl": f"printf '%s' '{response}'\nexit {curl_status}"},
    )
    return done.returncode, output.read_text(encoding="utf-8")


def test_the_access_settings_are_checked_before_anything_else_runs() -> None:
    steps = JOBS["deploy-admin"]["steps"]
    step = steps[0]
    assert step["name"] == "Check the Access settings"
    assert step["env"] == {
        "TEAM_DOMAIN": "${{ vars.CLOUDFLARE_ACCESS_TEAM_DOMAIN }}",
        "AUD": "${{ vars.ADMIN_ACCESS_AUD }}",
        "ACCOUNT_ID": "${{ vars.CLOUDFLARE_ACCOUNT_ID }}",
        "API_TOKEN": "${{ secrets.CLOUDFLARE_API_TOKEN }}",
    }
    # The deploy command is a shell-like string, so it only ever sees checked values.
    command = next(s for s in steps if "wrangler-action" in s.get("uses", ""))["with"]["command"]
    out = f"${{{{ steps.{step['id']}.outputs"
    assert f"--var ACCESS_TEAM_DOMAIN:{out}.team_domain }}}}" in command
    assert f"--var ACCESS_AUD:{out}.aud }}}}" in command
    assert "vars." not in command


def test_good_access_settings_are_passed_on(tmp_path: Path) -> None:
    assert _check_config(TEAM, AUD, tmp_path) == (0, f"team_domain={TEAM}\naud={AUD}\n")


def test_a_well_formed_audience_for_the_wrong_application_stops_deploy(tmp_path: Path) -> None:
    assert _check_config(TEAM, AUD, tmp_path, response_aud="b2" * 32) == (1, "")


def test_a_path_only_application_does_not_cover_the_console(tmp_path: Path) -> None:
    assert _check_config(TEAM, AUD, tmp_path, domain="admin.lemelyig.com/api") == (1, "")


def test_unavailable_access_api_stops_deploy(tmp_path: Path) -> None:
    assert _check_config(TEAM, AUD, tmp_path, curl_status=22) == (1, "")


@pytest.mark.parametrize(
    ("team", "aud"),
    [
        ("", AUD),
        (TEAM, ""),
        ("", ""),
        (f"https://{TEAM}", AUD),
        ("evil.invalid", AUD),
        ("cloudflareaccess.com", AUD),
        ("evilcloudflareaccess.com", AUD),
        (f"{TEAM}.evil.invalid", AUD),
        (f"evil.invalid/{TEAM}", AUD),
        ("Lemely-Test.cloudflareaccess.com", AUD),
        ("-x.cloudflareaccess.com", AUD),
        ("x-.cloudflareaccess.com", AUD),
        (f"{'a' * 64}.cloudflareaccess.com", AUD),
        (f"{TEAM}\n", AUD),
        (f"x\n{TEAM}", AUD),
        (f"$(touch pwned).{TEAM}", AUD),
        (f"{TEAM} --var X:y", AUD),
        (TEAM, AUD[:-1]),
        (TEAM, AUD.upper()),
        (TEAM, f"{AUD}\nteam_domain=evil"),
        (TEAM, "$(touch pwned)"),
        (TEAM, f"{AUD}; touch pwned"),
    ],
)
def test_bad_access_settings_stop_the_deploy(team: str, aud: str, tmp_path: Path) -> None:
    code, output = _check_config(team, aud, tmp_path)
    assert code == 1
    assert output == ""
    assert not (tmp_path / "pwned").exists()


def _probe(tmp_path: Path, answer: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run the real step; ``answer`` is the stub curl's body, with ``$url`` set. No real sleep."""
    log = tmp_path / "calls"
    log.touch()
    curl = f'url="${{@: -1}}"; echo "$url" >> "{log}"\n{answer}'
    done = _run(
        _step("Prove Cloudflare Access is on"),
        {"TEAM_DOMAIN": TEAM},
        tmp_path,
        {"curl": curl, "sleep": "exit 0"},
    )
    return done, log.read_text(encoding="utf-8").split()


def test_the_probe_is_the_last_step_and_expects_the_configured_team() -> None:
    step = _step("Prove Cloudflare Access is on")
    assert JOBS["deploy-admin"]["steps"][-1] is step
    assert step["env"] == {"TEAM_DOMAIN": "${{ steps.access.outputs.team_domain }}"}
    assert "seq 1 30" in step["run"] and "sleep 10" in step["run"]
    assert "continue-on-error" not in step and "if" not in step


def test_the_probe_passes_when_every_path_redirects_to_the_login(tmp_path: Path) -> None:
    done, calls = _probe(tmp_path, f"printf '%s' '{LOGIN}'")
    assert done.returncode == 0, done.stdout + done.stderr
    assert calls == [f"https://admin.lemelyig.com{path}" for path in PATHS]


@pytest.mark.parametrize("path", PATHS)
def test_one_open_path_fails_at_once(path: str, tmp_path: Path) -> None:
    done, calls = _probe(
        tmp_path,
        f"if [ \"$url\" = 'https://admin.lemelyig.com{path}' ]; then printf '200 '; "
        f"else printf '%s' '{LOGIN}'; fi",
    )
    assert done.returncode == 1
    assert len(calls) <= len(PATHS)
    assert "::error::" in done.stdout


def test_an_open_path_fails_at_once_even_when_an_earlier_one_is_not_ready(tmp_path: Path) -> None:
    done, calls = _probe(
        tmp_path, 'case "$url" in */production/*) printf "200 " ;; *) printf "000 " ;; esac'
    )
    assert done.returncode == 1
    assert len(calls) == len(PATHS)


@pytest.mark.parametrize(
    "answer",
    [
        "302 https://evil.invalid/cdn-cgi/access/login",
        f"302 https://{TEAM}.evil.invalid/cdn-cgi/access/login",
        f"302 https://{TEAM}@evil.invalid/",
        "302 https://other-team.cloudflareaccess.com/cdn-cgi/access/login",
        "302 https://evilcloudflareaccess.com/",
        f"302 http://{TEAM}/",
        f"302 https://evil.invalid/?https://{TEAM}/",
        f"301 https://{TEAM}/",
        "403 ",  # our own Worker refused: Access itself did not answer
        "503 ",
        "000 ",
        "",
    ],
)
def test_anything_but_the_login_redirect_fails_after_the_last_try(
    answer: str, tmp_path: Path
) -> None:
    done, calls = _probe(tmp_path, f"printf '%s' '{answer}'")
    assert done.returncode == 1
    assert len(calls) == 30 * len(PATHS)
    assert "::error::" in done.stdout


def test_one_unproven_path_is_not_enough(tmp_path: Path) -> None:
    done, _ = _probe(
        tmp_path,
        f"case \"$url\" in */production/*) printf '403 ' ;; *) printf '%s' '{LOGIN}' ;; esac",
    )
    assert done.returncode == 1


def test_the_probe_survives_a_slow_start(tmp_path: Path) -> None:
    done, calls = _probe(
        tmp_path,
        f'if [ "$(wc -l < "{tmp_path}/calls")" -le 4 ]; then exit 35; fi\nprintf "%s" "{LOGIN}"',
    )
    assert done.returncode == 0, done.stdout
    assert len(calls) == 9
