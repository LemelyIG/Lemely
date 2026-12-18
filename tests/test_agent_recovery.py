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
        assert recovery.check_lanes(store, 1000) == [("worker", "nudge", 1)]
        assert recovery.check_lanes(store, 1001) == []
        assert recovery.check_lanes(store, 1899) == []
        assert recovery.check_lanes(store, 1900) == [("worker", "replace", 2)]
        assert recovery.check_lanes(store, 2799) == []
        assert recovery.check_lanes(store, 2800) == [("worker", "nudge", 2)]


def test_idle_and_duplicate_terminal_events_are_quiet(recovery, tmp_path):
    with recovery.lane_store(tmp_path) as store:
        assert recovery.record_lane(store, "worker", "progress", 100, "") is None
        assert recovery.record_lane(store, "worker", "idle", 999, "irrelevant") is None
        assert recovery.check_lanes(store, 1000) == [("worker", "nudge", 1)]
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


def test_superseded_attempt_cannot_reset_the_replacement_watchdog(recovery, tmp_path):
    with recovery.lane_store(tmp_path) as store:
        recovery.record_lane(store, "worker", "progress", 100, "", attempt=1)
        assert recovery.check_lanes(store, 1000) == [("worker", "nudge", 1)]
        assert recovery.check_lanes(store, 1900) == [("worker", "replace", 2)]
        # The replaced attempt keeps reporting; none of it may touch attempt 2.
        recovery.record_lane(store, "worker", "progress", 2000, "", attempt=1)
        assert recovery.record_lane(store, "worker", "done", 2001, "Old result", attempt=1) is None
        assert recovery.check_lanes(store, 2800) == [("worker", "nudge", 2)]
        recovery.record_lane(store, "worker", "progress", 2900, "", attempt=2)
        assert recovery.check_lanes(store, 3700) == []
        assert recovery.record_lane(store, "worker", "done", 3701, "New", attempt=2) == "New"


def test_lane_attempt_defaults_to_current_and_cli_prints_it(checkout):
    state(checkout, "one", "x")
    env = {"LEMELY_AGENT_INITIATIVE": "one"}
    cli(checkout, "lane", "worker", "progress", extra_env=env)
    cli(checkout, "lane", "worker", "progress", "--attempt", "1", extra_env=env)
    assert cli(checkout, "lane", "worker", "done", "Fine", "--attempt", "2", extra_env=env) == ""
    assert "Fine" in cli(checkout, "lane", "worker", "done", "Fine", extra_env=env)


def test_lane_store_migrates_existing_database(recovery, tmp_path):
    import sqlite3

    with sqlite3.connect(tmp_path / "lanes.sqlite3") as old:
        old.execute(
            "CREATE TABLE lane (name TEXT PRIMARY KEY, progress REAL NOT NULL, "
            "nudged REAL, terminal TEXT)"
        )
        old.execute("INSERT INTO lane VALUES ('worker', 100, NULL, NULL)")
    with recovery.lane_store(tmp_path) as store:
        assert recovery.check_lanes(store, 1000) == [("worker", "nudge", 1)]


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_copilot_hosted_claude_hooks_do_not_double_inject(checkout, agent):
    state(checkout, "one", "Resume once")
    activate(checkout, "one")
    signal = json.dumps({"hook_event_name": "SessionStart", "session_id": "session_1"})
    copilot = {"COPILOT_CLI": "1", "COPILOT_HOOK_DIR": str(checkout / ".claude")}
    assert cli(checkout, "hook", agent, stdin=signal, extra_env=copilot) == ""
    assert "Resume once" in cli(checkout, "hook", "copilot", stdin=signal, extra_env=copilot)
    # A harness launched from a Copilot shell command has no hook marker and still injects.
    assert "Resume once" in cli(
        checkout, "hook", agent, stdin=signal, extra_env={"COPILOT_CLI": "1"}
    )
    assert "Resume once" in cli(checkout, "hook", agent, stdin=signal)


def agy_signal(**extra):
    return json.dumps(
        {"hookEventName": "PreInvocation", "conversationId": "root", "initialNumSteps": 1, **extra}
    )


@pytest.mark.parametrize("extra", [{}, {"rootConversationId": "root"}])
def test_agy_injects_for_root_with_or_without_root_id(checkout, extra):
    state(checkout, "one", "Agy state")
    activate(checkout, "one")
    assert "Agy state" in cli(checkout, "hook", "agy", stdin=agy_signal(**extra))


