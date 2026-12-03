"""``scripts/tasks_queue_reconcile.py``: create-or-update of the Cloud Tasks worker queue.
No gcloud: commands go through a recording fake runner.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Sequence

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "tasks_queue_reconcile", ROOT / "scripts" / "tasks_queue_reconcile.py"
)
assert _spec is not None
assert _spec.loader is not None
tq = importlib.util.module_from_spec(_spec)
sys.modules["tasks_queue_reconcile"] = tq
_spec.loader.exec_module(tq)

ARGS = ["--environment", "staging", "--project", "p", "--location", "us-central1"]
FLAGS = (
    "--location=us-central1 --project=p --max-concurrent-dispatches=3 "
    "--max-dispatches-per-second=1 --max-attempts=1 --min-backoff=10s --max-backoff=300s"
)
QUEUES = {
    "queues": [
        {
            "id": "worker",
            "maxConcurrentDispatches": 3,
            "maxDispatchesPerSecond": 1,
            "maxAttempts": 1,
            "minBackoff": "10s",
            "maxBackoff": "300s",
        }
    ]
}


class FakeRunner:
    """Records commands; ``describe`` answers with the given return code and stderr."""

    def __init__(self, describe_code: int = 0, describe_stderr: str = "") -> None:
        self.calls: list[list[str]] = []
        self._code = describe_code
        self._stderr = describe_stderr

    def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(command))
        if command[3] == "describe":
            return subprocess.CompletedProcess(command, self._code, "", self._stderr)
        return subprocess.CompletedProcess(command, 0, "", "")

    @property
    def writes(self) -> list[str]:
        return [" ".join(c) for c in self.calls if c[3] != "describe"]


def _file(tmp_path: Path, data: object = QUEUES) -> list[str]:
    path = tmp_path / "queues.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return ["--queues-file", str(path)]


def test_missing_queue_is_created(tmp_path: Path) -> None:
    run = FakeRunner(1, "ERROR: NOT_FOUND: Queue does not exist")
    assert tq.main([*ARGS, *_file(tmp_path)], run=run) == 0
    assert run.writes == [f"gcloud tasks queues create lemely-staging-worker {FLAGS}"]


def test_existing_queue_is_updated(tmp_path: Path) -> None:
    run = FakeRunner(0)
    assert tq.main([*ARGS, *_file(tmp_path)], run=run) == 0
    assert run.writes == [f"gcloud tasks queues update lemely-staging-worker {FLAGS}"]


def test_dry_run_runs_nothing_and_prints_both_plans(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = FakeRunner()
    assert tq.main([*ARGS, "--dry-run", *_file(tmp_path)], run=run) == 0
    assert run.calls == []
    out = capsys.readouterr().out
    assert f"gcloud tasks queues create lemely-staging-worker {FLAGS}" in out
    assert f"gcloud tasks queues update lemely-staging-worker {FLAGS}" in out


def test_concurrency_above_cap_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = {"queues": [{**QUEUES["queues"][0], "maxConcurrentDispatches": 4}]}
    run = FakeRunner()
    assert tq.main([*ARGS, *_file(tmp_path, bad)], run=run) == 2
    assert run.calls == []
    assert "::error::" in capsys.readouterr().out


def test_never_deletes(tmp_path: Path) -> None:
    for code, stderr in ((0, ""), (1, "NOT_FOUND")):
        run = FakeRunner(code, stderr)
        tq.main([*ARGS, *_file(tmp_path)], run=run)
        assert all("delete" not in c for c in run.calls)


def test_other_describe_failure_exits_nonzero_without_creating(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = FakeRunner(1, "ERROR: PERMISSION_DENIED")
    assert tq.main([*ARGS, *_file(tmp_path)], run=run) == 1
    assert run.writes == []
    assert "PERMISSION_DENIED" in capsys.readouterr().out
