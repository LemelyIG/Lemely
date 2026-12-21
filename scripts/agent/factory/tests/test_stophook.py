"""Exercise the Stop hook through its native JSON CLI."""

import json
import os
import subprocess
import sys
import time
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.agent.factory import db, spool_write

RECOVERY = Path(__file__).resolve().parents[2] / "recovery"
AGENTS = ("claude", "codex", "agy", "opencode")
COMPOUND = "Record any reusable lesson per the compound step, then stop."
GATE = "The lane gate failed. Fix the failures, then run the gate again."
KEEP_GOING = "Continue with the next step recorded in STATE.md."


class StopHookTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "repo"
        self.lane = self.root / "lane"
        self.spool = self.root / "spool"
        self.store = self.root / "database" / "factory.db"
        self.calls = self.root / "gate-calls"
        self.variables = dict(
            PATH=os.defpath,
            LEMELY_FACTORY_ROOT=str(self.repo),
            LEMELY_FACTORY_EXTRA_ROOTS=str(self.lane),
            LEMELY_FACTORY_STATE=str(self.store.parent),
            LEMELY_SPOOL_DIR=str(self.spool),
            LEMELY_AGENT_INITIATIVE="test-initiative",
            TEST_GATE_CALLS=str(self.calls),
        )
        self.repo.mkdir()
        self.git("init", "-q")
        gate = self.repo / "scripts" / "check.sh"
        gate.parent.mkdir()
        gate.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$1" >> "$TEST_GATE_CALLS"\nexit "${TEST_GATE_STATUS:-0}"\n'
        )
        gate.chmod(0o755)
        self.git("add", "scripts/check.sh")
        self.git(
            "-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "fixture"
        )
        self.git("worktree", "add", "-q", "-b", "test-lane", str(self.lane))
        self.state = self.repo / ".superpowers/sdd/test-initiative/STATE.md"
        self.state.parent.mkdir(parents=True)
        self.state.write_text("# State\n\n## Next step\n")
        with closing(db.connect(self.store)):
            pass

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.repo, capture_output=True, check=True)

    def hook(
        self, agent: str, *, cwd: Path | None = None, expected: str | None = None, **extra: object
    ) -> None:
        cwd = cwd or self.repo
        key = {"agy": "conversationId", "opencode": "sessionID"}.get(agent, "session_id")
        payload = {key: "test-session", **extra}
        if agent != "agy":
            payload["cwd"] = str(cwd)
        result = self.raw(agent, json.dumps(payload), cwd)
        if expected is None:
            self.assertEqual(result, "{}" if agent == "agy" else "")
        elif agent == "agy":
            self.assertEqual(json.loads(result), {"decision": "continue", "message": expected})
        elif agent == "opencode":
            self.assertEqual(json.loads(result), {"message": expected})
        else:
            self.assertEqual(json.loads(result), {"decision": "block", "reason": expected})

    def raw(self, agent: str, raw: str, cwd: Path | None = None) -> str:
        result = subprocess.run(
            [sys.executable, str(RECOVERY), "stop-hook", agent],
            cwd=cwd or self.repo,
            env=self.variables,
            input=raw,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return result.stdout.strip()

    def events(self) -> list[dict]:
        return [json.loads(path.read_text()) for path in self.spool.glob("*.json")]

    def next_step(self, turn: int) -> None:
        self.state.write_text(f"## Next step\n\n- Continue fixture turn {turn}.\n\n## Notes\n")

    def test_compound_once_per_conversation_even_when_reentered(self) -> None:
        for agent in AGENTS:
            with self.subTest(agent=agent):
                flag = "continuationActive" if agent == "agy" else "stop_hook_active"
                self.hook(agent, expected=COMPOUND, **{flag: True})
                self.next_step(1)
                self.hook(agent, **{flag: True})
                self.hook(agent)
                self.state.write_text("## Next step\n\n## Notes\nUnrelated section.\n")
        self.assertEqual(self.events(), [])

    def test_gate_checks_changed_lanes_and_stops_after_three_retries(self) -> None:
        self.variables["TEST_GATE_STATUS"] = "1"
        edited = self.lane / "changed.txt"
        edited.write_text("first")
        self.hook("claude", cwd=self.lane, expected=GATE)
        self.hook("claude", cwd=self.lane, expected=GATE, stop_hook_active=True)
        self.hook("claude", cwd=self.lane, expected=GATE, stop_hook_active=True)
        self.hook("claude", cwd=self.lane, stop_hook_active=True)
        self.hook("claude", cwd=self.lane, stop_hook_active=True)
        self.assertEqual(self.calls.read_text().splitlines(), ["--fast"])
        self.assertEqual([event["kind"] for event in self.events()], ["stop.noprogress"])

    def test_new_failing_tree_gets_its_own_three_retries(self) -> None:
        self.variables["TEST_GATE_STATUS"] = "1"
        edited = self.lane / "changed.txt"
        for tree in ("first", "second"):
            edited.write_text(tree)
            for _ in range(3):
                self.hook("claude", cwd=self.lane, expected=GATE, stop_hook_active=True)
            self.hook("claude", cwd=self.lane, stop_hook_active=True)
            self.hook("claude", cwd=self.lane, stop_hook_active=True)
        self.assertEqual(self.calls.read_text().splitlines(), ["--fast"] * 2)
        kinds = [event["kind"] for event in self.events()]
        self.assertEqual(kinds, ["stop.noprogress"] * 2)

    def test_passing_gate_resets_retries(self) -> None:
        edited = self.lane / "changed.txt"
        self.variables["TEST_GATE_STATUS"] = "1"
        for turn in range(3):
            edited.write_text(str(turn))
            self.hook("claude", cwd=self.lane, expected=GATE, stop_hook_active=turn > 0)
        self.variables["TEST_GATE_STATUS"] = "0"
        edited.write_text("fixed")
        self.hook("claude", cwd=self.lane, expected=COMPOUND, stop_hook_active=True)
        self.variables["TEST_GATE_STATUS"] = "1"
        for turn in range(3):
            edited.write_text(f"again {turn}")
            self.hook("claude", cwd=self.lane, expected=GATE, stop_hook_active=True)

    def test_reentered_keep_going_stops_after_five(self) -> None:
        self.next_step(0)
        self.hook("codex", expected=COMPOUND)
        for turn in range(1, 7):
            self.next_step(turn)
            self.hook("codex", expected=KEEP_GOING if turn <= 5 else None, stop_hook_active=True)

    def test_compound_needs_initiative_state_or_lane(self) -> None:
        del self.variables["LEMELY_AGENT_INITIATIVE"]
        self.hook("claude")
        self.hook("agy", expected=COMPOUND, cwd=self.lane, workspacePaths=[str(self.lane)])
        self.variables["LEMELY_AGENT_INITIATIVE"] = "test-initiative"
        self.hook("agy", rootConversationId="test-root")

    def test_passed_gate_falls_through_and_main_checkout_skips_gate(self) -> None:
        (self.repo / "changed.txt").write_text("main")
        self.hook("codex", expected=COMPOUND)
        self.assertFalse(self.calls.exists())
        (self.lane / "changed.txt").write_text("lane")
        self.hook("codex", cwd=self.lane)
        self.assertEqual(self.calls.read_text().splitlines(), ["--fast"])

    def test_progress_cap_is_shared_by_initiative(self) -> None:
        self.next_step(0)
        for agent in ("codex", "opencode"):
            self.hook(agent, expected=COMPOUND)
        for turn, agent in enumerate(("codex", "opencode") * 3, start=1):
            self.next_step(turn)
            self.hook(agent, expected=KEEP_GOING if turn <= 5 else None)

    def test_two_unchanged_automated_turns_emit_one_breaker_hint(self) -> None:
        for agent, flag in (("agy", "continuationActive"), ("codex", "stop_hook_active")):
            with self.subTest(agent=agent):
                self.next_step(0)
                self.hook(agent, expected=COMPOUND)
                self.next_step(1)
                self.hook(agent, expected=KEEP_GOING)
                self.hook(agent, **{flag: True})
                self.assertEqual(self.events(), [])
                self.hook(agent, **{flag: True})
                self.hook(agent, **{flag: True})
                kinds = [event["kind"] for event in self.events()]
                self.assertEqual(kinds, ["stop.noprogress"])
                for path in self.spool.glob("*.json"):
                    path.unlink()

    def test_previous_message_counts_as_automated_continuation(self) -> None:
        self.next_step(0)
        self.hook("agy", expected=COMPOUND)
        self.next_step(1)
        self.hook("agy", expected=KEEP_GOING)
        self.hook("agy")  # continuation after KEEP_GOING: one unchanged automated turn
        self.hook("agy", continuationActive=True)
        self.assertEqual([event["kind"] for event in self.events()], ["stop.noprogress"])

    def test_interactive_stops_never_emit_noprogress(self) -> None:
        for agent in AGENTS:
            with self.subTest(agent=agent):
                self.next_step(0)
                self.hook(agent, expected=COMPOUND)
                self.next_step(1)
                self.hook(agent, expected=KEEP_GOING)
                for _ in range(6):
                    self.hook(agent)
        self.assertEqual(self.events(), [])

    def test_human_turn_between_automated_stops_resets_breaker(self) -> None:
        self.next_step(0)
        self.hook("agy", expected=COMPOUND)
        self.next_step(1)
        self.hook("agy", expected=KEEP_GOING)
        self.hook("agy")  # automated continuation, unchanged: count 1
        for _ in range(3):
            self.hook("agy")  # human turn: reset
            self.hook("agy", continuationActive=True)  # automated: count 1 again
        self.assertEqual(self.events(), [])

    def test_subagent_completion_stops_never_emit_noprogress(self) -> None:
        child = {"rootConversationId": "test-root"}
        self.next_step(0)
        self.hook("agy", **child)
        self.next_step(1)
        self.hook("agy", expected=KEEP_GOING, **child)
        for _ in range(5):
            self.hook("agy", **child)
        self.assertEqual(self.events(), [])

    def test_claude_background_tasks_skip_gate_compound_and_keep_going(self) -> None:
        (self.lane / "changed.txt").write_text("lane")
        self.hook("claude", cwd=self.lane, background_tasks=[{}])
        self.hook("claude", background_tasks=[{}])
        self.assertFalse(self.calls.exists())
        self.next_step(0)
        self.hook("claude", expected=COMPOUND)
        self.next_step(1)
        self.hook("claude", background_tasks=[{}])
        self.next_step(2)
        self.hook("claude", expected=KEEP_GOING)

    def test_termination_precedes_gate_and_matches_existing_spool_records(self) -> None:
        (self.lane / "changed.txt").write_text("lane")
        for termination in ("ERROR", "USER_CANCELED"):
            self.hook(
                "agy", cwd=self.lane, terminationReason=termination, error="quota token=example"
            )
        self.assertFalse(self.calls.exists())
        actual = {event["kind"]: event for event in self.events()}
        for termination, kind in (
            ("ERROR", "agy.stop_error"),
            ("USER_CANCELED", "agy.user_cancel"),
        ):
            record = actual[kind]
            expected = spool_write.build_event(
                "agy",
                {
                    "conversationId": "test-session",
                    "cwd": str(self.lane),
                    "terminationReason": termination,
                    "error": "quota token=example",
                },
                "Stop",
            )
            self.assertEqual(dict(record, ts=None), dict(expected, ts=None))

    def test_agy_errors_spool_like_the_old_shim_before_any_guard(self) -> None:
        self.hook("agy", expected=COMPOUND)
        self.hook("agy", continuationActive=True, terminationReason="ERROR")
        with closing(db.connect(self.store)) as conn, db.txn(conn):
            self.hook("agy", continuationActive=True, terminationReason="USER_CANCELED")
        self.store.unlink()
        invalid = {"conversationId": "-invalid", "terminationReason": "ERROR", "cwd": "/x"}
        self.assertEqual(self.raw("agy", json.dumps(invalid)), "{}")
        expected = ["agy.stop_error", "agy.user_cancel"]
        if spool_write.build_event("agy", invalid, "Stop"):
            expected.append("agy.stop_error")
        self.assertEqual(sorted(event["kind"] for event in self.events()), sorted(expected))

    def test_locked_database_fails_open_without_running_gate(self) -> None:
        (self.lane / "changed.txt").write_text("lane")
        with closing(db.connect(self.store)) as conn, db.txn(conn):
            payload = {"session_id": "test-session", "cwd": str(self.lane)}
            self.assertEqual(self.raw("claude", json.dumps(payload), self.lane), "")
            payload["stop_hook_active"] = True
            self.assertEqual(self.raw("claude", json.dumps(payload), self.lane), "")
        self.assertFalse(self.calls.exists())

    def test_gate_timeout_kills_its_process_group(self) -> None:
        from scripts.agent.factory import stophook

        script = self.root / "slow.sh"
        pidfile = self.root / "child.pid"
        script.write_text(f'#!/bin/sh\nsleep 30 &\necho $! > "{pidfile}"\nwait\n')
        script.chmod(0o755)
        original = stophook.GATE_TIMEOUT
        stophook.GATE_TIMEOUT = 0.5
        self.addCleanup(setattr, stophook, "GATE_TIMEOUT", original)
        with self.assertRaises(subprocess.TimeoutExpired):
            stophook._run_gate(script, self.root)
        pid = pidfile.read_text().strip() if pidfile.exists() else ""
        if not pid:  # killed before the child was even forked: nothing left to survive
            return
        stat = Path(f"/proc/{int(pid)}/stat")
        for _ in range(100):
            try:  # the child may exit between checks: a vanished /proc entry means dead
                if stat.read_text().rsplit(")", 1)[1].split()[0] == "Z":
                    break
            except (FileNotFoundError, ProcessLookupError):
                break
            time.sleep(0.02)
        else:
            self.fail("gate child survived the timeout")

    def test_not_fully_idle_can_only_spool_an_error(self) -> None:
        self.hook("agy", fullyIdle=False)
        self.hook("agy", fullyIdle=False, terminationReason="ERROR")
        self.hook("agy", expected=COMPOUND, fullyIdle=True)
        self.assertEqual([event["kind"] for event in self.events()], ["agy.stop_error"])

    def test_invalid_payload_missing_or_invalid_database_fails_open(self) -> None:
        for raw in ("whoops", "[]", '{"conversationId": "-invalid"}'):
            self.assertEqual(self.raw("agy", raw), "")
        self.store.unlink()
        for agent in AGENTS:
            payload = dict.fromkeys(("session_id", "conversationId", "sessionID"), "test-session")
            payload["cwd"] = str(self.repo)
            self.assertEqual(self.raw(agent, json.dumps(payload)), "")
        self.assertFalse(self.store.exists())
        self.store.write_text("malformed db")
        self.assertEqual(self.raw("agy", '{"conversationId": "test-session"}'), "")


class DecideTest(unittest.TestCase):
    """Drive `_decide` directly for sequences the CLI fixture cannot reach."""

    def setUp(self) -> None:
        from scripts.agent.factory import stophook

        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.conn = db.connect(Path(temporary.name) / "test.db")
        self.addCleanup(self.conn.close)
        self.stophook = stophook
        self.state = Path(temporary.name) / "test-initiative" / "STATE.md"

    def decide(
        self, progress: int, *, active: bool = False, compound: bool = True, gate: int | None = None
    ) -> tuple[str | None, bool]:
        with db.txn(self.conn):
            return self.stophook._decide(
                self.conn,
                "claude",
                "test-session",
                "test-scope",
                self.state,
                progress,
                gate,
                gate is not None,
                compound,
                active,
            )

    def test_human_stop_on_failing_tree_never_caps_gate_retry(self) -> None:
        gate = self.stophook.GATE_MESSAGE
        self.assertEqual(self.decide(1, gate=7), (gate, False))
        for _ in range(2):
            self.assertEqual(self.decide(1, gate=7, active=True), (gate, False))
        for _ in range(4):  # human stops on the same failing tree: fresh window, no page
            # The continuation ended without a stop (cancelled), then a human turn followed.
            db.reset_budget(self.conn, "test-scope", "continued")
            self.assertEqual(self.decide(1, gate=7), (gate, False))
        for _ in range(2):
            self.assertEqual(self.decide(1, gate=7, active=True), (gate, False))
        self.assertEqual(self.decide(1, gate=7, active=True), (None, True))
        self.assertEqual(self.decide(1, gate=7, active=True), (None, False))

    def test_stop_after_compound_message_does_not_count(self) -> None:
        self.assertEqual(self.decide(1, compound=False), (None, False))
        self.assertEqual(self.decide(2), (self.stophook.KEEP_GOING_MESSAGE, False))
        self.assertEqual(self.decide(2, active=True), (self.stophook.COMPOUND_MESSAGE, False))
        self.assertEqual(self.decide(2, active=True), (None, False))
        self.assertEqual(self.decide(2), (None, False))

    def test_stale_continued_flag_expires(self) -> None:
        self.assertEqual(self.decide(1, compound=False), (None, False))
        self.assertEqual(self.decide(2, compound=False), (self.stophook.KEEP_GOING_MESSAGE, False))
        self.assertEqual(self.decide(2, active=True, compound=False), (None, False))
        message = self.stophook.GATE_MESSAGE
        self.assertEqual(self.decide(2, active=True, compound=False, gate=9), (message, False))
        # The continuation is cancelled before reaching the database; the flag goes stale.
        old = int(time.time()) - self.stophook.CONTINUED_TTL - 1
        self.conn.execute("UPDATE budgets SET window_start=? WHERE kind='continued'", (old,))
        self.assertEqual(self.decide(2, compound=False), (None, False))


class BudgetHelpersTest(unittest.TestCase):
    def test_bump_preserves_window_and_reset_is_idempotent(self) -> None:
        with (
            TemporaryDirectory() as temporary,
            closing(db.connect(Path(temporary) / "test.db")) as conn,
        ):
            self.assertIsNone(db.get_budget(conn, "test-scope", "compound"))
            self.assertEqual(db.bump_budget(conn, "test-scope", "compound", 100), 1)
            with db.txn(conn):
                self.assertEqual(db.bump_budget(conn, "test-scope", "compound", 200), 2)
            self.assertEqual(db.get_budget(conn, "test-scope", "compound"), (2, 100))
            db.reset_budget(conn, "test-scope", "compound")
            db.reset_budget(conn, "test-scope", "compound")
            self.assertIsNone(db.get_budget(conn, "test-scope", "compound"))
