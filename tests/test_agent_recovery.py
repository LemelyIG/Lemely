# Allowlisted local CLI fixtures executed without a shell.
# ruff: noqa: S603, S607

import json
import os
import shutil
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
# The harness running these tests exposes its own session; keep the CLI hermetic.
SESSION_VARS = (
    "CLAUDE_CODE_SESSION_ID",
    "CODEX_THREAD_ID",
    "OPENCODE_SESSION_ID",
    "ANTIGRAVITY_CONVERSATION_ID",
    "LEMELY_AGENT_INITIATIVE",
)


def hermetic(extra=None):
    scrubbed = dict(os.environ)
    for name in SESSION_VARS:
        scrubbed.pop(name, None)
    return {**scrubbed, **(extra or {})}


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


def bind(checkout, initiative, agent="claude", session="s1"):
    path = checkout / ".superpowers/sdd/.bindings" / agent / session
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(initiative + "\n")
    return path


def activate(checkout, initiative):
    (checkout / ".superpowers/sdd/ACTIVE").write_text(initiative + "\n")


def cli(checkout, *args, stdin=None, extra_env=None):
    env = hermetic(extra_env)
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
    bind(checkout, "one", agent, "s1")
    signal = json.dumps(
        {
            "cwd": str(checkout),
            "hook_event_name": "SessionStart",
            "source": "compact",
            "session_id": "s1",
        }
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


def test_copilot_is_gone(checkout):
    state(checkout, "one", "x")
    bind(checkout, "one", "claude", "s1")
    with pytest.raises(subprocess.CalledProcessError):
        cli(checkout, "hook", "copilot", stdin=json.dumps({"session_id": "s1"}))


def test_agy_reinjects_on_state_change_or_trajectory_shrink(checkout):
    path = state(checkout, "one", "Initial")
    bind(checkout, "one", "agy", "session_1")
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


def test_session_lock_prevents_competing_recovery_turns(recovery, tmp_path):
    with (
        recovery.session_lock(tmp_path, "codex", SESSION),
        pytest.raises(ValueError, match="already running"),
        recovery.session_lock(tmp_path, "codex", SESSION.upper()),
    ):
        pytest.fail("a competing turn acquired the same lock")


def test_hooks_require_a_bound_initiative(checkout):
    state(checkout, "one", "This initiative is unbound")
    signal = json.dumps(
        {"hook_event_name": "SessionStart", "source": "startup", "session_id": "s1"}
    )
    env = {"CLAUDE_CODE_SESSION_ID": "s1"}
    assert unbound(cli(checkout, "hook", "claude", stdin=signal))
    assert HINT in cli(checkout, "context", "--active", extra_env=env)
    assert "This initiative is unbound" not in cli(checkout, "context", "--active", extra_env=env)
    bind(checkout, "one", "claude", "s1")
    assert "This initiative is unbound" in cli(checkout, "context", "--active", extra_env=env)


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


def agy_signal(**extra):
    return json.dumps(
        {"hookEventName": "PreInvocation", "conversationId": "root", "initialNumSteps": 1, **extra}
    )


@pytest.mark.parametrize("extra", [{}, {"rootConversationId": "root"}])
def test_agy_injects_for_root_with_or_without_root_id(checkout, extra):
    state(checkout, "one", "Agy state")
    bind(checkout, "one", "agy", "root")
    assert "Agy state" in cli(checkout, "hook", "agy", stdin=agy_signal(**extra))


def test_agy_skips_child_conversations_when_root_id_is_present(checkout):
    state(checkout, "one", "Agy state")
    bind(checkout, "one", "agy", "root")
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


# --- session bindings (replace the shared main-checkout ACTIVE marker) ---


def session_start(session=None, **extra):
    payload = {"hook_event_name": "SessionStart", "source": "startup", **extra}
    if session:
        payload["session_id"] = session
    return json.dumps(payload)


HINT = "not bound to an initiative"


def unbound(output):
    """True for the one-line hint an unbound main-checkout session gets, and no state."""
    text = injected(output)
    return text.startswith("Lemely:") and HINT in text and "\n" not in text


def injected(output):
    return json.loads(output)["hookSpecificOutput"]["additionalContext"] if output else ""


def linked_worktree(checkout, name="lane"):
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(checkout)]
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "init"], check=True)
    path = checkout.parent / f"{checkout.name}-{name}"
    subprocess.run([*git, "worktree", "add", "-q", "-b", name, str(path)], check=True)
    return path