def test_agy_skips_child_conversations_when_root_id_is_present(checkout):
    state(checkout, "one", "Agy state")
    activate(checkout, "one")
    child = agy_signal(conversationId="child", rootConversationId="root")
    assert cli(checkout, "hook", "agy", stdin=child) == ""


def run_failed_turn(recovery, tmp_path, attempt, reset):
    with (
        patch.object(recovery, "start_turn", return_value=(1, reset)),
        patch.object(recovery, "schedule_resume", return_value=0) as schedule,
    ):
        code = recovery.run_turn(tmp_path, "one", "codex", SESSION, "Work", attempt=attempt)
    return code, schedule


def test_timed_resume_reschedules_after_another_quota_failure(recovery, tmp_path):
    reset = datetime(2026, 12, 18, 12, tzinfo=UTC)
    code, schedule = run_failed_turn(recovery, tmp_path, 1, reset)
    assert code == 1
    assert schedule.call_args.args[1:5] == ("one", "codex", SESSION, reset)
    assert schedule.call_args.kwargs == {"attempt": 1}


def test_timed_resume_stops_after_attempt_cap(recovery, tmp_path, capsys):
    reset = datetime(2026, 12, 18, 12, tzinfo=UTC)
    code, schedule = run_failed_turn(recovery, tmp_path, recovery.MAX_TIMED_RESUMES, reset)
    assert code == 1
    schedule.assert_not_called()
    assert "blocked" in capsys.readouterr().err


def test_timer_units_are_distinct_per_attempt_and_inherit_host_flag(recovery, checkout):
    reset = datetime(2026, 12, 17, 23, 45, tzinfo=UTC)
    with patch.object(recovery.shutil, "which", return_value="/usr/bin/codex"):
        first = recovery.timer_args(checkout, "codex", SESSION, reset, reset.timestamp())
        third = recovery.timer_args(checkout, "codex", SESSION, reset, reset.timestamp(), attempt=3)
    unit = next(arg for arg in first if arg.startswith("--unit="))
    assert f"{unit}-3" in third
    assert "--setenv=LEMELY_RECOVERY_HOST=1" in third


def test_timed_resume_runs_a_monitored_turn_and_counts_attempts(recovery, tmp_path):
    with recovery.lane_store(tmp_path) as store:
        assert recovery.next_resume_attempt(store, "codex", SESSION) == 1
        assert recovery.next_resume_attempt(store, "codex", SESSION) == 2
        recovery.reset_resume_attempts(store, "codex", SESSION)
        assert recovery.next_resume_attempt(store, "codex", SESSION) == 1


def test_events_without_attempt_do_not_count_after_a_replacement(recovery, tmp_path):
    with recovery.lane_store(tmp_path) as store:
        recovery.record_lane(store, "worker", "progress", 100, "")
        assert recovery.check_lanes(store, 1000) == [("worker", "nudge", 1)]
        assert recovery.check_lanes(store, 1900) == [("worker", "replace", 2)]
        recovery.record_lane(store, "worker", "progress", 2000, "")
        assert recovery.record_lane(store, "worker", "done", 2001, "Old") is None
        assert recovery.check_lanes(store, 2800) == [("worker", "nudge", 2)]


def test_replacements_are_capped_then_the_lane_is_blocked(recovery, tmp_path):
    with recovery.lane_store(tmp_path) as store:
        recovery.record_lane(store, "worker", "progress", 0, "")
        now = 0
        events = []
        for _ in range(12):
            now += recovery.STALL_SECONDS
            events += recovery.check_lanes(store, now)
        assert [event for _, event, _ in events].count("replace") == 3
        assert events[-1] == ("worker", "blocked", 4)
        assert recovery.check_lanes(store, now + 10_000) == []
        assert recovery.record_lane(store, "worker", "done", now, "Late", attempt=4) is None


