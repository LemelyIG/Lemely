# Local CLI fixtures executed without a shell.
# ruff: noqa: S603, S607

import fcntl
import io
import json
import os
import subprocess
import sys
import time
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import patch

import pytest

AGENT = Path(__file__).resolve().parents[1] / "scripts/agent"
SETUP = AGENT / "worktree-setup"
FAKE_TOKENSAVE = """#!/bin/sh
echo "$PWD $*" >> "$FAKE_LOG"
sleep "${FAKE_SLEEP:-0}"
[ "$FAKE_RC" = "0" ] || { mkdir -p .tokensave; touch .tokensave/partial; exit "$FAKE_RC"; }
mkdir -p .tokensave
touch .tokensave/tokensave.db
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "tokensave"
    fake.write_text(FAKE_TOKENSAVE)
    fake.chmod(0o755)
    values = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_LOG": str(tmp_path / "calls.log"),
        "FAKE_RC": "0",
        "LEMELY_WORKTREE_SETUP_LOG": str(tmp_path / "setup.log"),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("LEMELY_WORKTREE_SETUP", raising=False)
    return values


@pytest.fixture
def repo(tmp_path, env):
    main = tmp_path / "main"
    main.mkdir()
    git = ["git", "-C", str(main), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q", "-b", "develop"], check=True)
    (main / "a.txt").write_text("a")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "init"], check=True)
    return main


def add_worktree(main, name="wt"):
    path = main.parent / name
    subprocess.run(
        ["git", "-C", str(main), "worktree", "add", "-q", "-b", name, str(path)], check=True
    )
    return path


def setup(path, *args, **kwargs):
    return subprocess.run(
        [sys.executable, str(SETUP), *args], cwd=path, check=False, timeout=30, **kwargs
    )


def calls(env):
    log = Path(env["FAKE_LOG"])
    return log.read_text().splitlines() if log.exists() else []


def wait_for(condition, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def test_main_checkout_is_skipped(repo, env):
    assert setup(repo, "--wait").returncode == 0
    assert calls(env) == []
    assert not (repo / ".tokensave").exists()


def test_worktree_is_indexed_once(repo, env):
    wt = add_worktree(repo)
    assert setup(wt, "--wait").returncode == 0
    assert (wt / ".tokensave/tokensave.db").is_file()
    assert len(calls(env)) == 1
    assert "init --no-git-hook" in calls(env)[0]
    setup(wt, "--wait")
    assert len(calls(env)) == 1
    assert not (repo / ".tokensave").exists()


def test_default_mode_detaches_and_indexes(repo, env):
    wt = add_worktree(repo)
    assert setup(wt).returncode == 0
    assert wait_for(lambda: (wt / ".tokensave/tokensave.db").is_file())
    assert wait_for(lambda: not (git_dir(repo, wt) / "lemely-tokensave.running").exists())
    assert len(calls(env)) == 1


def test_failed_init_cleans_up_and_never_fails_the_caller(repo, env, monkeypatch):
    wt = add_worktree(repo)
    monkeypatch.setenv("FAKE_RC", "3")
    assert setup(wt, "--wait").returncode == 0
    assert not (wt / ".tokensave").exists()
    assert "failed" in Path(env["LEMELY_WORKTREE_SETUP_LOG"]).read_text()
    monkeypatch.setenv("FAKE_RC", "0")
    setup(wt, "--wait")
    assert (wt / ".tokensave/tokensave.db").is_file()


def git_dir(repo, wt):
    return repo / ".git/worktrees" / wt.name


def test_interrupted_init_is_discarded_and_redone(repo, env):
    wt = add_worktree(repo)
    marker = git_dir(repo, wt) / "lemely-tokensave.running"
    marker.write_text("999999999")
    (wt / ".tokensave").mkdir()
    (wt / ".tokensave/tokensave.db").write_text("partial")
    assert setup(wt, "--wait").returncode == 0
    assert len(calls(env)) == 1
    assert not marker.exists()
    assert (wt / ".tokensave/tokensave.db").read_text() == ""


def test_left_behind_lock_file_keeps_a_complete_index(repo, env):
    wt = add_worktree(repo)
    (git_dir(repo, wt) / "lemely-tokensave.lock").write_text("")
    (wt / ".tokensave").mkdir()
    (wt / ".tokensave/tokensave.db").write_text("complete")
    assert setup(wt, "--wait").returncode == 0
    assert calls(env) == []
    assert (wt / ".tokensave/tokensave.db").read_text() == "complete"


def test_abandoned_empty_lock_file_does_not_block_setup(repo, env):
    wt = add_worktree(repo)
    (git_dir(repo, wt) / "lemely-tokensave.lock").write_text("")
    assert setup(wt, "--wait").returncode == 0
    assert len(calls(env)) == 1


def test_held_lock_skips(repo, env):
    wt = add_worktree(repo)
    with (git_dir(repo, wt) / "lemely-tokensave.lock").open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert setup(wt, "--wait").returncode == 0
    assert calls(env) == []


def test_parallel_spawns_run_exactly_one_init(repo, env, monkeypatch):
    wt = add_worktree(repo)
    monkeypatch.setenv("FAKE_SLEEP", "1")
    procs = [subprocess.Popen([sys.executable, str(SETUP), "--wait"], cwd=wt) for _ in range(8)]
    assert [proc.wait(timeout=30) for proc in procs] == [0] * 8
    assert len(calls(env)) == 1
    assert (wt / ".tokensave/tokensave.db").is_file()


def test_missing_tokensave_and_opt_out_are_noops(repo, env, monkeypatch):
    wt = add_worktree(repo)
    monkeypatch.setenv("LEMELY_WORKTREE_SETUP", "0")
    assert setup(wt, "--wait").returncode == 0
    monkeypatch.delenv("LEMELY_WORKTREE_SETUP")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert subprocess.run(["which", "tokensave"], capture_output=True, check=False).returncode != 0
    assert setup(wt, "--wait").returncode == 0
    assert calls(env) == []


@pytest.fixture
def recovery(env):
    loader = SourceFileLoader("agent_recovery_ws", str(AGENT / "recovery"))
    module = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def linked(tmp_path, *, indexed=False, running=False):
    """A fake linked worktree: .git is a file pointing at a git dir."""
    wt = tmp_path / "wt"
    git = tmp_path / "gitdir"
    (wt / "sub").mkdir(parents=True)
    git.mkdir()
    (wt / ".git").write_text(f"gitdir: {git}\n")
    if indexed:
        (wt / ".tokensave").mkdir()
        (wt / ".tokensave/tokensave.db").write_text("x")
    if running:
        (git / "lemely-tokensave.running").write_text("1")
    return wt


def spawns(recovery, cwd):
    with patch.object(recovery.subprocess, "Popen") as popen:
        recovery.start_worktree_setup(cwd)
    return popen


def test_session_start_hook_kicks_setup_detached(recovery, tmp_path):
    popen = spawns(recovery, linked(tmp_path) / "sub")
    command = popen.call_args.args[0]
    assert command[1].endswith("scripts/agent/worktree-setup")
    assert command[2] == "--hook"
    assert popen.call_args.kwargs["start_new_session"] is True


def test_session_start_hook_survives_spawn_failure(recovery, tmp_path):
    with patch.object(recovery.subprocess, "Popen", side_effect=OSError):
        recovery.start_worktree_setup(linked(tmp_path))


def test_every_turn_skips_cheaply_once_indexed_and_for_main_checkout(recovery, tmp_path):
    assert not spawns(recovery, linked(tmp_path, indexed=True) / "sub").called
    main = tmp_path / "main"
    (main / ".git").mkdir(parents=True)
    assert not spawns(recovery, main).called
    assert not spawns(recovery, tmp_path / "nowhere").called


def test_interrupted_init_is_retried_by_the_hook(recovery, tmp_path):
    assert spawns(recovery, linked(tmp_path, indexed=True, running=True)).called


def run_main(recovery, monkeypatch, argv, payload, cwd):
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(sys, "argv", ["recovery", *argv])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    with patch.object(recovery, "start_worktree_setup") as start:
        recovery.main()
    return start


@pytest.mark.parametrize(
    ("agent", "event", "expected"),
    [
        ("claude", "SessionStart", True),
        ("agy", "PreInvocation", True),
        ("copilot", "SessionStart", True),
        ("copilot", "preCompact", False),
        ("copilot", "postToolUse", False),
    ],
)
def test_only_session_and_turn_starts_spawn_setup(
    recovery, monkeypatch, tmp_path, agent, event, expected
):
    start = run_main(recovery, monkeypatch, ["hook", agent], {"hookEventName": event}, tmp_path)
    assert start.called is expected


def test_opencode_context_path_spawns_setup(recovery, monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["recovery", "context", "--active"])
    with patch.object(recovery, "start_worktree_setup") as start:
        recovery.main()
    assert start.called


def test_hook_stdout_stays_valid_json_while_setup_spawns(repo, env):
    wt = add_worktree(repo)
    state = wt / ".superpowers/sdd/demo/STATE.md"
    state.parent.mkdir(parents=True)
    state.write_text("# Demo\nnext: ship\n")
    done = subprocess.run(
        [sys.executable, str(AGENT / "recovery"), "--initiative", "demo", "hook", "claude"],
        cwd=wt,
        input=json.dumps({"hook_event_name": "SessionStart"}),
        text=True,
        capture_output=True,
        check=True,
    )
    assert "additionalContext" in json.loads(done.stdout)["hookSpecificOutput"]
    assert wait_for(lambda: (wt / ".tokensave/tokensave.db").is_file())
    assert len(calls(env)) == 1


def test_hook_skips_setup_without_tokensave_or_inside_copilot(recovery, monkeypatch, tmp_path):
    wt = linked(tmp_path)
    assert spawns(recovery, wt).called
    monkeypatch.setenv("COPILOT_CLI", "1")
    monkeypatch.setenv("COPILOT_HOOK_DIR", str(tmp_path))
    claude = run_main(
        recovery, monkeypatch, ["hook", "claude"], {"hookEventName": "SessionStart"}, wt
    )
    assert not claude.called
    native = run_main(
        recovery, monkeypatch, ["hook", "copilot"], {"hookEventName": "SessionStart"}, wt
    )
    assert native.called
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert not spawns(recovery, wt).called
