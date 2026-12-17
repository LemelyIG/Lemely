# Allowlisted local CLI fixtures executed without a shell.
# ruff: noqa: S603, S607

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import patch

import pytest

SESSION = "01234567-89ab-4cde-8f01-23456789abcd"
OPENCODE_SESSION = "ses_0123456789ABCDEFGHIJKLMNOP"
SCRIPT = Path(__file__).resolve().parents[1] / "scripts/agent/recovery"


@pytest.fixture
def recovery():
    loader = SourceFileLoader("agent_recovery", str(SCRIPT))
    module = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


@pytest.fixture
def checkout(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


def state(checkout, name, text):
    path = checkout / ".superpowers/sdd" / name / "STATE.md"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    return path


def activate(checkout, initiative):
    (checkout / ".superpowers/sdd/ACTIVE").write_text(initiative + "\n")


def cli(checkout, *args, stdin=None, extra_env=None):
    env = {**os.environ, **(extra_env or {})}
    if not extra_env or "LEMELY_AGENT_INITIATIVE" not in extra_env:
        env.pop("LEMELY_AGENT_INITIATIVE", None)
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=checkout,
        env=env,
        input=stdin,
        text=True,
        capture_output=True,
        check=True,
    ).stdout


def test_context_selects_named_initiative_and_skips_ambiguity(checkout):
    state(checkout, "one", "Resume first initiative\n")
    assert "Resume first initiative" in cli(checkout, "context")
    state(checkout, "two", "Resume second initiative\n")
    assert cli(checkout, "context") == ""
    output = cli(checkout, "context", extra_env={"LEMELY_AGENT_INITIATIVE": "two"})
    assert "Resume second initiative" in output
    assert "Resume first initiative" not in output