def test_two_leads_in_the_main_checkout_each_get_their_own_state(checkout):
    state(checkout, "one", "State of initiative one")
    state(checkout, "two", "State of initiative two")
    bind(checkout, "one", "claude", "lead-1")
    bind(checkout, "two", "claude", "lead-2")
    first = injected(cli(checkout, "hook", "claude", stdin=session_start("lead-1")))
    second = injected(cli(checkout, "hook", "claude", stdin=session_start("lead-2")))
    assert "State of initiative one" in first and "initiative two" not in first
    assert "State of initiative two" in second and "initiative one" not in second


def test_unbound_session_in_the_main_checkout_gets_no_injection(checkout):
    state(checkout, "one", "State of initiative one")
    state(checkout, "two", "State of initiative two")
    bind(checkout, "one", "claude", "lead-1")
    activate(checkout, "two")  # a legacy shared marker must never leak into another session
    assert unbound(cli(checkout, "hook", "claude", stdin=session_start("stranger")))
    assert unbound(cli(checkout, "hook", "claude", stdin=session_start()))
    assert unbound(cli(checkout, "hook", "codex", stdin=session_start("lead-1")))
    env = {"CLAUDE_CODE_SESSION_ID": "stranger"}
    assert "State of initiative" not in cli(checkout, "context", "--active", extra_env=env)


def test_a_single_initiative_is_not_injected_into_an_unbound_main_session(checkout):
    state(checkout, "only", "The only initiative")
    assert unbound(cli(checkout, "hook", "claude", stdin=session_start("s9")))


def test_binding_is_per_agent(checkout):
    state(checkout, "one", "State one")
    bind(checkout, "one", "claude", "shared-id")
    assert "State one" in injected(
        cli(checkout, "hook", "claude", stdin=session_start("shared-id"))
    )
    assert unbound(cli(checkout, "hook", "codex", stdin=session_start("shared-id")))


def test_hook_falls_back_to_the_agents_session_env(checkout):
    state(checkout, "one", "State one")
    bind(checkout, "one", "codex", "thread-1")
    out = cli(
        checkout, "hook", "codex", stdin=session_start(), extra_env={"CODEX_THREAD_ID": "thread-1"}
    )
    assert "State one" in injected(out)


def test_explicit_selection_beats_binding_and_flag_beats_env(checkout):
    state(checkout, "one", "State one")
    state(checkout, "two", "State two")
    state(checkout, "three", "State three")
    bind(checkout, "one", "claude", "s1")
    env = {"CLAUDE_CODE_SESSION_ID": "s1", "LEMELY_AGENT_INITIATIVE": "two"}
    assert "State two" in cli(checkout, "context", "--active", extra_env=env)
    assert "State three" in cli(checkout, "--initiative", "three", "context", extra_env=env)
    env.pop("LEMELY_AGENT_INITIATIVE")
    assert "State one" in cli(checkout, "context", "--active", extra_env=env)


def test_agy_children_resolve_the_root_conversations_binding(recovery):
    child = {"conversationId": "child", "rootConversationId": "root"}
    assert recovery.session_keys("agy", child, {}) == [("agy", "root")]
    assert recovery.session_keys("agy", {"conversationId": "solo"}, {}) == [("agy", "solo")]


def test_agy_session_env_is_the_conversation_id(recovery):
    env = {"ANTIGRAVITY_CONVERSATION_ID": "c1", "CODEX_THREAD_ID": "t1"}
    assert recovery.session_keys(None, {}, env) == [("codex", "t1"), ("agy", "c1")]


def test_active_marker_still_selects_the_lane_in_a_linked_worktree(checkout):
    lane = linked_worktree(checkout)
    state(lane, "lane-init", "Lane state")
    activate(lane, "lane-init")
    assert "Lane state" in cli(lane, "context", "--active")
    out = cli(lane, "hook", "claude", stdin=session_start("any"))
    assert "Lane state" in injected(out)


def test_binding_beats_the_marker_in_a_linked_worktree(checkout):
    lane = linked_worktree(checkout)
    state(lane, "lane-init", "Lane state")
    state(checkout, "lead-init", "Lead state")
    activate(lane, "lane-init")
    bind(checkout, "lead-init", "claude", "s1")
    assert "Lead state" in injected(cli(lane, "hook", "claude", stdin=session_start("s1")))


def test_main_checkout_marker_is_ignored(checkout):
    state(checkout, "one", "State one")
    activate(checkout, "one")
    out = cli(checkout, "context", "--active")
    assert HINT in out and "State one" not in out


