"""Run the stdlib lemely-recovery sidecar suites under pytest so CI covers them (factory P1.5)."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_sidecar_suites():
    suite = "scripts/agent/sidecar/tests"
    cmd = [sys.executable, "-m", "unittest", "discover", "-s", suite, "-t", "."]
    done = subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=ROOT)  # noqa: S603
    assert done.returncode == 0, done.stderr
