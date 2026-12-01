"""The reviewed ``exam-dates/`` files and the workflow job that loads them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from lemely.db.exam_zones import EXAM_ZONES
from scripts import ingest_exam_dates

ROOT = Path(__file__).resolve().parents[1]
MANIFESTS = sorted((ROOT / "exam-dates").glob("*/sources.json"))
CASES = [(m, zone, url) for m in MANIFESTS for zone, url in json.loads(m.read_text()).items()]
WORKFLOW: dict[Any, Any] = yaml.safe_load(
    (ROOT / ".github/workflows/data-ingest.yml").read_text(encoding="utf-8")
)


def test_a_session_is_present() -> None:
    assert MANIFESTS


@pytest.mark.parametrize("manifest", MANIFESTS, ids=lambda m: m.parent.name)
def test_every_zone_has_a_file_and_every_file_a_source(manifest: Path) -> None:
    files = {p.stem.removeprefix("zone-") for p in manifest.parent.glob("zone-*.json")}
    assert files == set(json.loads(manifest.read_text())) == set(EXAM_ZONES)


@pytest.mark.parametrize(("manifest", "zone", "url"), CASES)
def test_file_passes_the_loader_validation(manifest: Path, zone: str, url: str) -> None:
    path = manifest.parent / f"zone-{zone}.json"
    argv = ["--zone", zone, "--from-json", str(path), "--source", url, "--dry-run"]
    assert ingest_exam_dates.main(argv) == 0
    assert {row["zone"] for row in json.loads(path.read_text())} == {zone}


def test_push_loads_staging_only_and_production_stays_gated() -> None:
    # YAML 1.1 reads the bare key `on` as True.
    push = WORKFLOW[True]["push"]
    assert push == {"branches": ["develop"], "paths": ["exam-dates/**"]}
    jobs = WORKFLOW["jobs"]
    job = jobs["exam-dates"]
    assert job["environment"] == "${{ inputs.environment || 'staging' }}"
    assert job["needs"] == "approve"
    assert "'production-gate'" in jobs["approve"]["environment"]
    # A push has no inputs, so the other loads stay off.
    assert jobs["thresholds"]["if"] == "inputs.thresholds"
    assert jobs["mark-schemes"]["if"] == "inputs.mark_schemes"
