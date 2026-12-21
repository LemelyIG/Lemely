"""Run the stdlib lemely-recovery sidecar suites under pytest so CI covers them (factory P1.5)."""

# ruff: noqa: S603

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "scripts/agent/sidecar/tests"


def test_sidecar_suites():
    done = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", str(SUITE), "-t", str(ROOT)],
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
    )
    assert done.returncode == 0, done.stderr