def test_symlinked_binding_or_directory_is_rejected(checkout, tmp_path_factory):
    state(checkout, "one", "State one")
    outside = tmp_path_factory.mktemp("outside")
    (outside / "target").write_text("one\n")
    link = checkout / ".superpowers/sdd/.bindings/claude/s1"
    link.parent.mkdir(parents=True)
    link.symlink_to(outside / "target")
    assert unbound(cli(checkout, "hook", "claude", stdin=session_start("s1")))
    link.unlink()
    link.parent.rmdir()
    link.parent.symlink_to(outside, target_is_directory=True)
    (outside / "s1").write_text("one\n")
    assert unbound(cli(checkout, "hook", "claude", stdin=session_start("s1")))


def test_binding_to_a_missing_or_invalid_initiative_injects_nothing(checkout):
    bind(checkout, "ghost", "claude", "s1")
    bind(checkout, "../etc", "claude", "s2")
    assert cli(checkout, "hook", "claude", stdin=session_start("s1")) == ""
    assert cli(checkout, "hook", "claude", stdin=session_start("s2")) == ""


def test_bind_unbind_and_list_round_trip(checkout):
    state(checkout, "one", "State one")
    env = {"CLAUDE_CODE_SESSION_ID": "s1"}
    cli(checkout, "bind", "one", extra_env=env)
    assert (checkout / ".superpowers/sdd/.bindings/claude/s1").read_text().strip() == "one"
    listing = cli(checkout, "bindings")
    assert "claude" in listing and "s1" in listing and "one" in listing
    assert "State one" in injected(cli(checkout, "hook", "claude", stdin=session_start("s1")))
    cli(checkout, "unbind", extra_env=env)
    assert not (checkout / ".superpowers/sdd/.bindings/claude/s1").exists()
    assert cli(checkout, "bindings") == ""
    assert unbound(cli(checkout, "hook", "claude", stdin=session_start("s1")))
    cli(checkout, "unbind", extra_env=env)  # idempotent


def test_bind_takes_explicit_agent_and_session(checkout):
    state(checkout, "one", "State one")
    cli(checkout, "bind", "one", "--agent", "agy", "--session", "conv-1")
    assert (checkout / ".superpowers/sdd/.bindings/agy/conv-1").is_file()
    cli(checkout, "unbind", "--agent", "agy", "--session", "conv-1")
    assert not (checkout / ".superpowers/sdd/.bindings/agy/conv-1").exists()


def test_bind_rebinds_in_place(checkout):
    state(checkout, "one", "State one")
    state(checkout, "two", "State two")
    env = {"CODEX_THREAD_ID": "t1"}
    cli(checkout, "bind", "one", extra_env=env)
    cli(checkout, "bind", "two", extra_env=env)
    assert "State two" in cli(checkout, "context", "--active", extra_env=env)


@pytest.mark.parametrize(
    "args, env",
    [
        (["bind", "ghost"], {"CLAUDE_CODE_SESSION_ID": "s1"}),  # unknown initiative
        (["bind", "one"], {}),  # no session id anywhere
        (["bind", "one", "--session", "bad/../id", "--agent", "claude"], {}),
        (["bind", "one"], {"CLAUDE_CODE_SESSION_ID": "s1", "CODEX_THREAD_ID": "t1"}),  # ambiguous
    ],
)
def test_bind_refuses_unusable_input(checkout, args, env):
    state(checkout, "one", "State one")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=checkout,
        env=hermetic(env),
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1 and "recovery:" in result.stderr
    assert not (checkout / ".superpowers/sdd/.bindings").exists()


def test_binding_from_a_linked_worktree_lands_in_the_main_checkout(checkout):
    lane = linked_worktree(checkout)
    state(checkout, "lane-init", "Lane state")
    cli(lane, "bind", "lane-init", "--agent", "claude", "--session", "s1")
    assert (checkout / ".superpowers/sdd/.bindings/claude/s1").is_file()
    assert not (lane / ".superpowers/sdd/.bindings").exists()
    assert "Lane state" in cli(
        lane, "context", "--active", extra_env={"CLAUDE_CODE_SESSION_ID": "s1"}
    )


def test_operational_commands_resolve_the_initiative_from_the_binding(checkout):
    state(checkout, "one", "State one")
    bind(checkout, "one", "codex", "t1")
    env = {"CODEX_THREAD_ID": "t1"}
    cli(checkout, "lane", "worker", "progress", extra_env=env)
    assert (checkout / ".superpowers/sdd/one/lanes.sqlite3").is_file()


