"""#280: ``scripts/rebaseline_review_rate.py``, DA33's re-baseline over saved repeats.

Synthetic saved runs only: nothing here runs a sweep or calls a model. The
derivation is pinned against DA33's own figures (101 of 310 leaf-repeats over
ten repeats of 31 leaves gave ``review_rate_last_merged = 0.4838``).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from lemely.eval.records import EvalRecord
from scripts import check_review_rate_gate as gate_script
from scripts import rebaseline_review_rate as rebaseline

# DA33's ten observed counts (BUILD/accuracy-runs/ratchet-161-2026-08-28).
DA33_COUNTS = [11, 9, 9, 10, 10, 9, 11, 13, 9, 10]
N_LEAVES = 31


def _records(run_id: str, flagged: int, *, signal_only: bool = True) -> list[dict[str, Any]]:
    records = []
    for i in range(N_LEAVES):
        trigger = "low_confidence" if signal_only else "random_audit"
        records.append(
            EvalRecord(
                run_id=run_id,
                arm="extract+mark",
                paper_id=f"p{i % 5}",
                fixture_variant=None,
                question_id=f"q{i}",
                mark_point_id=None,
                parse_path="det",
                predicted_marks=1,
                truth_marks=1,
                outcome="correct",
                extraction_conf=0.95,
                marker_conf=0.95,
                id_match="exact",
                triggers=[trigger] if i < flagged else [],
            ).model_dump(mode="json")
        )
    return records


def _manifest(identity: str, **overrides: Any) -> dict[str, Any]:
    manifest = {
        "run_id": identity,
        "git_sha": "abc1234",
        "timestamp": datetime(2026, 12, 12, tzinfo=UTC).isoformat(),
        "prompt_versions": {"extraction": "5", "correction": "4", "mark_scheme": "3"},
        "params_fingerprint": "fp0001",
        "models_by_task": {"correction": "claude-haiku-5-5"},
        "cache_mode": "bypass",
        "split": "dev",
        "corpus_digest": "76989782d6fda9fc",
    }
    manifest.update(overrides)
    return manifest


def _write_runs(tmp_path: Path, counts: list[int], **overrides_for_last: Any) -> list[Path]:
    paths = []
    for index, count in enumerate(counts):
        run_id = f"repeat-{index:02d}"
        extra = overrides_for_last if index == len(counts) - 1 else {}
        path = tmp_path / f"repeat-{index:02d}" / "2026-12-12-abc1234.json"
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps(
                {"manifest": _manifest(run_id, **extra), "eval_records": _records(run_id, count)}
            ),
            encoding="utf-8",
        )
        paths.append(path)
    return paths


def test_the_bound_reproduces_da33() -> None:
    k = rebaseline.predictive_upper_bound(101, 310, 31)

    assert k == 15
    assert rebaseline.truncate_4dp(k / 31) == 0.4838


def test_main_writes_the_restatement_and_a_baseline_the_gate_can_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"

    code = rebaseline.main([*map(str, _write_runs(tmp_path, DA33_COUNTS)), "--out", str(out)])

    assert code == 0
    assert "review_rate_last_merged = 0.4838" in capsys.readouterr().out
    restatement = json.loads((out / "restatement.json").read_text())
    assert restatement["observed_counts"] == DA33_COUNTS
    assert restatement["pooled"] == {"successes": 101, "trials": 310, "p_hat": 0.325806}
    assert restatement["predictive_upper_bound_95"]["published_truncated_4dp"] == 0.4838
    assert restatement["observed_runs_exceeding_bound"] == 0
    assert restatement["corpus_digest"] == "76989782d6fda9fc"

    baseline_path = out / "review-rate-baseline.json"
    baseline = json.loads(baseline_path.read_text())
    assert baseline["corpus_digest"] == "76989782d6fda9fc"
    assert baseline["review_rate"]["n"] == 31
    assert baseline["review_rate"]["review_rate_total"] == pytest.approx(101 / 310)
    with (
        patch.object(gate_script, "BASELINE_ARTIFACT", baseline_path),
        patch.object(gate_script, "GOLDEN_RESULTS_DIR", tmp_path / "no-fresh-runs"),
        patch.object(gate_script, "REPO_ROOT", tmp_path),
    ):
        rate, _source, warnings = gate_script._load_review_rate_result()
    assert rate == baseline["review_rate"]
    assert warnings == []


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"cache_mode": "read_write"}, "cache_mode"),
        ({"split": "train"}, "split"),
        ({"git_sha": "fff0000"}, "git_sha"),
        ({"params_fingerprint": "other"}, "params_fingerprint"),
        ({"corpus_digest": "e982c884f7f30cd7"}, "corpus_digest"),
        ({"prompt_versions": {"extraction": "6"}}, "prompt_versions"),
        ({"models_by_task": {"correction": "claude-sonnet-5-5"}}, "models_by_task"),
        ({"run_id": "repeat-00"}, "run id"),
    ],
)
def test_runs_that_cannot_be_pooled_are_refused(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, Any],
    reason: str,
) -> None:
    out = tmp_path / "out"
    paths = _write_runs(tmp_path, DA33_COUNTS, **overrides)

    code = rebaseline.main([*map(str, paths), "--out", str(out)])

    assert code == 2
    assert reason in capsys.readouterr().err
    assert not out.exists()


def test_fewer_than_ten_repeats_are_refused_by_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _write_runs(tmp_path, DA33_COUNTS[:9])

    assert rebaseline.main([*map(str, paths), "--out", str(tmp_path / "out")]) == 2
    assert "at least 10" in capsys.readouterr().err


def test_runs_with_different_leaf_counts_are_refused(tmp_path: Path) -> None:
    paths = _write_runs(tmp_path, DA33_COUNTS)
    data = json.loads(paths[-1].read_text())
    data["eval_records"] = data["eval_records"][:-1]
    paths[-1].write_text(json.dumps(data))
    runs = [rebaseline.load_run(path) for path in paths]

    with pytest.raises(rebaseline.NotComparableError, match="leaf count"):
        rebaseline.check_comparable(runs, min_repeats=10)


def test_a_run_whose_total_differs_from_signal_is_refused(tmp_path: Path) -> None:
    paths = _write_runs(tmp_path, DA33_COUNTS)
    data = json.loads(paths[0].read_text())
    data["eval_records"] = _records("repeat-00", 11, signal_only=False)
    paths[0].write_text(json.dumps(data))
    runs = [rebaseline.load_run(path) for path in paths]

    with pytest.raises(rebaseline.NotComparableError, match="review_rate_signal"):
        rebaseline.check_comparable(runs, min_repeats=10)


def test_a_file_that_is_not_a_run_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stray = tmp_path / "stray.json"
    stray.write_text(json.dumps({"metrics": {}}))

    assert rebaseline.main([str(stray), "--out", str(tmp_path / "out"), "--min-repeats", "1"]) == 2
    assert "not a measure-accuracy result" in capsys.readouterr().err
