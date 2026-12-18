# Local CLI fixtures executed without a shell.
# ruff: noqa: S603, S607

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
INSTALL = AGENT / "install-worktree-hook"
FAKE_TOKENSAVE = """#!/bin/sh
echo "$PWD $*" >> "$FAKE_LOG"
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
    assert wait_for(lambda: not (repo / f".git/worktrees/{wt.name}/lemely-tokensave.lock").exists())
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


def test_interrupted_init_is_discarded_and_redone(repo, env):
    wt = add_worktree(repo)
    lock = repo / f".git/worktrees/{wt.name}/lemely-tokensave.lock"
    lock.mkdir()
    (lock / "pid").write_text("999999999")
    (wt / ".tokensave").mkdir()
    (wt / ".tokensave/tokensave.db").write_text("partial")
    assert setup(wt, "--wait").returncode == 0
    assert len(calls(env)) == 1
    assert not lock.exists()


def test_live_lock_skips(repo, env):
    wt = add_worktree(repo)
    lock = repo / f".git/worktrees/{wt.name}/lemely-tokensave.lock"
    lock.mkdir()
    (lock / "pid").write_text(str(os.getpid()))
    assert setup(wt, "--wait").returncode == 0
    assert calls(env) == []


def test_missing_tokensave_and_opt_out_are_noops(repo, env, monkeypatch):
    wt = add_worktree(repo)
    monkeypatch.setenv("LEMELY_WORKTREE_SETUP", "0")
    assert setup(wt, "--wait").returncode == 0
    monkeypatch.delenv("LEMELY_WORKTREE_SETUP")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert subprocess.run(["which", "tokensave"], capture_output=True, check=False).returncode != 0
    assert setup(wt, "--wait").returncode == 0
    assert calls(env) == []


def test_installer_keeps_existing_hook_and_is_idempotent(tmp_path):
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    hook = hooks / "post-checkout"
    hook.write_text("#!/bin/sh\n# graphify-checkout-hook-start\necho graphify\n")
    run = [sys.executable, str(INSTALL), "--hooks-dir", str(hooks)]
    subprocess.run(run, check=True, capture_output=True)
    first = hook.read_text()
    subprocess.run(run, check=True, capture_output=True)
    assert hook.read_text() == first
    assert first.startswith("#!/bin/sh\n# lemely-worktree-setup-start")
    assert first.count("lemely-worktree-setup-start") == 1
    assert first.endswith("echo graphify\n")
    assert os.access(hook, os.X_OK)
    subprocess.run([*run, "--uninstall"], check=True, capture_output=True)
    assert hook.read_text() == "#!/bin/sh\n# graphify-checkout-hook-start\necho graphify\n"


def test_installer_creates_missing_hook(tmp_path):
    subprocess.run(
        [sys.executable, str(INSTALL), "--hooks-dir", str(tmp_path / "h")],
        check=True,
        capture_output=True,
    )
    assert (tmp_path / "h/post-checkout").read_text().startswith("#!/bin/sh\n")


def test_installed_hook_indexes_new_worktree_end_to_end(repo, env, tmp_path):
    (repo / "scripts/agent").mkdir(parents=True)
    (repo / "scripts/agent/worktree-setup").write_text(SETUP.read_text())
    hooks = tmp_path / "shared-hooks"
    subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath", str(hooks)], check=True)
    subprocess.run(
        [sys.executable, str(INSTALL), "--hooks-dir", str(hooks)], check=True, capture_output=True
    )
    wt = add_worktree(repo, "fresh")
    assert wait_for(lambda: (wt / ".tokensave/tokensave.db").is_file())
    # An ordinary branch switch is not a new worktree and must not trigger anything.
    count = len(calls(env))
    subprocess.run(["git", "-C", str(wt), "checkout", "-q", "-b", "other"], check=True)
    time.sleep(0.5)
    assert len(calls(env)) == count


@pytest.fixture
def recovery():
    loader = SourceFileLoader("agent_recovery_ws", str(AGENT / "recovery"))
    module = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def test_session_start_hook_kicks_setup_detached(recovery, tmp_path):
    with patch.object(recovery.subprocess, "Popen") as popen:
        recovery.start_worktree_setup(tmp_path)
    command = popen.call_args.args[0]
    assert command[1].endswith("scripts/agent/worktree-setup")
    assert command[2] == "--hook"
    assert popen.call_args.kwargs["start_new_session"] is True


def test_session_start_hook_survives_spawn_failure(recovery, tmp_path):
    with patch.object(recovery.subprocess, "Popen", side_effect=OSError):
        recovery.start_worktree_setup(tmp_path)