def test_resume_commands_look_up_the_target_sessions_binding(recovery, checkout):
    state(checkout, "one", "State one")
    bind(checkout, "one", "codex", SESSION)
    keys = recovery.session_keys("codex", {}, {}, SESSION)
    assert keys[0] == ("codex", SESSION)
    path = recovery.state_path(checkout, None, active=True, sessions=keys)
    assert path.parent.name == "one"


def test_binding_use_refreshes_its_mtime(checkout):
    state(checkout, "one", "State one")
    path = bind(checkout, "one", "claude", "s1")
    os.utime(path, (1_000_000, 1_000_000))
    cli(checkout, "hook", "claude", stdin=session_start("s1"))
    assert path.stat().st_mtime > 1_000_000


# --- review round 1: harness precedence, agy subagents, hint, prune, bind safety ---


def test_explicit_harness_wins_when_a_session_is_nested_in_another(checkout):
    state(checkout, "one", "State of claude's initiative")
    state(checkout, "two", "State of opencode's initiative")
    bind(checkout, "one", "claude", "c1")
    bind(checkout, "two", "opencode", "o1")
    env = {"CLAUDE_CODE_SESSION_ID": "c1", "OPENCODE_SESSION_ID": "o1"}
    # An OpenCode session started from a Claude shell sees both variables.
    out = cli(checkout, "--agent", "opencode", "context", "--active", extra_env=env)
    assert "opencode's initiative" in out and "claude's" not in out
    out = cli(checkout, "--agent", "claude", "context", "--active", extra_env=env)
    assert "claude's initiative" in out and "opencode's" not in out
    # Only the named harness's id counts: no OpenCode id means unbound, not Claude's state.
    only_claude = {"CLAUDE_CODE_SESSION_ID": "c1"}
    out = cli(checkout, "--agent", "opencode", "context", "--active", extra_env=only_claude)
    assert HINT in out and "claude's initiative" not in out
    # The same holds for an agy shell and for other commands.
    agy = {"ANTIGRAVITY_CONVERSATION_ID": "a1", "OPENCODE_SESSION_ID": "o1"}
    out = cli(checkout, "--agent", "opencode", "context", "--active", extra_env=agy)
    assert "opencode's initiative" in out
    cli(checkout, "--agent", "opencode", "lane", "worker", "progress", extra_env=env)
    assert (checkout / ".superpowers/sdd/two/lanes.sqlite3").is_file()
    assert not (checkout / ".superpowers/sdd/one/lanes.sqlite3").exists()


def test_agy_hook_records_subagents_and_bind_refuses_them(checkout):
    state(checkout, "one", "State one")
    child = agy_signal(conversationId="child", rootConversationId="root")
    cli(checkout, "hook", "agy", stdin=child)
    for args, env in (
        (["bind", "one"], {"ANTIGRAVITY_CONVERSATION_ID": "child"}),
        (["bind", "one", "--agent", "agy", "--session", "child"], {}),
        (["unbind", "--agent", "agy", "--session", "child"], {}),
    ):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=checkout,
            env=hermetic(env),
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode == 1
        assert "subagent conversation of root" in result.stderr
        assert "LEMELY_AGENT_INITIATIVE" in result.stderr
    assert not (checkout / ".superpowers/sdd/.bindings/agy/child").exists()
    cli(checkout, "bind", "one", "--agent", "agy", "--session", "root")
    assert (checkout / ".superpowers/sdd/.bindings/agy/root").is_file()
    # The child resolves the root's binding through its payload.
    assert "State one" in cli(
        checkout,
        "--agent",
        "agy",
        "context",
        "--active",
        extra_env={"ANTIGRAVITY_CONVERSATION_ID": "root"},
    )


def test_unbound_main_session_gets_one_line_hint_listing_open_initiatives(checkout):
    assert cli(checkout, "hook", "claude", stdin=session_start("s1")) == ""
    state(checkout, "alpha", "Alpha state")
    state(checkout, "beta", "Beta state")
    text = injected(cli(checkout, "hook", "claude", stdin=session_start("s1")))
    assert "recovery bind <initiative>" in text and "alpha" in text and "beta" in text
    assert "\n" not in text and "Alpha state" not in text
    plain = cli(checkout, "context", "--active", extra_env={"CLAUDE_CODE_SESSION_ID": "s1"})
    assert plain.strip() == text


