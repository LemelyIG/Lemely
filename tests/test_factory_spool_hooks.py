"""Run the stdlib spool-hook suites under pytest so CI covers them (factory P1.3)."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPOOL_SUITE = ROOT / "scripts/agent/factory/tests"
HOOK = "scripts/agent/hooks/spool-event"


def test_spool_writer_and_shim_suite():
    done = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", str(SPOOL_SUITE), "-t", str(ROOT)],
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
    )
    assert done.returncode == 0, done.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("name", ["spool", "stop"])
def test_opencode_spool_plugin(name):
    script = ROOT / f"tests/test_recovery_opencode_{name}.mjs"
    done = subprocess.run(["node", str(script)], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


def _commands(entries) -> list[str]:
    found = []
    for entry in entries:
        if "command" in entry:
            found.append(entry["command"])
        found.extend(_commands(entry.get("hooks", [])))
    return found


def test_hook_registrations_point_at_the_shim_and_keep_existing_entries():
    claude = json.loads((ROOT / ".claude/settings.json").read_text())["hooks"]
    codex = json.loads((ROOT / ".codex/hooks.json").read_text())["hooks"]
    agy = json.loads((ROOT / ".agents/hooks.json").read_text())

    assert any(f'{HOOK}" claude' in c for c in _commands(claude["StopFailure"]))
    assert any(f'{HOOK}" codex' in c for c in _commands(codex["PostModelRequest"]))
    assert any(f'{HOOK}" codex' in c for c in _commands(codex["Interrupt"]))
    # P1.4: the shared stop hook replaced the agy Stop shim and still spools agy errors.
    stop = 'scripts/agent/recovery" stop-hook'
    assert any(f"{stop} agy" in c for c in _commands(agy["lemely-spool-events"]["Stop"]))
    assert any(f"{stop} claude" in c for c in _commands(claude["Stop"]))
    assert any(f"{stop} codex" in c for c in _commands(codex["Stop"]))
    assert any(f'{HOOK}" claude Notification' in c for c in _commands(claude["Notification"]))
    assert claude["Notification"][0]["matcher"] == "quota_auto_resume.*"

    # Outside a git checkout `git rev-parse` is empty; the shell layer must still exit 0.
    for entry in (
        _commands(codex["PostModelRequest"])
        + _commands(codex["Interrupt"])
        + _commands(agy["lemely-spool-events"]["Stop"])
        + [c for c in _commands(claude["Stop"]) + _commands(codex["Stop"]) if "stop-hook" in c]
    ):
        assert entry.endswith(" || true"), entry

    # Existing entries stay in place.
    assert "recovery" in _commands(claude["SessionStart"])[0]
    assert any("block-secrets" in c for c in _commands(claude["PreToolUse"]))
    assert any("impeccable" in c for c in _commands(codex["Stop"]))
    assert "lemely-initiative-state" in agy and "lemely-block-secrets" in agy
