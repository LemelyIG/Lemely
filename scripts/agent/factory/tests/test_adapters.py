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
PROMPT = resume.TEMPLATES["continue_turn"]
FRESH = resume.TEMPLATES["fresh_from_state"].format(
    initiative="i-1", state_path=".superpowers/sdd/i-1/STATE.md", worktree="/w"
)
NOW = 1_800_000_000
BYPASS = ("bypass", "dangerously", "danger-full-access", "yolo")

FAKE = """#!PY
import json, os, sys, time
def knob(name):
    try:
        return open(os.path.join("CTL", name)).read().strip()
    except OSError:
        return ""
record = {"argv": sys.argv[1:], "cwd": os.getcwd(), "names": sorted(os.environ)}
for key in ("CLAUDE_CODE_RESUME_INTERRUPTED_TURN", "LEMELY_RECOVERY_HOST"):
    record[key] = os.environ.get(key)
with open("LOG", "a") as fh:
    fh.write(json.dumps(record) + "\\n")
args = sys.argv[1:]
if args[:2] == ["agents", "--json"] and os.path.exists("AGENTS"):
    print(open("AGENTS").read())
elif args[:2] == ["conversations", "list"] and os.path.exists("LIST"):
    print(open("LIST").read())
elif args[:1] not in (["agents"], ["conversations"]):
    time.sleep(float(knob("sleep") or 0))
    sys.exit(int(knob("exit") or 0))
"""


