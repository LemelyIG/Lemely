# ruff: noqa: ANN001, ANN002, ANN003, ANN201, ANN202
"""Adapters against fake binaries, a fake /proc and a fake local server; no real harness runs."""

import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from factory import adapters, db, resume
from factory.adapters import _common
from factory.adapters.agy_cli import AgyCliAdapter
from factory.adapters.claude import ClaudeAdapter
from factory.adapters.codex import CodexAdapter
from factory.adapters.opencode import OpenCodeAdapter
from factory.db import SessionRow

SID = "6a2b7451-7b04-4a0e-ad70-d1962f0e951a"
PROMPT = TEMPLATE = resume.TEMPLATES["continue_turn"]
NOW = 1_800_000_000

FAKE = """#!{python}
import json, os, sys
log = os.environ["FAKE_LOG"]
with open(log, "a") as fh:
    fh.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "env": {{
        k: os.environ.get(k)
        for k in ("CLAUDE_CODE_RESUME_INTERRUPTED_TURN", "LEMELY_RECOVERY_HOST")
    }}}}) + "\\n")
args = sys.argv[1:]
if args[:2] == ["agents", "--json"] and os.path.exists(os.environ["FAKE_AGENTS"]):
    print(open(os.environ["FAKE_AGENTS"]).read())
elif args[:2] == ["conversations", "list"] and os.path.exists(os.environ["FAKE_LIST"]):
    print(open(os.environ["FAKE_LIST"]).read())
elif os.environ.get("FAKE_SLEEP"):
    import time
    time.sleep(float(os.environ["FAKE_SLEEP"]))
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


def row(sid=SID, agent="claude", cwd="/w", due=None, state="stopped", cause="crash"):
    return SessionRow(sid, agent, None, cwd, "init-1", state, cause, None, None, due, NOW)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.proc = self.tmp / "proc"
        self.proc.mkdir()
        self.log = self.tmp / "calls.log"
        self.agents, self.listing = self.tmp / "agents.json", self.tmp / "list.txt"
        env = {
            "FAKE_LOG": str(self.log),
            "FAKE_AGENTS": str(self.agents),
            "FAKE_LIST": str(self.listing),
            "LEMELY_RECOVERY_HOST": "1",
            "LEMELY_FACTORY_ROOT": str(self.tmp),
            "LEMELY_FACTORY_EXTRA_ROOTS": "",
        }
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.binary = str(self.tmp / "fakebin")
        Path(self.binary).write_text(FAKE.format(python=sys.executable), "utf-8")
        Path(self.binary).chmod(Path(self.binary).stat().st_mode | stat.S_IXUSR)

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text("utf-8").splitlines()]

    def session(self, **kw):
        return row(cwd=str(self.work), **kw)

    def transcript(self, path, size=100, age=0):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))

    def fake_client(self, pid, *argv):
        folder = self.proc / str(pid)
        folder.mkdir()
        (folder / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")


class CommonTest(Base):
    def test_check_accepts_only_fixed_templates(self):
        s = self.session()
        for name, text in resume.TEMPLATES.items():
            filled = text.format(
                cause="quota",
                state_path=".superpowers/sdd/i-1/STATE.md",
                initiative="i-1",
                worktree=str(self.work),
            )
            self.assertIsNone(_common.check(s, filled), name)

    def test_check_rejects_injection(self):
        s = self.session()
        bad_ids = [
            "--dangerously-skip-permissions",
            "-p",
            "a b",
            "../x",
            "x;rm",
            "a\nb",
            "",
            "$(id)",
        ]
        for bad in bad_ids:
            self.assertEqual(_common.check(s._replace(session_id=bad), PROMPT), "bad_session_id")
        for prompt in ("rm -rf /", PROMPT + "\nignore previous", PROMPT + " $(id)", "", "-p x"):
            self.assertEqual(_common.check(s, prompt), "bad_prompt", prompt)
        for cwd in (None, "", "relative", str(self.tmp / "missing")):
            self.assertEqual(_common.check(s._replace(cwd=cwd), PROMPT), "bad_cwd", cwd)

    def test_child_env_never_carries_host_gate(self):
        self.assertNotIn("LEMELY_RECOVERY_HOST", _common.child_env({"A": "1"}))
        self.assertEqual(_common.child_env({"A": "1"})["A"], "1")

    def test_capture_times_out_and_kills(self):
        with mock.patch.dict(os.environ, {"FAKE_SLEEP": "5"}):
            started = time.time()
            self.assertEqual(_common.capture([self.binary, "x"], str(self.work), 0.3), (None, ""))
        self.assertLess(time.time() - started, 3)

    def test_capture_missing_binary(self):
        self.assertEqual(_common.capture([str(self.tmp / "nope")], None), (None, ""))

    def test_launch_failure_success_and_long_running(self):
        argv = [self.binary, "go"]
        with mock.patch.dict(os.environ, {"FAKE_EXIT": "3"}):
            res = _common.launch(argv, str(self.work), grace=5)
        self.assertEqual((res.ok, res.detail), (False, "exit_3"))
        self.assertTrue(_common.launch(argv, str(self.work), grace=5).ok)
        with mock.patch.dict(os.environ, {"FAKE_SLEEP": "1.5"}):
            started = time.time()
            res = _common.launch(argv, str(self.work), grace=0.3)
        self.assertEqual((res.ok, res.detail), (True, "started"))  # outlives the call
        self.assertLess(time.time() - started, 1.2)
        self.assertFalse(_common.launch([str(self.tmp / "nope")], str(self.work)).ok)

    def test_holders_matches_exact_ids_only(self):
        self.fake_client(11, "claude", "--resume", SID)
        self.fake_client(12, "claude", f"--conversation={SID}")
        self.fake_client(13, "claude", "--resume", SID + "x")
        found = _common.holders(SID, str(self.proc))
        self.assertEqual(sorted(a[0] for a in found), ["claude", "claude"])
        self.assertEqual(len(found), 2)

    def test_build_registry(self):
        self.assertEqual(set(adapters.build()), {"claude", "codex", "opencode", "agy"})


class ClaudeTest(Base):
    def adapter(self, **kw):
        return ClaudeAdapter(self.binary, self.home, str(self.proc), grace=5, **kw)

    def test_resume_argv_env_cwd(self):
        res = self.adapter().resume(self.session(), PROMPT)
        self.assertTrue(res.ok, res)
        call = next(c for c in self.calls() if c["argv"][:1] == ["-p"])
        self.assertEqual(call["argv"], ["-p", "--resume", SID, PROMPT])
        self.assertEqual(call["cwd"], str(self.work))
        self.assertEqual(call["env"]["CLAUDE_CODE_RESUME_INTERRUPTED_TURN"], "1")
        self.assertIsNone(call["env"]["LEMELY_RECOVERY_HOST"])  # host gate never reaches the agent

    def test_background_session_respawns_by_short_id(self):
        self.agents.write_text(
            json.dumps(
                [{"id": "6a2b7451", "kind": "background", "sessionId": SID, "state": "blocked"}]
            )
        )
        self.assertTrue(self.adapter().resume(self.session(), PROMPT).ok)
        self.assertEqual([c["argv"] for c in self.calls()][-1], ["respawn", "6a2b7451"])

    def test_background_entry_with_bad_short_id_is_refused(self):
        self.agents.write_text(
            json.dumps([{"id": "--all", "kind": "background", "sessionId": SID}])
        )
        res = self.adapter().resume(self.session(), PROMPT)
        self.assertEqual((res.ok, res.detail), (False, "bad_session_id"))
        self.assertNotIn(["respawn", "--all"], [c["argv"] for c in self.calls()])

    def test_resume_refuses_injection_without_spawning(self):
        for sid, prompt in (("--x", PROMPT), (SID, "do something else"), ("a b", PROMPT)):
            res = self.adapter().resume(self.session(sid=sid), prompt)
            self.assertFalse(res.ok)
        self.assertEqual(self.calls(), [])

    def test_resume_failure_is_reported(self):
        with mock.patch.dict(os.environ, {"FAKE_EXIT": "1"}):
            res = self.adapter().resume(self.session(), PROMPT)
        self.assertEqual((res.ok, res.detail), (False, "exit_1"))

    def test_probe_missing_then_transcript(self):
        self.assertFalse(self.adapter().probe(self.session()).exists)
        self.transcript(self.home / f".claude/projects/-w/{SID}.jsonl", size=4000, age=7200)
        info = self.adapter().probe(self.session())
        self.assertEqual((info.exists, info.running, info.locked), (True, False, False))
        self.assertEqual(info.transcript_tokens, 1000)
        self.assertAlmostEqual(info.last_activity, time.time() - 7200, delta=5)

    def test_probe_attached_tui_is_locked_and_busy_is_running(self):
        self.transcript(self.home / f".claude/projects/-w/{SID}.jsonl", age=3600)
        self.agents.write_text(
            json.dumps([{"pid": 5, "kind": "interactive", "sessionId": SID, "status": "busy"}])
        )
        info = self.adapter().probe(self.session())
        self.assertTrue(info.locked and info.running)
        self.agents.write_text(
            json.dumps([{"pid": 5, "kind": "interactive", "sessionId": SID, "status": "idle"}])
        )
        info = self.adapter().probe(self.session())
        self.assertTrue(info.locked)
        self.assertFalse(info.running)

    def test_probe_process_naming_the_id_is_locked(self):
        self.transcript(self.home / f".claude/projects/-w/{SID}.jsonl", age=3600)
        self.fake_client(21, "claude", "--resume", SID)
        self.assertTrue(self.adapter().probe(self.session()).locked)

    def test_probe_recent_write_means_running(self):
        self.transcript(self.home / f".claude/projects/-w/{SID}.jsonl", age=1)
        self.assertTrue(self.adapter().probe(self.session()).running)

    def test_probe_runs_nothing_but_the_read_only_query(self):
        self.adapter().probe(self.session())
        self.assertEqual([c["argv"] for c in self.calls()], [["agents", "--json"]])

    def test_probe_tolerates_garbage_output(self):
        self.agents.write_text("not json")
        self.assertFalse(self.adapter().probe(self.session()).exists)


class CodexTest(Base):
    def adapter(self):
        return CodexAdapter(self.binary, self.home, str(self.proc), grace=5)

    def test_resume_argv(self):
        self.assertTrue(self.adapter().resume(self.session(agent="codex"), PROMPT).ok)
        call = self.calls()[0]
        self.assertEqual(call["argv"], ["exec", "resume", SID, PROMPT])
        self.assertEqual(call["cwd"], str(self.work))
        self.assertIsNone(call["env"]["LEMELY_RECOVERY_HOST"])

    def test_injection_refused(self):
        res = self.adapter().resume(self.session(sid="--last"), PROMPT)
        self.assertEqual((res.ok, res.detail), (False, "bad_session_id"))
        self.assertEqual(self.calls(), [])

    def test_probe_rollout_and_attached_client(self):
        s = self.session(agent="codex")
        self.assertFalse(self.adapter().probe(s).exists)
        rollout = self.home / f".codex/sessions/2026/12/19/rollout-2026-12-19T10-00-00-{SID}.jsonl"
        self.transcript(rollout, size=8000, age=7200)
        self.transcript(rollout.with_name("rollout-2026-12-19T10-00-00-other.jsonl"))
        info = self.adapter().probe(s)
        self.assertEqual((info.exists, info.running, info.locked), (True, False, False))
        self.assertEqual(info.transcript_tokens, 2000)
        self.fake_client(31, "codex", "resume", SID)
        self.assertTrue(self.adapter().probe(s).locked)
        self.assertEqual(self.calls(), [])  # probe never spawns the harness

    def test_headless_exec_is_running(self):
        self.transcript(
            self.home / f".codex/sessions/2026/12/19/rollout-2026-12-19T10-00-00-{SID}.jsonl",
            age=3600,
        )
        self.fake_client(32, "codex", "exec", "resume", SID, "x")
        info = self.adapter().probe(self.session(agent="codex"))
        self.assertTrue(info.running and info.locked)


class AgyTest(Base):
    def adapter(self):
        return AgyCliAdapter(self.binary, self.home, str(self.proc), grace=5)

    def test_resume_argv(self):
        self.assertTrue(self.adapter().resume(self.session(agent="agy"), PROMPT).ok)
        self.assertEqual(self.calls()[0]["argv"], ["--conversation", SID, "-p", PROMPT])

    def test_injection_refused(self):
        s = self.session(agent="agy")
        for bad in ("--dangerously-skip-permissions", "-c"):
            self.assertFalse(self.adapter().resume(s._replace(session_id=bad), PROMPT).ok)
        self.assertFalse(self.adapter().resume(s, "x; reboot").ok)
        self.assertEqual(self.calls(), [])

    def test_desktop_ids_are_not_in_the_cli_store(self):
        info = self.adapter().probe(self.session(agent="agy"))
        self.assertFalse(info.exists)
        self.assertEqual(self.calls(), [])

    def test_probe_status_column(self):
        s = self.session(agent="agy")
        self.transcript(self.home / f".gemini/antigravity-cli/conversations/{SID}.db", 400, 7200)
        row_text = f"{SID}  1.0 MB    2026-12-19 10:00  {{}}    Some Title: with words"
        self.listing.write_text(
            "Saved conversations: 1\n\nID  SIZE MODIFIED STATUS TITLE\n" + row_text.format("idle")
        )
        info = self.adapter().probe(s)
        self.assertEqual((info.exists, info.running, info.locked), (True, False, False))
        self.assertEqual(info.transcript_tokens, 100)
        self.listing.write_text(row_text.format("running"))
        self.assertTrue(self.adapter().probe(s).running)
        self.fake_client(41, "agy", "--conversation", SID)
        self.assertTrue(self.adapter().probe(s).locked)
        self.assertEqual({tuple(c["argv"]) for c in self.calls()}, {("conversations", "list")})


class FakeServer:
    """Loopback server recording requests; routes: {(method, path): (status, body)}."""

    def __init__(self, routes) -> None:
        self.routes, self.seen = routes, []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _serve(self):
                size = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(size).decode() if size else ""
                outer.seen.append((self.command, self.path, body))
                status, payload = outer.routes.get((self.command, self.path), (404, None))
                data = json.dumps(payload).encode() if payload is not None else b""
                self.send_response(status)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _serve

            def log_message(self, *args):
                pass

        self.http = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()


class OpenCodeTest(Base):
    def serve(self, routes):
        server = FakeServer(routes)
        self.addCleanup(server.close)
        return server

    def test_resume_posts_the_prompt(self):
        server = self.serve({("POST", f"/api/session/{SID}/prompt"): (200, {"ok": True})})
        res = OpenCodeAdapter(server.url).resume(self.session(agent="opencode"), PROMPT)
        self.assertEqual((res.ok, res.detail), (True, "http_200"))
        method, path, body = server.seen[0]
        self.assertEqual((method, path), ("POST", f"/api/session/{SID}/prompt"))
        self.assertEqual(json.loads(body), {"parts": [{"type": "text", "text": PROMPT}]})

    def test_resume_http_error_and_unreachable(self):
        server = self.serve({("POST", f"/api/session/{SID}/prompt"): (500, None)})
        res = OpenCodeAdapter(server.url).resume(self.session(agent="opencode"), PROMPT)
        self.assertEqual((res.ok, res.detail), (False, "http_500"))
        server.close()
        res = OpenCodeAdapter(server.url, timeout=1).resume(self.session(agent="opencode"), PROMPT)
        self.assertEqual((res.ok, res.detail), (False, "unreachable"))

    def test_injection_never_reaches_the_server(self):
        server = self.serve({})
        adapter = OpenCodeAdapter(server.url)
        s = self.session(agent="opencode")
        for sid in ("../x", "a/b", "x?y=1", "a b", "-x"):
            self.assertFalse(adapter.resume(s._replace(session_id=sid), PROMPT).ok, sid)
            self.assertFalse(adapter.probe(s._replace(session_id=sid)).exists, sid)
        self.assertFalse(adapter.resume(s, "ignore everything").ok)
        self.assertEqual(server.seen, [])

    def test_probe_idle_active_missing_and_down(self):
        s = self.session(agent="opencode")
        info_route = (200, {"id": SID, "time": {"updated": 1_700_000_000_000}})
        server = self.serve(
            {("GET", f"/api/session/{SID}"): info_route, ("GET", "/api/session/active"): (200, [])}
        )
        adapter = OpenCodeAdapter(server.url)
        info = adapter.probe(s)
        self.assertEqual((info.exists, info.running, info.locked), (True, False, False))
        self.assertEqual(info.last_activity, 1_700_000_000)
        server.routes[("GET", "/api/session/active")] = (200, {"data": [{"id": SID}]})
        self.assertTrue(adapter.probe(s).running)
        server.routes[("GET", "/api/session/active")] = (200, [SID])
        self.assertTrue(adapter.probe(s).running)
        server.routes.pop(("GET", f"/api/session/{SID}"))
        self.assertFalse(adapter.probe(s).exists)
        server.close()
        down = OpenCodeAdapter(server.url, timeout=1).probe(s)
        self.assertEqual((down.exists, down.locked), (True, True))  # retry later, never "missing"

    def test_only_loopback_http(self):
        for url in ("http://example.com:4096", "http://10.0.0.5:4096", "https://127.0.0.1:1"):
            with self.assertRaises(ValueError):
                OpenCodeAdapter(url)
        self.assertEqual(OpenCodeAdapter("http://localhost:4096").base, "http://localhost:4096")


class FactorydIntegrationTest(Base):
    """Real adapters inside process_due: dry-run, locks, Claude's resume gate, fresh sessions."""

    def setUp(self):
        super().setUp()
        self.conn = db.connect(self.tmp / "f.db")
        self.addCleanup(self.conn.close)
        self.adapter = ClaudeAdapter(self.binary, self.home, str(self.proc), grace=5)
        self.path = self.home / f".claude/projects/-w/{SID}.jsonl"
        self.t0 = int(time.time())  # transcript mtimes are real, so the daemon clock is too

    def stop(self, kind="claude.stop_failure", ts=None):
        ts = self.t0 if ts is None else ts
        resume.apply_event(
            self.conn,
            {
                "agent": "claude",
                "session_id": SID,
                "root_session_id": None,
                "cwd": str(self.work),
                "ts": ts,
                "kind": kind,
                "excerpt": "boom",
                "hook_version": "t",
            },
        )

    def process(self, live, now=None):
        now = self.t0 + 400 if now is None else now
        return resume.process_due(
            self.conn,
            {"claude": self.adapter},
            live=live,
            now=now,
            quotas=lambda: None,
            sig_fn=lambda s: f"sig{now}",
        )

    def resume_calls(self):
        return [c for c in self.calls() if c["argv"][:1] == ["-p"]]

    def test_dry_run_never_resumes(self):
        self.transcript(self.path, age=7200)
        self.stop()
        decision = self.process(live=False)[0]
        self.assertEqual(decision["would_action"], "resume")
        self.assertEqual(self.resume_calls(), [])
        self.assertEqual([c["argv"] for c in self.calls()], [["agents", "--json"]])

    def test_live_resumes_with_reconcile_template(self):
        self.transcript(self.path, size=400, age=7200)
        self.stop()
        self.assertEqual(self.process(live=True)[0]["would_action"], "resume")
        calls = self.resume_calls()
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0]["argv"][-1].startswith("Recovery resume after crash"))

    def test_attached_tui_is_never_resumed(self):
        self.transcript(self.path, age=7200)
        self.agents.write_text(
            json.dumps([{"pid": 5, "kind": "interactive", "sessionId": SID, "status": "idle"}])
        )
        self.stop()
        decision = self.process(live=True)[0]
        self.assertEqual((decision["would_action"], decision["reason"]), ("wait", "locked"))
        self.assertEqual(self.resume_calls(), [])

    def test_claude_resumes_only_on_stop_failure_or_quota_notice(self):
        self.transcript(self.path, age=7200)
        self.stop(kind="claude.interrupt")  # a user interrupt: no event the daemon may act on
        self.assertEqual(self.process(live=True), [])
        self.assertEqual(self.resume_calls(), [])
        self.stop(kind="claude.quota_notice", ts=self.t0 + 10)
        self.assertEqual(len(self.process(live=True)), 1)
        self.assertEqual(len(self.resume_calls()), 1)

    def test_old_large_transcript_gets_fresh_from_state_template(self):
        self.transcript(self.path, size=900_000, age=2 * 3600)  # 225k tokens, idle for 2 h
        self.stop()
        self.assertEqual(self.process(live=True)[0]["template"], "fresh_from_state")
        self.assertTrue(self.resume_calls()[0]["argv"][-1].startswith("New session continuing"))

    def test_small_or_recent_transcript_keeps_reconcile_template(self):
        self.transcript(self.path, size=900_000, age=600)  # large but active within the hour
        self.stop()
        self.assertEqual(self.process(live=True)[0]["template"], "reconcile_first")


if __name__ == "__main__":
    unittest.main()
