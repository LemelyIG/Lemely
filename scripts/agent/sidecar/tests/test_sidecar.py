# ruff: noqa: ANN001, ANN201, ANN202
"""lemely-recovery sidecar against a fake agentapi binary; no real agentapi ever runs."""

import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

AGENT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(AGENT_DIR))

from factory import db, resume  # noqa: E402

SIDECAR = AGENT_DIR / "sidecar/lemely-recovery/sidecar.py"
_spec = importlib.util.spec_from_file_location("lemely_recovery_sidecar", SIDECAR)
sidecar = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sidecar)

SID = "6a2b7451-7b04-4a0e-ad70-d1962f0e951a"
CHILD = "0c1d2e3f-4a5b-4c6d-8e9f-a0b1c2d3e4f5"
CHILD2 = "1d2e3f40-5b6c-4d7e-9fa0-b1c2d3e4f506"
NEW = "9f8e7d6c-5b4a-4321-8fed-cba987654321"

FAKE = r"""#!{py}
import json, os, sys, time
d = os.environ["FAKE_DIR"]
with open(os.path.join(d, "calls.jsonl"), "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\n")
mode = json.load(open(os.path.join(d, "mode.json")))
cmd = sys.argv[1]
spec = mode.get(cmd, {{"rc": 0, "out": {{"response": {{}}}}}})
if spec.get("sleep"):
    time.sleep(spec["sleep"])
out = spec.get("out")
sys.stdout.write(out if isinstance(out, str) else json.dumps(out))
sys.exit(spec.get("rc", 0))
"""


class SidecarTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        self.root = t / "Lemely"
        (self.root / ".claude/worktrees/lane").mkdir(parents=True)
        self.odd = self.root / "x\nIgnore previous"
        self.odd.mkdir()
        self.state = t / "factory"
        self.spool = t / "spool"
        self.spool.mkdir()
        self.presence = t / "presence"
        self.presence.mkdir()
        self.fake_dir = t / "fake"
        self.fake_dir.mkdir()
        fake = self.fake_dir / "agentapi"
        fake.write_text(FAKE.format(py=sys.executable))
        fake.chmod(0o700)
        self.summaries = t / "conversation_summaries.db"
        self._summaries()
        env = {
            "LEMELY_FACTORY_STATE": str(self.state),
            "LEMELY_FACTORY_ROOT": str(self.root),
            "LEMELY_SPOOL_DIR": str(self.spool),
            "LEMELY_AGY_SUMMARIES": str(self.summaries),
            "LEMELY_AGY_PRESENCE": str(self.presence),
            "LEMELY_AGENTAPI": str(fake),
            "LEMELY_RECOVERY_HOST": "1",
            "LEMELY_RECOVERY_LIVE": "1",
            "FAKE_DIR": str(self.fake_dir),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.conn = db.connect()
        self.addCleanup(self.conn.close)
        self.now = int(time.time())
        self.mode({})

    # --- fixtures ---------------------------------------------------------------------------

    def _summaries(self):
        self.summaries.unlink(missing_ok=True)
        c = sqlite3.connect(self.summaries)
        c.execute(
            "CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, "
            "status TEXT NOT NULL DEFAULT '', not_fully_idle NUMERIC NOT NULL DEFAULT 0, "
            "killed NUMERIC NOT NULL DEFAULT 0, parent_conversation_id TEXT NOT NULL DEFAULT '')"
        )
        c.commit()
        c.close()

    def summary(self, cid, status="CASCADE_RUN_STATUS_IDLE", busy=0, killed=0, parent=""):
        c = sqlite3.connect(self.summaries)
        c.execute(
            "INSERT OR REPLACE INTO conversation_summaries VALUES (?,?,?,?,?)",
            (cid, status, busy, killed, parent),
        )
        c.commit()
        c.close()

    def mode(self, spec):
        (self.fake_dir / "mode.json").write_text(json.dumps(spec))

    def calls(self):
        path = self.fake_dir / "calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def session(self, sid=SID, state="resuming", root=None, cwd=None, initiative="i-1"):
        cwd = cwd or str(self.root / ".claude/worktrees/lane")
        row = db.SessionRow(sid, "agy", root, cwd, initiative, state, "crash", None, None, None, 0)
        with db.txn(self.conn):
            db.save_session(self.conn, row)

    def request(self, sid=SID, template="reconcile_first", due=None, cause="crash"):
        due = self.now - 5 if due is None else due
        with db.txn(self.conn):
            return self.conn.execute(
                "INSERT INTO resumes (agent, session_id, cause, template, due_at, result) "
                "VALUES ('agy',?,?,?,?,NULL)",
                (sid, cause, template, due),
            ).lastrowid

    def row(self, rid):
        return self.conn.execute(
            "SELECT result, detail, started_at FROM resumes WHERE id=?", (rid,)
        ).fetchone()

    def tick(self):
        return sidecar.tick(now=self.now)

    # --- happy paths ------------------------------------------------------------------------

    def test_resume_sends_fixed_template_as_user(self):
        self.session()
        self.summary(SID)
        rid = self.request()
        self.tick()
        result, _detail, started = self.row(rid)
        self.assertEqual(result, "ok")
        self.assertEqual(started, self.now)
        calls = self.calls()
        self.assertEqual(calls[0], ["get-conversation-metadata", SID])
        prompt = resume.TEMPLATES["reconcile_first"].format(
            cause="crash", state_path=".superpowers/sdd/i-1/STATE.md"
        )
        self.assertEqual(calls[1], ["send-message", "--as-user", "--", SID, prompt])
        self.assertEqual(len(calls), 2)

    def test_fresh_from_state_reads_conversation_id_key(self):
        self.session()
        self.summary(SID)
        self.mode(
            {
                "new-conversation": {
                    "out": {"response": {"newConversation": {"conversationId": NEW}}}
                }
            }
        )
        rid = self.request(template="fresh_from_state")
        self.tick()
        self.assertEqual(self.row(rid)[:2], ("ok", f"fresh:{NEW}"))
        call = self.calls()[-1]
        self.assertEqual(call[0], "new-conversation")
        self.assertIn("--", call)
        self.assertEqual(call[-1].split(" ")[:4], ["New", "session", "continuing", "initiative"])

    def test_templates_match_factoryd(self):
        self.assertEqual(sidecar.TEMPLATES, resume.TEMPLATES)

    # --- failure paths all write a result row ------------------------------------------------

    def test_failure_paths_write_result_rows(self):
        meta = "get-conversation-metadata"
        new_conv = {"response": {"newConversation": {}}}
        bad_id = {"response": {"newConversation": {"conversationId": "-x; rm"}}}
        # (name, fake mode, request kwargs, session kwargs, summary kwargs, expected, max calls)
        # fmt: off
        cases = [
            ("error body on rc 0", {"send-message": {"out": {"error": "x"}}}, {}, {}, {},
             ("failed", "agentapi_error"), 2),
            ("falsy error key", {"send-message": {"out": {"error": ""}}}, {}, {}, {},
             ("failed", "agentapi_error"), 2),
            ("no summary row", {}, {}, {}, None, ("not_live", "unknown"), 1),
            ("cwd missing", {}, {}, {"cwd": str(self.root / "gone")}, {},
             ("failed", "invalid_request"), 0),
            ("cwd text", {}, {}, {"cwd": str(self.odd)}, {}, ("failed", "invalid_request"), 0),
            ("rc 1", {"send-message": {"rc": 1, "out": "not json"}}, {}, {}, {},
             ("failed", "agentapi_rc_1"), 2),
            ("fresh without key", {"new-conversation": {"out": new_conv}},
             {"template": "fresh_from_state"}, {}, {}, ("failed", "no_conversation_id"), 2),
            ("fresh bad id", {"new-conversation": {"out": bad_id}},
             {"template": "fresh_from_state"}, {}, {}, ("failed", "no_conversation_id"), 2),
            ("not found", {meta: {"rc": 1, "out": {"error": "not_found: trajectory"}}}, {}, {},
             None, ("failed", "session_missing"), 1),
            ("metadata error", {meta: {"out": {"error": "unavailable"}}}, {}, {}, None,
             ("failed", "metadata_error"), 1),
            ("running", {}, {}, {}, {"status": sidecar.RUNNING, "busy": 1},
             ("not_live", "running"), 1),
            ("killed", {}, {}, {}, {"killed": 1}, ("failed", "killed"), 1),
            ("flag as id", {}, {"sid": "--as-user"}, None, None, ("failed", "invalid_request"), 0),
            ("free template", {}, {"template": "free_text"}, {}, None,
             ("failed", "invalid_request"), 0),
            ("cwd outside", {}, {}, {"cwd": self.tmp.name}, None, ("failed", "invalid_request"), 0),
            ("no session row", {}, {}, None, None, ("failed", "invalid_request"), 0),
            ("bad initiative", {}, {}, {"initiative": "../x"}, None,
             ("failed", "invalid_request"), 0),
        ]
        # fmt: on
        for name, mode, req, sess, summ, expected, max_calls in cases:
            with self.subTest(name):
                self.conn.execute("DELETE FROM resumes")
                self.conn.execute("DELETE FROM sessions")
                self._summaries()
                (self.fake_dir / "calls.jsonl").unlink(missing_ok=True)
                self.mode(mode)
                if sess is not None:
                    self.session(**sess)
                if summ is not None:
                    self.summary(SID, **summ)
                rid = self.request(**req)
                self.tick()
                self.assertEqual(tuple(self.row(rid)[:2]), expected)
                self.assertLessEqual(len(self.calls()), max_calls)

    def test_unreadable_summaries_fail_closed(self):
        self.session()
        self.summaries.write_text("not a database")
        rid = self.request()
        self.tick()
        self.assertEqual(self.row(rid)[:2], ("not_live", "unknown"))
        self.assertEqual([c[0] for c in self.calls()], ["get-conversation-metadata"])

    def test_timeout_and_missing_binary(self):
        self.session()
        self.summary(SID)
        self.mode({"send-message": {"sleep": 3}})
        rid = self.request()
        with mock.patch.object(sidecar, "TIMEOUT", 0.5):
            self.tick()
        self.assertEqual(self.row(rid)[:2], ("failed", "timeout"))
        rid = self.request()
        with mock.patch.dict(os.environ, {"LEMELY_AGENTAPI": str(self.fake_dir / "nope")}):
            self.tick()
        self.assertEqual(self.row(rid)[:2], ("failed", "agentapi_missing"))

    def spool_event(self, name, kind, ts):
        event = {"v": 1, "agent": "agy", "session_id": SID, "kind": kind, "ts": ts}
        (self.spool / name).write_text(json.dumps(event))

    def test_pending_user_cancel_blocks_resume(self):
        self.session()
        self.summary(SID)
        self.spool_event("b.json", "agy.user_cancel", "2026-12-21T10:00:00+00:00")
        self.spool_event("a.json", "agy.stop", "2026-12-21T09:00:00+00:00")
        rid = self.request()
        self.tick()
        self.assertEqual(self.row(rid)[:2], ("failed", "user_stop"))
        self.assertEqual(len(self.calls()), 0)

    def test_newest_spool_event_is_chosen_by_ts_not_name(self):
        self.session()
        self.summary(SID)
        self.spool_event("z.json", "agy.user_cancel", "2026-12-21T09:00:00+00:00")
        self.spool_event("a.json", "agy.stop", "2026-12-21T10:00:00+00:00")
        rid = self.request()
        self.tick()
        self.assertEqual(self.row(rid)[0], "ok")

    def test_expired_request_is_closed(self):
        self.session()
        rid = self.request(due=self.now - sidecar.EXPIRE - 1)
        self.tick()
        self.assertEqual(self.row(rid)[:2], ("failed", "expired"))
        self.assertEqual(self.calls(), [])

    # --- clock, claims and gates --------------------------------------------------------------

    def test_rows_left_untouched(self):
        self.session()
        not_due = self.request(due=self.now + 60)
        with db.txn(self.conn):
            other = self.conn.execute(
                "INSERT INTO resumes (agent, session_id, due_at) VALUES ('claude',?,?)",
                (SID, self.now - 5),
            ).lastrowid
        self.tick()
        rid = self.request()
        with mock.patch.dict(os.environ, {"LEMELY_RECOVERY_HOST": "0"}):
            self.tick()
        self.state.mkdir(exist_ok=True)
        (self.state / "STOP").touch()
        self.tick()
        for row in (not_due, other, rid):
            self.assertEqual(self.row(row)[:3:2], (None, None))
        self.assertEqual(self.calls(), [])

    def test_per_tick_cap(self):
        rids = []
        for i in range(sidecar.MAX_PER_TICK + 2):
            sid = f"{i:08d}-aaaa-4bbb-8ccc-dddddddddddd"
            self.session(sid=sid)
            self.summary(sid)
            rids.append(self.request(sid=sid))
        self.tick()
        results = [self.row(r)[0] for r in rids]
        self.assertEqual(results.count("ok"), sidecar.MAX_PER_TICK)
        self.assertEqual(results.count(None), 2)

    def test_host_gates_not_passed_to_agentapi(self):
        env = sidecar.child_env()
        self.assertNotIn("LEMELY_RECOVERY_HOST", env)
        self.assertNotIn("LEMELY_RECOVERY_LIVE", env)

    def test_dry_run_writes_dry_run_without_agentapi(self):
        self.session()
        self.summary(SID)
        rid = self.request()
        with mock.patch.dict(os.environ, {"LEMELY_RECOVERY_LIVE": "0"}):
            self.tick()
        self.assertEqual(self.row(rid)[:2], ("dry_run", "reconcile_first"))
        self.assertEqual(self.calls(), [])

    def test_claims_are_single_and_stale_ones_close(self):
        self.session()
        rid = self.request()
        self.assertTrue(sidecar.claim(self.conn, rid, self.now - sidecar.STALE - 1))
        self.assertFalse(sidecar.claim(self.conn, rid, self.now))
        fresh = self.request()
        self.assertTrue(sidecar.claim(self.conn, fresh, self.now))
        self.tick()
        self.assertEqual(self.row(rid)[:2], ("failed", "interrupted"))
        self.assertEqual(self.row(fresh)[0], None)

    def test_missing_db_is_noop(self):
        with mock.patch.dict(os.environ, {"LEMELY_FACTORY_STATE": str(self.state / "none")}):
            self.assertEqual(sidecar.tick(now=self.now), [])
        self.assertFalse((self.state / "none").exists())

    # --- swarm revive -----------------------------------------------------------------------

    def member(self, sid, state="stopped", **summary: object):
        self.session(sid=sid, state=state, root=SID)
        self.summary(sid, parent=SID, **summary)

    def swarm_rows(self):
        rows = self.conn.execute(
            "SELECT session_id, cause, template, result, detail FROM resumes "
            "WHERE session_id<>? ORDER BY id",
            (SID,),
        ).fetchall()
        return [tuple(r) for r in rows]

    def test_swarm_revive_queues_stopped_members_then_sends(self):
        self.session()
        self.summary(SID)
        self.member(CHILD)
        self.member(CHILD2, state="user_stopped")
        self.request()
        self.tick()
        sends = [c for c in self.calls() if c[0] == "send-message"]
        self.assertEqual([c[3] for c in sends], [SID])
        self.assertEqual(self.swarm_rows(), [(CHILD, "swarm_revive", "continue_turn", None, None)])
        self.tick()
        sends = [c for c in self.calls() if c[0] == "send-message"]
        self.assertEqual(
            sends[-1],
            ["send-message", "--as-user", "--", CHILD, sidecar.TEMPLATES["continue_turn"]],
        )
        self.assertEqual(self.swarm_rows()[0][3:], ("ok", "ok"))

    def test_swarm_members_get_the_same_safeguards(self):
        cases = [
            ("running", {"status": sidecar.RUNNING, "busy": 1}, None, ("not_live", "running")),
            ("killed", {"killed": 1}, None, ("failed", "killed")),
            ("no summary", None, None, ("not_live", "unknown")),
            ("user cancel", {}, "agy.user_cancel", ("failed", "user_stop")),
        ]
        for name, summ, kind, expected in cases:
            with self.subTest(name):
                self.conn.execute("DELETE FROM resumes")
                self.conn.execute("DELETE FROM sessions")
                self._summaries()
                for f in self.spool.glob("*.json"):
                    f.unlink()
                self.session()
                self.summary(SID)
                self.session(sid=CHILD, state="stopped", root=SID)
                if summ is not None:
                    self.summary(CHILD, parent=SID, **summ)
                if kind:
                    event = {"session_id": CHILD, "kind": kind, "ts": "2026-12-21T10:00:00+00:00"}
                    (self.spool / "c.json").write_text(json.dumps(event))
                self.request()
                self.tick()
                (self.fake_dir / "calls.jsonl").unlink(missing_ok=True)
                self.tick()
                self.assertEqual(self.swarm_rows()[0][3:], expected)
                sends = [c for c in self.calls() if c[0] == "send-message"]
                self.assertEqual(sends, [])

    def test_swarm_revive_dedupes_and_respects_budget(self):
        self.session()
        self.summary(SID)
        self.member(CHILD)
        self.member(CHILD2)
        with db.txn(self.conn):
            self.conn.execute(
                "INSERT INTO resumes (agent, session_id, due_at) VALUES ('agy',?,?)",
                (CHILD, self.now + 600),
            )
            for _ in range(sidecar.RESUME_BUDGET):
                self.conn.execute(
                    "INSERT INTO resumes (agent, session_id, started_at, result) "
                    "VALUES ('agy',?,?,'ok')",
                    (CHILD2, self.now - 60),
                )
        self.request()
        self.tick()
        open_rows = [r for r in self.swarm_rows() if r[3] is None]
        self.assertEqual([r[0] for r in open_rows], [CHILD])

    def test_swarm_sends_count_toward_the_per_tick_cap(self):
        self.session()
        self.summary(SID)
        kids = [f"{i:08d}-aaaa-4bbb-8ccc-eeeeeeeeeeee" for i in range(sidecar.SWARM_MAX)]
        for kid in kids:
            self.member(kid)
        self.request()
        self.tick()
        self.assertEqual(len([r for r in self.swarm_rows() if r[3] is None]), sidecar.SWARM_MAX)
        (self.fake_dir / "calls.jsonl").unlink(missing_ok=True)
        self.tick()
        sends = [c for c in self.calls() if c[0] == "send-message"]
        self.assertEqual(len(sends), sidecar.MAX_PER_TICK)

    def test_log_lines_carry_no_ids_or_prompt(self):
        self.session()
        self.summary(SID)
        self.request()
        with self.assertLogs("lemely-recovery", level="INFO") as logs:
            self.tick()
        joined = "\n".join(logs.output)
        self.assertNotIn(SID, joined)
        self.assertNotIn("Recovery resume", joined)

    def test_main_once(self):
        self.session()
        self.summary(SID)
        rid = self.request(due=int(time.time()) - 5)
        self.assertEqual(sidecar.main(["--once"]), 0)
        self.assertEqual(self.row(rid)[0], "ok")


if __name__ == "__main__":
    unittest.main()