def test_hint_is_valid_agy_json_and_not_repeated(checkout):
    state(checkout, "alpha", "Alpha state")
    first = json.loads(cli(checkout, "hook", "agy", stdin=agy_signal()))
    message = first["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "recovery bind" in message and "alpha" in message
    assert cli(checkout, "hook", "agy", stdin=agy_signal()) == ""
    bind(checkout, "alpha", "agy", "root")
    assert "Alpha state" in cli(checkout, "hook", "agy", stdin=agy_signal())


def test_no_hint_in_linked_worktrees_or_with_an_explicit_missing_initiative(checkout):
    state(checkout, "alpha", "Alpha state")
    lane = linked_worktree(checkout)
    assert cli(lane, "hook", "claude", stdin=session_start("s1")) == ""
    env = {"LEMELY_AGENT_INITIATIVE": "ghost"}
    assert cli(checkout, "hook", "claude", stdin=session_start("s1"), extra_env=env) == ""


def test_prune_removes_idle_bindings_and_those_without_state(checkout):
    state(checkout, "one", "State one")
    fresh = bind(checkout, "one", "claude", "fresh")
    idle = bind(checkout, "one", "claude", "idle")
    gone = bind(checkout, "ghost", "codex", "gone")
    bad = bind(checkout, "../etc", "codex", "bad")
    os.utime(idle, (1_000_000, 1_000_000))
    old = idle.stat().st_mtime
    listing = cli(checkout, "bindings")
    assert "idle" in listing and idle.stat().st_mtime == old  # listing never refreshes
    out = cli(checkout, "bindings", "--prune")
    assert fresh.exists() and not idle.exists() and not gone.exists() and not bad.exists()
    assert "idle" in out and "state gone" in out and "invalid" in out
    assert "fresh" not in out
    assert cli(checkout, "bindings", "--prune") == ""


def test_bind_checks_symlinks_before_creating_anything(checkout, tmp_path_factory):
    state(checkout, "one", "State one")
    outside = tmp_path_factory.mktemp("outside")
    root = checkout / ".superpowers/sdd/.bindings"
    root.symlink_to(outside, target_is_directory=True)
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "bind", "one", "--agent", "claude", "--session", "s1"],
        cwd=checkout,
        env=hermetic(),
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1 and "symlink" in result.stderr
    assert list(outside.iterdir()) == []
    root.unlink()
    root.mkdir()
    (root / "claude").symlink_to(outside, target_is_directory=True)
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "bind", "one", "--agent", "claude", "--session", "s1"],
        cwd=checkout,
        env=hermetic(),
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1 and list(outside.iterdir()) == []


def test_bind_requires_state_in_the_main_checkout(checkout):
    lane = linked_worktree(checkout)
    state(lane, "lane-only", "Lane state")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "bind", "lane-only", "--agent", "claude", "--session", "s1"],
        cwd=lane,
        env=hermetic(),
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1 and "main checkout" in result.stderr
    assert not (checkout / ".superpowers/sdd/.bindings").exists()


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_opencode_plugin_forwards_its_session_and_names_its_harness():
    script = SCRIPT.parents[2] / "tests/test_recovery_opencode_plugin.mjs"
    done = subprocess.run(["node", str(script)], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


def test_prune_skips_directories_and_keeps_going(checkout):
    state(checkout, "one", "State one")
    (checkout / ".superpowers/sdd/.bindings/claude/a-directory").mkdir(parents=True)
    idle = bind(checkout, "one", "claude", "z-idle")
    os.utime(idle, (1_000_000, 1_000_000))
    dangling = checkout / ".superpowers/sdd/.bindings/claude/dangling"
    dangling.symlink_to(checkout / "nowhere")
    out = cli(checkout, "bindings", "--prune")
    assert "z-idle" in out and "dangling" in out and "a-directory" not in out
    assert (checkout / ".superpowers/sdd/.bindings/claude/a-directory").is_dir()
    assert not idle.exists() and not dangling.is_symlink()


def test_bind_and_unbind_honour_the_top_level_agent(checkout):
    state(checkout, "one", "State one")
    env = {"OPENCODE_SESSION_ID": "o1", "CLAUDE_CODE_SESSION_ID": "c1"}
    cli(checkout, "--agent", "opencode", "bind", "one", extra_env=env)
    assert (checkout / ".superpowers/sdd/.bindings/opencode/o1").is_file()
    assert not (checkout / ".superpowers/sdd/.bindings/claude").exists()
    cli(checkout, "--agent", "opencode", "unbind", extra_env=env)
    assert not (checkout / ".superpowers/sdd/.bindings/opencode/o1").exists()
    # The subcommand's own flag still wins.
    cli(checkout, "--agent", "opencode", "bind", "one", "--agent", "claude", extra_env=env)
    assert (checkout / ".superpowers/sdd/.bindings/claude/c1").is_file()
