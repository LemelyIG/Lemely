# Runs the feedback ledger's unittest suite and its OpenCode plugin test under pytest.
# ruff: noqa: F403, S603, S607
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/agent"))

from factory.tests.test_feedback import *  # noqa: E402  (collects the TestCase classes)
from factory.tests.test_feedback_classify import *  # noqa: E402


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_opencode_feedback_plugin_forwards_only_owner_prompts():
    script = ROOT / "tests/test_feedback_opencode_plugin.mjs"
    done = subprocess.run(["node", str(script)], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
