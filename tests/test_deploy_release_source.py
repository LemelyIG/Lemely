"""Production copies release files from the bucket staging deploys as its corpus.

Production downloads release files only from ``storage.release_source_bucket``. A job
bound to a GitHub environment cannot read another environment's variables, so
production could not follow a staging-scoped ``GCS_CORPUS_BUCKET``. Instead the
``resolve-env`` job, which has no environment and so sees repository variables only,
names staging's corpus bucket once (``staging_corpus_bucket``). Staging's corpus
bucket and production's release source both read that one output, so they cannot
drift apart. An environment-level ``GCS_CORPUS_BUCKET`` on staging would no longer
apply: an early deploy step stops rather than move staging off its bucket.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from lemely.runtime.config import StorageSettings
from tests.test_deploy_evidence_bucket import (
    _DEPLOY,
    _PROJECT,
    _deploy_env_vars,
    _deploy_steps,
    _environments,
    _render,
    _run_step,
)

_VAR = "LEMELY_STORAGE__RELEASE_SOURCE_BUCKET"
_CORPUS_VAR = "LEMELY_STORAGE__CORPUS_BUCKET"
_OUTPUT = "${{ needs.resolve-env.outputs.staging_corpus_bucket }}"
# The one source shape accepted: production reads resolve-env's staging name, else ''.
_SOURCE = re.compile(
    r"^\$\{\{ needs\.resolve-env\.outputs\.environment == 'production' && "
    r"needs\.resolve-env\.outputs\.staging_corpus_bucket \|\| '' \}\}$"
)
_GUARD = "Check staging's corpus bucket has one name"


def _workflow() -> dict[Any, Any]:
    loaded: dict[Any, Any] = yaml.safe_load(_DEPLOY.read_text(encoding="utf-8"))
    return loaded


def _source(environment: str, overrides: dict[str, str]) -> str:
    """Evaluate the release source the way GitHub Actions does (``a && b || c``)."""
    expression = _deploy_env_vars()[_VAR]
    assert _SOURCE.match(expression), f"unexpected {_VAR} expression: {expression}"
    return _render(_OUTPUT, "staging", overrides) if environment == "production" else ""


def test_both_environments_are_deployed_by_this_job() -> None:
    assert sorted(_environments()) == ["production", "staging"]


def test_staging_is_named_where_only_repository_variables_are_visible() -> None:
    resolve = _workflow()["jobs"]["resolve-env"]
    assert "environment" not in resolve
    assert resolve["outputs"]["staging_corpus_bucket"] == (
        "${{ vars.GCS_STAGING_CORPUS_BUCKET || format('{0}-corpus-staging', vars.GCP_PROJECT_ID) }}"
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {},
        {"GCS_STAGING_CORPUS_BUCKET": "renamed-corpus"},
        # An environment-level override cannot rename staging's corpus alone.
        {"GCS_CORPUS_BUCKET": "elsewhere"},
    ],
)
def test_production_copies_from_the_bucket_staging_deploys_as_its_corpus(
    overrides: dict[str, str],
) -> None:
    staging_corpus = _render(_deploy_env_vars()[_CORPUS_VAR], "staging", overrides)
    assert _source("production", overrides) == staging_corpus
    assert staging_corpus == overrides.get(
        "GCS_STAGING_CORPUS_BUCKET", f"{_PROJECT}-corpus-staging"
    )


def test_production_keeps_its_own_corpus_override() -> None:
    corpus = _deploy_env_vars()[_CORPUS_VAR]
    assert _render(corpus, "production", {}) == f"{_PROJECT}-corpus-production"
    assert _render(corpus, "production", {"GCS_CORPUS_BUCKET": "own"}) == "own"


@pytest.mark.parametrize(
    ("environment", "expected"),
    [("production", f"{_PROJECT}-corpus-staging"), ("staging", None)],
)
def test_only_production_has_a_release_source(environment: str, expected: str | None) -> None:
    rendered = _source(environment, {})
    assert (
        StorageSettings.model_validate({"release_source_bucket": rendered}).release_source_bucket
        == expected
    )


def _guard() -> tuple[int, dict[str, Any]]:
    steps = _deploy_steps()
    found = [(i, s) for i, s in enumerate(steps) if s.get("name") == _GUARD]
    assert len(found) == 1, "deploy-backend lacks the staging corpus name check"
    return found[0]


def test_the_check_runs_before_anything_is_deployed() -> None:
    index, step = _guard()
    first_deploy = min(
        i for i, s in enumerate(_deploy_steps()) if s.get("id") in {"deploy-worker", "deploy"}
    )
    assert index < first_deploy
    assert "if" not in step
    assert not step.get("continue-on-error", False)
    assert step["env"] == {
        "OVERRIDE": (
            "${{ needs.resolve-env.outputs.environment == 'staging' "
            "&& vars.GCS_CORPUS_BUCKET || '' }}"
        ),
        "STAGING_CORPUS_BUCKET": _OUTPUT,
    }


@pytest.mark.parametrize(
    ("override", "passes"),
    [("", True), (f"{_PROJECT}-corpus-staging", True), ("elsewhere", False)],
)
def test_staging_stops_when_its_environment_names_another_corpus_bucket(
    tmp_path: Path, override: str, passes: bool
) -> None:
    _, step = _guard()
    env = {"OVERRIDE": override, "STAGING_CORPUS_BUCKET": f"{_PROJECT}-corpus-staging"}
    process, _ = _run_step(step, env, tmp_path)
    out = process.stdout + process.stderr
    assert (process.returncode == 0) is passes, out
    if not passes:
        assert "GCS_STAGING_CORPUS_BUCKET" in out
        assert "elsewhere" in out


@pytest.mark.parametrize("value", ["", "   ", None])
def test_blank_reads_as_unset(value: str | None) -> None:
    assert (
        StorageSettings.model_validate({"release_source_bucket": value}).release_source_bucket
        is None
    )


def test_default_is_unset() -> None:
    assert StorageSettings().release_source_bucket is None