def test_concurrent_watchers_emit_each_event_once(recovery, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    with recovery.lane_store(tmp_path) as store:
        recovery.record_lane(store, "worker", "progress", 100, "")

    def watch():
        with recovery.lane_store(tmp_path) as store:
            return recovery.check_lanes(store, 1000)

    with ThreadPoolExecutor(8) as pool:
        results = [event for batch in pool.map(lambda _: watch(), range(8)) for event in batch]
    assert results == [("worker", "nudge", 1)]


def test_migration_tolerates_a_concurrent_column_add(recovery):
    import sqlite3

    class Racing:
        def execute(self, sql, *args):
            if sql.startswith("PRAGMA"):
                return []
            raise sqlite3.OperationalError("duplicate column name: attempt")

    recovery.add_attempt_column(Racing())


def systemctl_double(active, fail_stop=()):
    calls = []

    def fake(command, check=False, **_):
        calls.append(command)
        unit = command[-1]
        if command[2] == "is-active":
            return subprocess.CompletedProcess(command, active.get(unit, 3))
        return subprocess.CompletedProcess(command, 1 if unit in fail_stop else 0)

    return fake, calls


def test_cancel_stops_every_attempt_timer_and_running_service(recovery):
    names = {recovery.timer_unit("codex", SESSION, n) for n in (0, 3)}
    active = {f"{unit}.timer": 0 for unit in names} | {
        f"{recovery.timer_unit('codex', SESSION, 3)}.service": 0
    }
    fake, calls = systemctl_double(active)
    with (
        patch.object(recovery.shutil, "which", return_value="/usr/bin/systemctl"),
        patch.object(recovery.subprocess, "run", side_effect=fake),
    ):
        assert recovery.cancel_timer("codex", SESSION) == 0
        timers_only = [c[-1] for c in calls if c[2] == "stop"]
        calls.clear()
        assert recovery.cancel_timer("codex", SESSION, services=True) == 0
    assert sorted(timers_only) == sorted(f"{unit}.timer" for unit in names)
    stopped = [c[-1] for c in calls if c[2] == "stop"]
    assert len(stopped) == 3
    assert any(unit.endswith(".service") for unit in stopped)


def test_cancel_reports_stop_and_inspection_failures(recovery, capsys):
    timer = recovery.timer_unit("codex", SESSION, 1) + ".timer"
    fake, calls = systemctl_double({timer: 0}, fail_stop={timer})
    with (
        patch.object(recovery.shutil, "which", return_value="/usr/bin/systemctl"),
        patch.object(recovery.subprocess, "run", side_effect=fake),
    ):
        assert recovery.cancel_timer("codex", SESSION) == 1
    assert len([c for c in calls if c[2] == "is-active"]) == recovery.MAX_TIMED_RESUMES + 1
    unit = recovery.timer_unit("codex", SESSION, 2) + ".timer"
    fake, _ = systemctl_double({unit: 1})
    with (
        patch.object(recovery.shutil, "which", return_value="/usr/bin/systemctl"),
        patch.object(recovery.subprocess, "run", side_effect=fake),
    ):
        assert recovery.cancel_timer("codex", SESSION) == 1
    assert "could not inspect" in capsys.readouterr().err


def test_cancel_during_a_timed_resume_blocks_the_next_reschedule(recovery, tmp_path):
    reset = datetime(2026, 12, 18, 12, tzinfo=UTC)
    with recovery.lane_store(tmp_path) as store:
        assert recovery.next_resume_attempt(store, "codex", SESSION) == 1

    def cancel_while_running(*_, **__):
        with patch.object(recovery, "cancel_timer", return_value=0):
            assert recovery.cancel_chain(tmp_path, "codex", SESSION) == 0
        return 1, reset

    with (
        patch.object(recovery, "start_turn", side_effect=cancel_while_running),
        patch.object(recovery, "schedule_resume", return_value=0) as schedule,
    ):
        code = recovery.run_turn(
            tmp_path, "one", "codex", SESSION, "Work", attempt=1, state_dir=tmp_path
        )
    assert code == 1
    schedule.assert_not_called()
    with recovery.lane_store(tmp_path) as store:
        # A timer that still fires after the cancel must not run a turn.
        assert recovery.next_resume_attempt(store, "codex", SESSION) > recovery.MAX_TIMED_RESUMES


def test_chain_reschedules_only_while_it_is_current(recovery, tmp_path):
    reset = datetime(2026, 12, 18, 12, tzinfo=UTC)
    with recovery.lane_store(tmp_path) as store:
        recovery.next_resume_attempt(store, "codex", SESSION)
    with (
        patch.object(recovery, "start_turn", return_value=(1, reset)),
        patch.object(recovery, "schedule_resume", return_value=0) as schedule,
    ):
        recovery.run_turn(tmp_path, "one", "codex", SESSION, "W", attempt=1, state_dir=tmp_path)
        assert schedule.call_count == 1
        recovery.run_turn(tmp_path, "one", "codex", SESSION, "W", attempt=0, state_dir=tmp_path)
        assert schedule.call_count == 1


def run_main(recovery, monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["recovery", *argv])
    return recovery.main()


def test_quota_takes_the_lock_cancels_timers_and_resets_the_count(
    recovery, checkout, monkeypatch, capsys
):
    path = state(checkout, "one", "x")
    monkeypatch.chdir(checkout)
    monkeypatch.setenv("LEMELY_AGENT_INITIATIVE", "one")
    with recovery.lane_store(path.parent) as store:
        recovery.next_resume_attempt(store, "codex", SESSION)
        recovery.next_resume_attempt(store, "codex", SESSION)
    order = []
    with (
        patch.object(
            recovery, "cancel_timer", side_effect=lambda *a, **k: order.append("cancel") or 0
        ),
        patch.object(
            recovery, "schedule_resume", side_effect=lambda *a, **k: order.append("schedule") or 0
        ),
    ):
        args = ("quota", "codex", SESSION, "2026-12-18T12:00:00+00:00")
        assert run_main(recovery, monkeypatch, *args) == 0
        assert order == ["cancel", "schedule"]
        with recovery.lane_store(path.parent) as store:
            assert recovery.next_resume_attempt(store, "codex", SESSION) == 1
        with recovery.session_lock(path.parent, "codex", SESSION):
            assert run_main(recovery, monkeypatch, *args) == 1
    assert "already running" in capsys.readouterr().err


def test_agent_children_never_inherit_the_host_flag(recovery, tmp_path, monkeypatch):
    monkeypatch.setenv("LEMELY_RECOVERY_HOST", "1")
    with patch.object(recovery, "start_turn", return_value=(0, None)) as start:
        recovery.run_turn(tmp_path, "one", "codex", SESSION, "W", attempt=1)
        assert "LEMELY_RECOVERY_HOST" not in start.call_args.kwargs["env"]
        recovery.run_turn(tmp_path, "one", "codex", SESSION, "W")
        assert "LEMELY_RECOVERY_HOST" not in start.call_args.kwargs["env"]


def test_resume_child_does_not_inherit_the_host_flag(recovery, checkout, monkeypatch):
    state(checkout, "one", "x")
    monkeypatch.chdir(checkout)
    monkeypatch.setenv("LEMELY_AGENT_INITIATIVE", "one")
    monkeypatch.setenv("LEMELY_RECOVERY_HOST", "1")
    real = subprocess.run
    launched = []

    def fake(command, **kwargs):
        if command[0] != "claude":
            return real(command, **kwargs)
        launched.append(kwargs)
        return subprocess.CompletedProcess(command, 0)

    with patch.object(recovery.subprocess, "run", side_effect=fake):
        assert run_main(recovery, monkeypatch, "resume", "claude", SESSION) == 0
    assert "LEMELY_RECOVERY_HOST" not in launched[0]["env"]


def test_old_infinite_nudge_rows_become_blocked_and_watch_ends(recovery, tmp_path):
    import sqlite3

    with sqlite3.connect(tmp_path / "lanes.sqlite3") as old:
        old.execute(
            "CREATE TABLE lane (name TEXT PRIMARY KEY, progress REAL NOT NULL, "
            "nudged REAL, terminal TEXT)"
        )
        old.execute("INSERT INTO lane VALUES ('worker', 100, ?, NULL)", (float("inf"),))
    with recovery.lane_store(tmp_path) as store:
        assert store.execute("SELECT terminal FROM lane").fetchone() == ("blocked",)
        assert recovery.check_lanes(store, 10_000) == []
        assert store.execute("SELECT 1 FROM lane WHERE terminal IS NULL").fetchone() is None


def test_cancel_commits_tombstone_before_stopping_and_sweeps_timers_again(recovery, tmp_path):
    order = []
    real = recovery.lane_store

    def probe(directory):
        order.append("open")
        return real(directory)

    def stop(agent, session, *, services=False):
        # The tombstone is already committed, so a second connection can read it.
        with real(tmp_path) as other:
            order.append(("stop", services, recovery.resume_attempts(other, agent, session)))
        return 0

    with (
        patch.object(recovery, "lane_store", side_effect=probe),
        patch.object(recovery, "cancel_timer", side_effect=stop),
    ):
        assert recovery.cancel_chain(tmp_path, "codex", SESSION) == 0
    stops = [item for item in order if item != "open"]
    assert stops == [("stop", True, recovery.CANCELED), ("stop", False, recovery.CANCELED)]


def test_lane_store_waits_for_a_busy_writer(recovery, tmp_path):
    with (
        patch.object(recovery.sqlite3, "connect", wraps=recovery.sqlite3.connect) as connect,
        recovery.lane_store(tmp_path),
    ):
        pass
    assert connect.call_args.kwargs["timeout"] >= 30