def row(sid=SID, agent="claude", cwd="/w"):
    return SessionRow(sid, agent, None, cwd, "init-1", "stopped", "crash", None, None, None, NOW)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.work = self.tmp / "work"
        self.home = self.tmp / "home"
        self.proc = self.tmp / "proc"
        self.ctl = self.tmp / "ctl"
        for folder in (self.work, self.home, self.proc, self.ctl):
            folder.mkdir()
        self.log = self.tmp / "calls.log"
        self.agents, self.listing = self.tmp / "agents.json", self.tmp / "list.txt"
        settings = {
            "LEMELY_FACTORY_STATE": str(self.tmp / "state"),
            "LEMELY_FACTORY_ROOT": str(self.tmp),
            "LEMELY_FACTORY_EXTRA_ROOTS": "",
            "LEMELY_SECRET_THING": "s3cret",
            "LEMELY_RECOVERY_HOST": "1",
        }
        patch = mock.patch.dict(os.environ, settings)
        patch.start()
        self.addCleanup(patch.stop)
        settle = mock.patch.object(_common, "REAP_SETTLE", 0)
        settle.start()
        self.addCleanup(settle.stop)
        self.binary = str(self.tmp / "fakebin")
        script = FAKE.replace("PY", sys.executable).replace("CTL", str(self.ctl))
        script = script.replace("LOG", str(self.log)).replace("AGENTS", str(self.agents))
        script = script.replace("LIST", str(self.listing))
        Path(self.binary).write_text(script, "utf-8")
        Path(self.binary).chmod(Path(self.binary).stat().st_mode | stat.S_IXUSR)

    def knob(self, name, value):
        (self.ctl / name).write_text(str(value), "utf-8")

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text("utf-8").splitlines()]

    def acts(self):
        """Calls that are not read-only queries."""
        return [c for c in self.calls() if c["argv"][:1] not in (["agents"], ["conversations"])]

    def session(self, **kw):
        return row(cwd=str(self.work), **kw)

    def transcript(self, path, size=100, age=3600):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))

    def fake_client(self, pid, *argv, cwd=None):
        folder = self.proc / str(pid)
        folder.mkdir()
        (folder / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        if cwd:
            (folder / "cwd").symlink_to(cwd)

    def assert_no_bypass(self, argv):
        text = " ".join(argv).lower()
        for word in BYPASS:
            self.assertNotIn(word, text)


class CommonTest(Base):
    def test_check_accepts_only_fixed_templates(self):
        s = self.session()
        for name in ("reconcile_first", "continue_turn"):
            filled = resume.TEMPLATES[name].format(
                cause="quota", state_path=".superpowers/sdd/i-1/STATE.md", initiative="i-1"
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
        outside = str(self.tmp.parent)  # exists, but not a repo/worktree root
        for cwd in (None, "", "relative", str(self.tmp / "missing"), outside, "/"):
            self.assertEqual(_common.check(s._replace(cwd=cwd), PROMPT), "bad_cwd", cwd)

    def test_fresh_from_state_is_unsupported(self):
        self.assertEqual(_common.check(self.session(), FRESH), "fresh_unsupported")

    def test_child_env_is_an_allowlist(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k", "RANDOM_TOKEN": "t"}):
            env = _common.child_env({"A": "1"})
        self.assertEqual(env["A"], "1")
        self.assertIn("PATH", env)
        self.assertIn("ANTHROPIC_API_KEY", env)
        for name in ("LEMELY_RECOVERY_HOST", "LEMELY_SECRET_THING", "RANDOM_TOKEN"):
            self.assertNotIn(name, env)

    def test_capture_times_out_and_kills(self):
        self.knob("sleep", 5)
        started = time.time()
        self.assertEqual(_common.capture([self.binary, "x"], str(self.work), 0.3), (None, ""))
        self.assertLess(time.time() - started, 3)

    def test_capture_missing_binary(self):
        self.assertEqual(_common.capture([str(self.tmp / "nope")], None), (None, ""))

    def test_launch_failure_success_and_long_running(self):
        s, argv = self.session(), [self.binary, "go"]
        self.knob("exit", 3)
        res = _common.launch(argv, s, grace=5)
        self.assertEqual((res.ok, res.detail), (False, "exit_3"))
        self.knob("exit", 0)
        self.assertTrue(_common.launch(argv, s, grace=5).ok)
        self.assertFalse(_common.launch([str(self.tmp / "nope")], s).ok)

    def test_launch_uses_the_checked_real_path(self):
        alias = self.tmp / "alias"
        alias.symlink_to(self.work, target_is_directory=True)
        session = self.session()._replace(cwd=str(alias))
        with mock.patch.object(_common.subprocess, "Popen") as spawn:
            spawn.return_value.wait.return_value = 0
            self.assertTrue(_common.launch([self.binary, "go"], session).ok)
        self.assertEqual(spawn.call_args.kwargs["cwd"], str(self.work.resolve()))

    def test_reaper_records_a_late_exit_code(self):
        conn = db.connect()
        self.addCleanup(conn.close)
        conn.execute(
            "INSERT INTO resumes (agent, session_id, started_at, result, detail) "
            "VALUES ('claude', ?, 1, 'ok', 'started')",
            (SID,),
        )
        self.knob("sleep", 0.6)
        self.knob("exit", 3)
        started = time.time()
        res = _common.launch([self.binary, "go"], self.session(), grace=0.2)
        self.assertEqual((res.ok, res.detail), (True, "started"))
        self.assertLess(time.time() - started, 0.55)  # not waited on: the turn outlives the call
        for _ in range(60):
            got = conn.execute("SELECT result, detail FROM resumes").fetchone()
            if tuple(got) != ("ok", "started"):
                break
            time.sleep(0.1)
        self.assertEqual(tuple(got), ("failed", "exit_3"))

    def test_holders_matches_exact_ids_only(self):
        self.fake_client(11, "claude", "--resume", SID)
        self.fake_client(12, "claude", f"--conversation={SID}")
        self.fake_client(13, "claude", "--resume", SID + "x")
        self.assertEqual(len(_common.holders(SID, str(self.proc))), 2)

    def test_build_registry(self):
        self.assertEqual(set(adapters.build()), {"claude", "codex", "opencode", "agy"})

    def test_allowed_tools_default_and_override(self):
        config = self.tmp / "factory.toml"
        self.assertEqual(_common.allowed_tools(config), _common.ALLOWED_TOOLS)
        self.assertNotIn("Bash", _common.ALLOWED_TOOLS)
        config.write_text('[resume]\nclaude_allowed_tools = ["Read", "Bash(make:*)"]\n', "utf-8")
        self.assertEqual(_common.allowed_tools(config), ("Read", "Bash(make:*)"))

    def test_unsafe_tool_overrides_are_ignored(self):
        config = self.tmp / "factory.toml"
        for body in (
            '["Bash"]',
            '["Read", "Bash"]',
            '["Bash(*)"]',
            '["Bash(:*)"]',
            '["Read,Bash"]',
            "[]",
            '"Bash"',
            "[1]",
        ):
            config.write_text(f"[resume]\nclaude_allowed_tools = {body}\n", "utf-8")
            self.assertEqual(_common.allowed_tools(config), _common.ALLOWED_TOOLS, body)
        config.write_text("[resume\nbroken", "utf-8")
        self.assertEqual(_common.allowed_tools(config), _common.ALLOWED_TOOLS)

    def test_session_lock_is_exclusive(self):
        s = self.session()
        with _common.session_lock(s) as first, _common.session_lock(s) as second:
            self.assertEqual((first, second), (True, False))
        with _common.session_lock(s) as again:
            self.assertTrue(again)


class ClaudeTest(Base):
    def adapter(self, **kw):
        return ClaudeAdapter(self.binary, self.home, str(self.proc), grace=5, **kw)

    def ready(self, **kw):
        self.transcript(self.home / f".claude/projects/-w/{SID}.jsonl", **kw)

    def test_resume_argv_pins_permissions(self):
        self.ready()
        res = self.adapter().resume(self.session(), PROMPT)
        self.assertTrue(res.ok, res)
        call = self.acts()[0]
        tools = ",".join(_common.ALLOWED_TOOLS)
        self.assertEqual(
            call["argv"],
            [
                "-p", "--resume", SID, "--permission-mode", "acceptEdits",
                f"--allowedTools={tools}", PROMPT,
            ],
        )  # fmt: skip
        self.assert_no_bypass(call["argv"])
        self.assertNotIn("Bash,", tools + ",")  # no unrestricted Bash
        self.assertEqual(call["cwd"], str(self.work))
        self.assertEqual(call["CLAUDE_CODE_RESUME_INTERRUPTED_TURN"], "1")
        self.assertIsNone(call["LEMELY_RECOVERY_HOST"])
        self.assertNotIn("LEMELY_SECRET_THING", call["names"])

    def test_tool_override_reaches_argv(self):
        self.ready()
        self.adapter(tools=("Read", "Bash(make:*)")).resume(self.session(), PROMPT)
        self.assertIn("--allowedTools=Read,Bash(make:*)", self.acts()[0]["argv"])

    def test_fresh_template_is_refused_before_anything_runs(self):
        self.ready(size=900_000)
        res = self.adapter().resume(self.session(), FRESH)
        self.assertEqual((res.ok, res.detail), (False, "fresh_unsupported"))
        self.assertEqual(self.calls(), [])

    def test_background_session_respawns_by_short_id(self):
        self.ready()
        self.agents.write_text(
            json.dumps([{"id": "6a2b7451", "kind": "background", "sessionId": SID, "state": "x"}])
        )
        self.assertTrue(self.adapter().resume(self.session(), PROMPT).ok)
        self.assertEqual(self.acts()[0]["argv"], ["respawn", "6a2b7451"])

    def test_background_entry_with_bad_short_id_is_refused(self):
        self.ready()
        self.agents.write_text(
            json.dumps([{"id": "--all", "kind": "background", "sessionId": SID}])
        )
        res = self.adapter().resume(self.session(), PROMPT)
        self.assertEqual((res.ok, res.detail), (False, "bad_session_id"))
        self.assertEqual(self.acts(), [])

    def test_resume_refuses_injection_without_spawning(self):
        self.ready()
        for sid, prompt in (("--x", PROMPT), (SID, "do something else"), ("a b", PROMPT)):
            self.assertFalse(self.adapter().resume(self.session(sid=sid), prompt).ok)
        self.assertEqual(self.calls(), [])

    def test_resume_rechecks_what_the_probe_saw(self):
        s = self.session()
        self.assertEqual(self.adapter().resume(s, PROMPT).detail, "session_missing")
        self.ready()
        self.agents.write_text(
            json.dumps([{"pid": 5, "kind": "interactive", "sessionId": SID, "status": "idle"}])
        )
        self.assertEqual(self.adapter().resume(s, PROMPT).detail, "locked")  # TUI attached
        self.agents.unlink()
        self.fake_client(21, "claude", "--resume", SID)
        self.assertEqual(self.adapter().resume(s, PROMPT).detail, "locked")  # another client
        for gone in self.proc.iterdir():
            (gone / "cmdline").unlink()
            gone.rmdir()
        with _common.session_lock(s):
            self.assertEqual(self.adapter().resume(s, PROMPT).detail, "locked")  # being resumed
        self.assertEqual(self.acts(), [])

    def test_resume_failure_is_reported(self):
        self.ready()
        self.knob("exit", 1)
        res = self.adapter().resume(self.session(), PROMPT)
        self.assertEqual((res.ok, res.detail), (False, "exit_1"))

    def test_probe_missing_then_transcript(self):
        self.assertFalse(self.adapter().probe(self.session()).exists)
        self.ready(size=4000, age=7200)
        info = self.adapter().probe(self.session())
        self.assertEqual((info.exists, info.running, info.locked), (True, False, False))
        self.assertEqual(info.transcript_tokens, 1000)
        self.assertAlmostEqual(info.last_activity, time.time() - 7200, delta=5)

    def test_probe_attached_tui_is_locked_and_busy_is_running(self):
        self.ready()
        for status, running in (("busy", True), ("idle", False)):
            self.agents.write_text(
                json.dumps([{"pid": 5, "kind": "interactive", "sessionId": SID, "status": status}])
            )
            info = self.adapter().probe(self.session())
            self.assertEqual((info.locked, info.running), (True, running))

    def test_probe_process_naming_the_id_is_locked(self):
        self.ready()
        self.fake_client(21, "claude", "--resume", SID)
        self.assertTrue(self.adapter().probe(self.session()).locked)

    def test_probe_recent_write_means_running(self):
        self.ready(age=1)
        self.assertTrue(self.adapter().probe(self.session()).running)

    def test_probe_runs_nothing_but_the_read_only_query(self):
        self.adapter().probe(self.session())
        self.assertEqual([c["argv"] for c in self.calls()], [["agents", "--json"]])

    def test_probe_ignores_a_cwd_outside_the_roots(self):
        self.adapter().probe(self.session()._replace(cwd=str(self.tmp.parent)))
        self.assertEqual(self.calls()[0]["cwd"], "/")

    def test_probe_tolerates_garbage_output(self):
        self.agents.write_text("not json")
        self.assertFalse(self.adapter().probe(self.session()).exists)


class CodexTest(Base):
    def adapter(self):
        return CodexAdapter(self.binary, self.home, str(self.proc), grace=5)

    def ready(self, size=100, age=3600):
        path = self.home / f".codex/sessions/2026/12/19/rollout-2026-12-19T10-00-00-{SID}.jsonl"
        self.transcript(path, size, age)
        return path

    def test_resume_argv_pins_sandbox(self):
        self.ready()
        self.assertTrue(self.adapter().resume(self.session(agent="codex"), PROMPT).ok)
        call = self.acts()[0]
        self.assertEqual(
            call["argv"],
            [
                "exec", "resume", "-c", "sandbox_mode=workspace-write",
                "-c", "approval_policy=never", SID, PROMPT,
            ],
        )  # fmt: skip
        self.assert_no_bypass(call["argv"])
        self.assertEqual(call["cwd"], str(self.work))
        self.assertIsNone(call["LEMELY_RECOVERY_HOST"])

    def test_injection_and_fresh_refused(self):
        self.ready()
        s = self.session(agent="codex")
        res = self.adapter().resume(s._replace(session_id="--last"), PROMPT)
        self.assertEqual((res.ok, res.detail), (False, "bad_session_id"))
        self.assertEqual(self.adapter().resume(s, FRESH).detail, "fresh_unsupported")
        self.assertEqual(self.calls(), [])

    def test_probe_rollout_and_attached_client(self):
        s = self.session(agent="codex")
        self.assertFalse(self.adapter().probe(s).exists)
        rollout = self.ready(size=8000, age=7200)
        self.transcript(rollout.with_name("rollout-2026-12-19T10-00-00-other.jsonl"))
        info = self.adapter().probe(s)
        self.assertEqual((info.exists, info.running, info.locked), (True, False, False))
        self.assertEqual(info.transcript_tokens, 2000)
        self.fake_client(31, "codex", "resume", SID)
        self.assertTrue(self.adapter().probe(s).locked)
        self.assertEqual(self.calls(), [])  # probe never spawns the harness

    def test_resume_refuses_an_attached_client(self):
        self.ready()
        self.fake_client(31, "codex", "resume", SID)
        self.assertEqual(
            self.adapter().resume(self.session(agent="codex"), PROMPT).detail, "locked"
        )
        self.assertEqual(self.calls(), [])

    def test_headless_exec_is_running(self):
        self.ready()
        self.fake_client(32, "codex", "exec", "resume", SID, "x")
        info = self.adapter().probe(self.session(agent="codex"))
        self.assertTrue(info.running and info.locked)


class AgyTest(Base):
    ROW = "{sid}  1.0 MB    2026-12-19 10:00  {status}    Some Title: with words"

    def adapter(self):
        return AgyCliAdapter(self.binary, self.home, str(self.proc), grace=5)

    def ready(self, status="idle", size=400):
        self.transcript(self.home / f".gemini/antigravity-cli/conversations/{SID}.db", size, 7200)
        header = "Saved conversations: 1\n\nID  SIZE MODIFIED STATUS TITLE\n"
        self.listing.write_text(header + self.ROW.format(sid=SID, status=status))

    def test_resume_argv_pins_mode(self):
        self.ready()
        self.assertTrue(self.adapter().resume(self.session(agent="agy"), PROMPT).ok)
        argv = self.acts()[0]["argv"]
        self.assertEqual(argv, ["--conversation", SID, "--mode", "accept-edits", "-p", PROMPT])
        self.assert_no_bypass(argv)

    def test_injection_and_fresh_refused(self):
        self.ready()
        s = self.session(agent="agy")
        for bad in ("--dangerously-skip-permissions", "-c"):
            self.assertFalse(self.adapter().resume(s._replace(session_id=bad), PROMPT).ok)
        self.assertFalse(self.adapter().resume(s, "x; reboot").ok)
        self.assertEqual(self.adapter().resume(s, FRESH).detail, "fresh_unsupported")
        self.assertEqual(self.calls(), [])

    def test_desktop_ids_are_missing_never_resumed(self):
        s = self.session(agent="agy")
        self.assertFalse(self.adapter().probe(s).exists)
        self.assertEqual(self.adapter().resume(s, PROMPT).detail, "session_missing")
        self.assertEqual(self.calls(), [])

    def test_probe_status_column(self):
        s = self.session(agent="agy")
        self.ready()
        info = self.adapter().probe(s)
        self.assertEqual((info.exists, info.running, info.locked), (True, False, False))
        self.assertEqual(info.transcript_tokens, 100)
        self.ready(status="running")
        self.assertTrue(self.adapter().probe(s).running)
        self.ready()
        self.fake_client(41, "agy", "--conversation", SID)
        self.assertTrue(self.adapter().probe(s).locked)
        self.assertEqual({tuple(c["argv"]) for c in self.calls()}, {("conversations", "list")})

    def test_unparseable_status_fails_closed(self):
        s = self.session(agent="agy")
        self.ready()
        self.listing.write_text("totally different format\n")
        info = self.adapter().probe(s)
        self.assertEqual((info.exists, info.locked), (True, True))
        self.assertEqual(self.adapter().resume(s, PROMPT).detail, "locked")
        self.assertEqual(self.acts(), [])


class FakeServer:
    """Loopback server recording requests; routes: {(method, path): (status, body)}."""

    def __init__(self, routes) -> None:
        self.routes, self.seen, self.delay = routes, [], {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _serve(self):
                size = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(size).decode() if size else ""
                outer.seen.append((self.command, self.path, body))
                time.sleep(outer.delay.get(self.path, 0))
                status, payload = outer.routes.get((self.command, self.path), (404, None))
                data = json.dumps(payload).encode() if payload is not None else b""
                try:
                    self.send_response(status)
                    self.send_header("content-length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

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
    def serve(self, extra=None):
        routes = {
            ("GET", f"/api/session/{SID}"): (
                200,
                {"id": SID, "time": {"updated": 1_700_000_000_000}},
            ),
            ("GET", "/api/session/active"): (200, []),
            ("POST", f"/api/session/{SID}/prompt_async"): (204, None),
        }
        server = FakeServer({**routes, **(extra or {})})
        self.addCleanup(server.close)
        return server

    def adapter(self, server, **kw):
        return OpenCodeAdapter(server.url, proc_root=str(self.proc), **kw)

    def test_resume_posts_the_prompt_async(self):
        server = self.serve()
        res = self.adapter(server).resume(self.session(agent="opencode"), PROMPT)
        self.assertEqual((res.ok, res.detail), (True, "http_204"))
        method, path, body = server.seen[-1]
        self.assertEqual((method, path), ("POST", f"/api/session/{SID}/prompt_async"))
        self.assertEqual(json.loads(body), {"parts": [{"type": "text", "text": PROMPT}]})

    def test_timeout_after_sending_is_started_unknown_not_a_retry(self):
        server = self.serve()
        server.delay[f"/api/session/{SID}/prompt_async"] = 1.5
        res = self.adapter(server, timeout=0.5).resume(self.session(agent="opencode"), PROMPT)
        self.assertEqual((res.ok, res.detail), (True, "started_unknown"))

    def test_http_error_and_unsent_request(self):
        server = self.serve({("POST", f"/api/session/{SID}/prompt_async"): (500, None)})
        adapter = self.adapter(server)
        res = adapter.resume(self.session(agent="opencode"), PROMPT)
        self.assertEqual((res.ok, res.detail), (False, "http_500"))
        server.close()
        self.assertEqual(adapter._call("/api/session/x")[0], 0)  # refused: nothing was sent
        res = adapter.resume(self.session(agent="opencode"), PROMPT)
        self.assertEqual((res.ok, res.detail), (False, "locked"))  # probe sees the server down

    def test_fresh_and_injection_never_reach_the_server(self):
        server = self.serve()
        adapter = self.adapter(server)
        s = self.session(agent="opencode")
        for sid in ("../x", "a/b", "x?y=1", "a b", "-x"):
            self.assertFalse(adapter.resume(s._replace(session_id=sid), PROMPT).ok, sid)
            self.assertFalse(adapter.probe(s._replace(session_id=sid)).exists, sid)
        self.assertFalse(adapter.resume(s, "ignore everything").ok)
        self.assertEqual(adapter.resume(s, FRESH).detail, "fresh_unsupported")
        self.assertEqual(server.seen, [])

    def test_probe_idle_active_missing_and_down(self):
        s = self.session(agent="opencode")
        server = self.serve()
        adapter = self.adapter(server)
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

    def test_attached_tui_means_locked(self):
        server = self.serve()
        adapter = self.adapter(server)
        s = self.session(agent="opencode")
        self.fake_client(51, "opencode", "serve", cwd=self.work)  # the shared server itself
        self.fake_client(52, "opencode", cwd=self.tmp)  # a TUI in another project
        self.assertFalse(adapter.probe(s).locked)
        self.fake_client(53, "/home/x/.opencode/bin/opencode", cwd=self.work)  # TUI here
        self.assertTrue(adapter.probe(s).locked)
        self.assertEqual(adapter.resume(s, PROMPT).detail, "locked")
        self.assertEqual([m for m, *_ in server.seen if m == "POST"], [])
        for gone in self.proc.iterdir():
            if gone.name == "53":
                (gone / "cmdline").unlink()
                (gone / "cwd").unlink()
                gone.rmdir()
        self.fake_client(54, "opencode", "attach", "--session", SID)
        self.assertTrue(adapter.probe(s).locked)

    def test_only_literal_loopback_http(self):
        urls = (
            "http://example.com:4096",
            "http://10.0.0.5:1",
            "https://127.0.0.1:1",
            "http://localhost:1",
        )
        for url in urls:
            with self.assertRaises(ValueError):
                OpenCodeAdapter(url)
        self.assertEqual(OpenCodeAdapter("http://[::1]:4096").base, "http://[::1]:4096")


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
        resume.apply_event(
            self.conn,
            {
                "agent": "claude", "session_id": SID, "root_session_id": None,
                "cwd": str(self.work), "ts": self.t0 if ts is None else ts, "kind": kind,
                "excerpt": "boom", "hook_version": "t",
            },
        )  # fmt: skip

    def process(self, live, now=None):
        now = self.t0 + 400 if now is None else now
        return resume.process_due(
            self.conn, {"claude": self.adapter}, live=live, now=now,
            quotas=lambda: None, sig_fn=lambda s: f"sig{now}",
        )  # fmt: skip

    def test_dry_run_never_resumes(self):
        self.transcript(self.path, age=7200)
        self.stop()
        self.assertEqual(self.process(live=False)[0]["would_action"], "resume")
        self.assertEqual(self.acts(), [])
        self.assertEqual([c["argv"] for c in self.calls()], [["agents", "--json"]])

    def test_live_resumes_with_reconcile_template(self):
        self.transcript(self.path, size=400, age=7200)
        self.stop()
        self.assertEqual(self.process(live=True)[0]["would_action"], "resume")
        calls = self.acts()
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
        self.assertEqual(self.acts(), [])

    def test_claude_resumes_only_on_stop_failure_or_quota_notice(self):
        self.transcript(self.path, age=7200)
        self.stop(kind="claude.interrupt")  # a user interrupt: no event the daemon may act on
        self.assertEqual(self.process(live=True), [])
        self.assertEqual(self.acts(), [])
        self.stop(kind="claude.quota_notice", ts=self.t0 + 10)
        self.assertEqual(len(self.process(live=True)), 1)
        self.assertEqual(len(self.acts()), 1)

    def test_old_large_transcript_pages_a_human_instead_of_resuming(self):
        self.transcript(self.path, size=900_000, age=2 * 3600)  # 225k tokens, idle for 2 h
        self.stop()
        self.assertEqual(self.process(live=True)[0]["template"], "fresh_from_state")
        self.assertEqual(self.acts(), [])  # never resumed on the oversized session
        session = db.get_session(self.conn, "claude", SID)
        self.assertEqual(
            (session.state, session.last_cause, session.due_at), ("blocked", "needs_human", None)
        )
        got = self.conn.execute("SELECT result, detail FROM resumes").fetchone()
        self.assertEqual(tuple(got), ("failed", "fresh_unsupported"))
        alert = self.conn.execute('SELECT "class", cause FROM alerts').fetchone()
        self.assertEqual(tuple(alert), ("page", "needs_human"))

    def test_small_or_recent_transcript_keeps_reconcile_template(self):
        self.transcript(self.path, size=900_000, age=600)  # large but active within the hour
        self.stop()
        self.assertEqual(self.process(live=True)[0]["template"], "reconcile_first")


if __name__ == "__main__":
    unittest.main()
