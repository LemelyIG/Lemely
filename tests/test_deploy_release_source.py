"""deploy.yml pins production's copy source to staging's corpus bucket (releases Task 4).

Production downloads release files only from ``storage.release_source_bucket``. The
workflow renders it from the project id for production and as the empty string for
staging, which the settings read as unset: staging refuses every copy link.
"""

from __future__ import annotations

import re

import pytest

from lemely.runtime.config import StorageSettings
from tests.test_deploy_evidence_bucket import _PROJECT, _deploy_env_vars, _environments

_VAR = "LEMELY_STORAGE__RELEASE_SOURCE_BUCKET"
# The one expression shape accepted: production gets `<project>-corpus-staging`, else ''.
_EXPRESSION = re.compile(
    r"^\$\{\{ needs\.resolve-env\.outputs\.environment == 'production' && "
    r"format\('(?P<template>\{0\}-corpus-staging)', vars\.GCP_PROJECT_ID\) \|\| '' \}\}$"
)


def _render(expression: str, environment: str) -> str:
    """Evaluate the expression the way GitHub Actions does (``a && b || c``)."""
    match = _EXPRESSION.match(expression)
    assert match, f"unexpected {_VAR} expression in deploy.yml: {expression}"
    return match["template"].format(_PROJECT) if environment == "production" else ""


def test_both_environments_are_deployed_by_this_job() -> None:
    assert sorted(_environments()) == ["production", "staging"]


@pytest.mark.parametrize(
    ("environment", "expected"),
    [("production", f"{_PROJECT}-corpus-staging"), ("staging", None)],
)
def test_production_copies_from_the_staging_corpus_bucket_only(
    environment: str, expected: str | None
) -> None:
    rendered = _render(_deploy_env_vars()[_VAR], environment)
    assert (
        StorageSettings.model_validate({"release_source_bucket": rendered}).release_source_bucket
        == expected
    )


def test_the_source_is_staging_corpus_bucket_as_deploy_names_it() -> None:
    """Same name the staging deploy gives its own corpus bucket (no override var in play)."""
    corpus = _deploy_env_vars()["LEMELY_STORAGE__CORPUS_BUCKET"]
    assert "format('{0}-corpus-{1}', vars.GCP_PROJECT_ID" in corpus
    assert _render(_deploy_env_vars()[_VAR], "production") == f"{_PROJECT}-corpus-staging"


@pytest.mark.parametrize("value", ["", "   ", None])
def test_blank_reads_as_unset(value: str | None) -> None:
    assert (
        StorageSettings.model_validate({"release_source_bucket": value}).release_source_bucket
        is None
    )


def test_default_is_unset() -> None:
    assert StorageSettings().release_source_bucket is None