def test_context_ignores_symlinked_state(checkout):
    outside = checkout / "secret.txt"
    outside.write_text("confidential")
    path = state(checkout, "one", "placeholder")
    path.unlink()
    path.symlink_to(outside)
    assert cli(checkout, "context") == ""


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_session_start_hook_does_not_treat_payload_as_shell(checkout, agent):
    state(checkout, "one", "Resume here")
    activate(checkout, "one")
    signal = json.dumps(
        {"cwd": str(checkout), "hook_event_name": "SessionStart", "source": "compact"}
    )
    result = json.loads(cli(checkout, "hook", agent, stdin=signal))
    assert result["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "Resume here" in result["hookSpecificOutput"]["additionalContext"]


def test_lane_watchdog_emits_one_nudge_then_one_escalation(recovery, tmp_path):
    with recovery.lane_store(tmp_path) as store:
        recovery.record_lane(store, "worker", "progress", 100, "")
        assert recovery.check_lanes(store, 999) == []
        assert recovery.check_lanes(store, 1000) == [("worker", "nudge")]
        assert recovery.check_lanes(store, 1001) == []
        assert recovery.check_lanes(store, 1899) == []
        assert recovery.check_lanes(store, 1900) == [("worker", "replace")]
        assert recovery.check_lanes(store, 2800) == []
        recovery.record_lane(store, "worker", "progress", 2800, "")
        assert recovery.check_lanes(store, 3700) == [("worker", "nudge")]


def test_idle_and_duplicate_terminal_events_are_quiet(recovery, tmp_path):
    with recovery.lane_store(tmp_path) as store:
        assert recovery.record_lane(store, "worker", "progress", 100, "") is None
        assert recovery.record_lane(store, "worker", "idle", 999, "irrelevant") is None
        assert recovery.check_lanes(store, 1000) == [("worker", "nudge")]
        assert recovery.record_lane(store, "worker", "done", 1001, "Finished") == "Finished"
        assert recovery.record_lane(store, "worker", "done", 1002, "Duplicate") is None
        assert recovery.check_lanes(store, 3000) == []


@pytest.mark.parametrize(
    "agent, prefix",
    [
        ("claude", ["claude", "--print", "--resume"]),
        ("codex", ["codex", "exec", "resume"]),
        ("opencode", ["opencode", "run", "--session"]),
        ("copilot", ["copilot", "--resume"]),
        ("agy", ["agy", "--conversation"]),
    ],
)
def test_resume_names_exact_session(recovery, agent, prefix):
    session = OPENCODE_SESSION if agent == "opencode" else SESSION
    args = recovery.resume_args(agent, session, "Recover")
    assert args[: len(prefix)] == prefix
    assert args[len(prefix)] == session
    assert "Recover" in args
    with pytest.raises(ValueError):
        recovery.resume_args(agent, "--continue", "Recover")
    with pytest.raises(ValueError):
        recovery.resume_args(agent, "01234567", "Recover")


def test_quota_timer_uses_exact_reset_plus_five_minutes(recovery, checkout):
    reset = datetime(2026, 12, 17, 23, 45, tzinfo=UTC)
    with patch.object(recovery.shutil, "which", return_value="/usr/bin/codex"):
        args = recovery.timer_args(checkout, "codex", SESSION, reset, reset.timestamp() - 60)
    assert "--on-active=360s" in args
    assert any(arg.startswith("--unit=lemely-recovery-") for arg in args)
    assert args[-2:] == ["codex", SESSION]


def test_copilot_uses_top_level_hook_response(checkout):
    state(checkout, "one", "Continue Copilot work")
    activate(checkout, "one")
    signal = json.dumps({"source": "resume", "sessionId": "session_1"})
    result = json.loads(cli(checkout, "hook", "copilot", stdin=signal))
    assert list(result) == ["additionalContext"]
    assert "Continue Copilot work" in result["additionalContext"]


def test_agy_reinjects_on_state_change_or_trajectory_shrink(checkout):
    path = state(checkout, "one", "Initial")
    activate(checkout, "one")
    signal = {
        "hookEventName": "PreInvocation",
        "conversationId": "session_1",
        "initialNumSteps": 50,
    }
    assert "Initial" in cli(checkout, "hook", "agy", stdin=json.dumps(signal))
    assert cli(checkout, "hook", "agy", stdin=json.dumps(signal)) == ""
    signal["initialNumSteps"] = 10
    assert "Initial" in cli(checkout, "hook", "agy", stdin=json.dumps(signal))
    path.write_text("Changed")
    assert "Changed" in cli(checkout, "hook", "agy", stdin=json.dumps(signal))


def test_quota_replay_requires_structured_rate_limit_and_a_reset(recovery):
    now = datetime(2026, 12, 17, 23, 45, tzinfo=UTC).timestamp()
    assert recovery.quota_reset({"status": 429, "retry_after": 120}, now).timestamp() == now + 120
    assert (
        recovery.quota_reset(
            {"code": "usage_limit_reached", "resets_at": now + 60}, now
        ).timestamp()
        == now + 60
    )
    assert recovery.quota_reset({"code": "server_error", "retry_after": 120}, now) is None
    assert recovery.quota_reset({"message": "HTTP 429", "retry_after": 120}, now) is None
    assert recovery.quota_reset({"code": "rate_limit"}, now) is None


def test_old_reset_does_not_rearm_a_timer(recovery, checkout):
    reset = datetime(2026, 12, 17, 23, 45, tzinfo=UTC)
    with pytest.raises(ValueError, match="expired"):
        recovery.timer_args(checkout, "codex", SESSION, reset, reset.timestamp() + 301)


def test_wrapper_schedules_only_when_turn_failed(recovery, tmp_path):
    reset = datetime(2026, 12, 18, tzinfo=UTC)
    with (
        patch.object(recovery, "start_turn", return_value=(0, reset)),
        patch.object(recovery, "schedule_resume") as schedule,
    ):
        assert recovery.run_turn(tmp_path, "one", "codex", SESSION, "Work") == 0
        schedule.assert_not_called()
    with (
        patch.object(recovery, "start_turn", return_value=(1, reset)),
        patch.object(recovery, "schedule_resume", return_value=0) as schedule,
    ):
        assert recovery.run_turn(tmp_path, "one", "codex", SESSION, "Work") == 1
        assert schedule.call_args.args[1:4] == ("one", "codex", SESSION)


def test_event_adapter_ignores_ordinary_model_output(recovery):
    event = {"type": "item.completed", "item": {"text": '{"status":429,"retry_after":5}'}}
    assert recovery.quota_event(json.dumps(event), "session_1", 100) is None
    event = {
        "type": "session.error",
        "sessionId": "other",
        "data": {"statusCode": 429, "retryAfter": 10},
    }
    assert recovery.quota_event(json.dumps(event), "session_1", 100) is None
    event["sessionId"] = "session_1"
    assert recovery.quota_event(json.dumps(event), "session_1", 100).timestamp() == 110


def test_copilot_reinjects_once_on_first_tool_after_compact(checkout):
    state(checkout, "one", "Continue after Copilot compaction")
    activate(checkout, "one")
    signal = json.dumps({"sessionId": "session_1"})
    assert not cli(checkout, "hook", "copilot", "postToolUse", stdin=signal)
    compact = json.dumps({"hook_event_name": "PreCompact", "session_id": "session_1"})
    assert not cli(checkout, "hook", "copilot", "preCompact", stdin=compact)
    result = json.loads(cli(checkout, "hook", "copilot", "postToolUse", stdin=signal))
    assert "Continue after Copilot compaction" in result["additionalContext"]
    assert not cli(checkout, "hook", "copilot", "postToolUse", stdin=signal)


def test_session_lock_prevents_competing_recovery_turns(recovery, tmp_path):
    with (
        recovery.session_lock(tmp_path, "codex", SESSION),
        pytest.raises(ValueError, match="already running"),
        recovery.session_lock(tmp_path, "codex", SESSION.upper()),
    ):
        pytest.fail("a competing turn acquired the same lock")


def test_hooks_require_an_active_initiative(checkout):
    state(checkout, "one", "This initiative is inactive")
    signal = json.dumps({"hook_event_name": "SessionStart", "source": "startup"})
    assert cli(checkout, "hook", "claude", stdin=signal) == ""
    assert cli(checkout, "context", "--active") == ""
    activate(checkout, "one")
    assert "This initiative is inactive" in cli(checkout, "context", "--active")
