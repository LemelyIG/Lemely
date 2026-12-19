"""Tests for the feedback ledger (contract section 8).

Run: PYTHONPATH=scripts/agent python3 -m unittest factory.tests.test_feedback
"""

# ruff: noqa: ANN001, ANN003, ANN201, ANN202
import json
import multiprocessing
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "scripts/agent"))

from factory import feedback as fb  # noqa: E402

SHIM = ROOT / "scripts/agent/feedback"
SESSION = "01234567-89ab-4cde-8f01-23456789abcd"


def claude(prompt="please add tests", **extra):
    return {
        "hook_event_name": "UserPromptSubmit",
        "session_id": SESSION,
        "cwd": "/x",
        "prompt": prompt,
        **extra,
    }


def agy(text="ship it", **extra):
    base = {
        "hookEventName": "PreInvocation",
        "conversationId": SESSION,
        "invocationNum": 0,
        "lastUserInput": text,
    }
    return {**base, **extra}


def _append_many(args):
    path, tag, count = args
    for i in range(count):
        fb.append_line(Path(path), json.dumps({"event_id": f"{tag}-{i}", "pad": "x" * 30000}))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "feedback"
        self.env = {"LEMELY_FEEDBACK_DIR": str(self.dir), "HOME": self.tmp.name}

    def events(self):
        path = self.dir / "events.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def hook(self, agent, payload, env=None):
        return subprocess.run(
            [sys.executable, str(SHIM), "capture", agent],
            input=json.dumps(payload),
            env={**os.environ, **self.env, **(env or {})},
            capture_output=True,
            text=True,
            check=False,
        )


class CaptureRules(Base):
    def test_typed_turns_are_captured_for_every_harness(self):
        cases = [
            ("claude", claude()),
            ("codex", claude()),
            ("agy", agy()),
            ("opencode", {"sessionID": "ses_1", "text": "hello", "cwd": "/x"}),
        ]
        for agent, payload in cases:
            self.assertTrue(fb.capture(agent, payload, self.env), agent)
        self.assertEqual(
            [e["agent"] for e in self.events()], ["claude", "codex", "agy", "opencode"]
        )

    def test_agy_only_first_invocation_of_a_root_conversation(self):
        self.assertFalse(fb.capture("agy", agy(invocationNum=1), self.env))
        self.assertFalse(fb.capture("agy", agy(invocationNum=None), self.env))
        self.assertFalse(fb.capture("agy", agy(rootConversationId="other-root"), self.env))
        self.assertTrue(fb.capture("agy", agy(rootConversationId=SESSION), self.env))
        self.assertTrue(fb.capture("agy", agy(rootConversationId=None), self.env))
        self.assertEqual(len(self.events()), 2)

    def test_subagent_turns_never_captured(self):
        for extra in (
            {"agent_id": "a1"},
            {"agent_type": "worker"},
            {"isSidechain": True},
            {"parent_session_id": "p"},
        ):
            self.assertFalse(fb.capture("claude", claude(**extra), self.env), extra)
        self.assertFalse(
            fb.capture("opencode", {"sessionID": "s", "text": "hi", "parentID": "p"}, self.env)
        )
        self.assertFalse(
            fb.capture("opencode", {"sessionID": "s", "text": "hi", "synthetic": True}, self.env)
        )
        self.assertEqual(self.events(), [])

    def test_tool_results_and_other_events_never_captured(self):
        for event in ("PostToolUse", "PreToolUse", "Stop", "SessionStart", "Notification"):
            payload = {**claude(), "hook_event_name": event, "tool_response": "secret output"}
            self.assertFalse(fb.capture("claude", payload, self.env), event)
        self.assertFalse(
            fb.capture(
                "claude", {"hook_event_name": "UserPromptSubmit", "session_id": "s"}, self.env
            )
        )
        self.assertFalse(fb.capture("agy", agy(hookEventName="Stop"), self.env))
        self.assertFalse(
            fb.capture(
                "agy",
                {"hookEventName": "PreToolUse", "conversationId": "c", "invocationNum": 0},
                self.env,
            )
        )
        self.assertEqual(self.events(), [])

    def test_system_and_synthetic_messages_never_captured(self):
        for text in (
            "<system-reminder>be terse</system-reminder>",
            "<task-notification>done</task-notification>",
            "<SYSTEM_MESSAGE>lead brief</SYSTEM_MESSAGE>",
            "<local-command-stdout>x</local-command-stdout>",
            "   ",
            "",
            None,
            42,
        ):
            self.assertFalse(fb.capture("claude", claude(prompt=text), self.env), text)
            self.assertFalse(fb.capture("agy", agy(text=text), self.env), text)
        self.assertEqual(self.events(), [])

    def test_agy_user_request_wrapper_is_stripped(self):
        fb.capture("agy", agy("<USER_REQUEST>\nfix the bug\n</USER_REQUEST>"), self.env)
        self.assertEqual(self.events()[0]["text"], "fix the bug")

    def test_unknown_agent_and_bad_payload_are_ignored(self):
        self.assertFalse(fb.capture("vim", claude(), self.env))
        self.assertFalse(fb.capture("claude", ["not", "a", "dict"], self.env))
        self.assertFalse(fb.capture("claude", "text", self.env))
        self.assertFalse(self.dir.exists())

    def test_record_matches_the_contract(self):
        fb.capture(
            "claude",
            claude("hello there"),
            {**self.env, "LEMELY_AGENT_INITIATIVE": "2026-12-19-software-factory"},
        )
        (event,) = self.events()
        self.assertEqual(
            set(event),
            {
                "v",
                "event_id",
                "ts",
                "agent",
                "session_id",
                "root_session_id",
                "cwd",
                "initiative",
                "turn_index",
                "text",
                "turn_class",
            },
        )
        self.assertEqual((event["v"], event["agent"], event["session_id"]), (1, "claude", SESSION))
        self.assertEqual(
            (event["initiative"], event["turn_class"], event["text"]),
            ("2026-12-19-software-factory", None, "hello there"),
        )
        self.assertRegex(event["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertRegex(event["event_id"], r"^[0-9a-f-]{36}$")


class Initiative(Base):
    def test_binding_then_active_without_git(self):
        repo = Path(self.tmp.name) / "repo"
        (repo / ".git").mkdir(parents=True)
        bindings = repo / ".superpowers/sdd/.bindings/claude"
        bindings.mkdir(parents=True)
        (bindings / SESSION).write_text("bound-initiative\n")
        (repo / ".superpowers/sdd/ACTIVE").write_text("active-initiative\n")
        sub = repo / "src"
        sub.mkdir()
        fb.capture("claude", claude(cwd=str(sub)), self.env)
        fb.capture("claude", claude(cwd=str(sub), session_id="other"), self.env)
        fb.capture("claude", claude(cwd="/nonexistent/dir"), self.env)
        self.assertEqual(
            [e["initiative"] for e in self.events()],
            ["bound-initiative", "active-initiative", None],
        )

    def test_linked_worktree_finds_the_main_checkouts_bindings(self):
        main = Path(self.tmp.name) / "main"
        (main / ".git/worktrees/lane").mkdir(parents=True)
        (main / ".superpowers/sdd").mkdir(parents=True)
        (main / ".superpowers/sdd/ACTIVE").write_text("from-main\n")
        lane = Path(self.tmp.name) / "lane"
        lane.mkdir()
        (lane / ".git").write_text(f"gitdir: {main}/.git/worktrees/lane\n")
        fb.capture("claude", claude(cwd=str(lane)), self.env)
        self.assertEqual(self.events()[0]["initiative"], "from-main")

    def test_invalid_names_are_ignored(self):
        fb.capture("claude", claude(), {**self.env, "LEMELY_AGENT_INITIATIVE": "../../etc"})
        self.assertIsNone(self.events()[0]["initiative"])


class Redaction(unittest.TestCase):
    def test_secrets_emails_and_tokens_are_masked(self):
        samples = {
            "mail me at jane.doe+x@example.co.uk now": "jane.doe",
            "use sk-abcdefghijklmnopqrstuvwx": "sk-abcdefgh",
            "ghp_abcdefghijklmnopqrstuvwxyz0123456789": "ghp_abcdef",
            "Authorization: Bearer abc.def-ghi_jklmnop": "abc.def-ghi",
            "password=hunter2hunter2": "hunter2",
            "API_KEY: s3cr3tvalue": "s3cr3tvalue",
            "aws AKIAABCDEFGHIJKLMNOP here": "AKIAABCD",
            "postgres://admin:pw123@db.local/x": "pw123",
            "eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4": "eyJhbGci",
            "key 0123456789abcdef0123456789abcdef0123 end": "0123456789abcdef0123",
            "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBg\n-----END PRIVATE KEY-----": "MIIEvQ",
            "see /home/sico/Code/Lemely/x": "sico",
        }
        for text, leaked in samples.items():
            out = fb.redact(text)
            self.assertNotIn(leaked, out, text)
            self.assertNotEqual(out, text)

    def test_ordinary_text_survives(self):
        text = "Please rename scripts/agent/feedback and keep PRs under 800 lines."
        self.assertEqual(fb.redact(text), text)

    def test_capped_at_4000_chars(self):
        self.assertEqual(len(fb.redact("word " * 5000)), fb.MAX_TEXT)

    def test_ledger_never_holds_the_raw_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"LEMELY_FEEDBACK_DIR": tmp}
            fb.capture("claude", claude("token=abcdef123456 and bob@example.com"), env)
            raw = (Path(tmp) / "events.jsonl").read_text()
            self.assertNotIn("abcdef123456", raw)
            self.assertNotIn("bob@example.com", raw)


class FileModes(Base):
    def test_dir_0700_file_0600_even_with_open_umask(self):
        old = os.umask(0)
        self.addCleanup(os.umask, old)
        fb.capture("claude", claude(), self.env)
        self.assertEqual(stat.S_IMODE(self.dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.dir / "events.jsonl").stat().st_mode), 0o600)

    def test_existing_loose_modes_are_tightened(self):
        self.dir.mkdir(mode=0o755)
        self.dir.chmod(0o755)
        path = self.dir / "events.jsonl"
        path.write_text("")
        path.chmod(0o666)
        fb.capture("claude", claude(), self.env)
        self.assertEqual(stat.S_IMODE(self.dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_symlinked_ledger_is_refused(self):
        self.dir.mkdir(mode=0o700)
        target = Path(self.tmp.name) / "elsewhere"
        target.write_text("")
        (self.dir / "events.jsonl").symlink_to(target)
        with self.assertRaises(OSError):
            fb.capture("claude", claude(), self.env)
        self.assertEqual(target.read_text(), "")

    def test_symlinked_dir_is_refused(self):
        real = Path(self.tmp.name) / "real"
        real.mkdir()
        self.dir.symlink_to(real)
        with self.assertRaises(ValueError):
            fb.capture("claude", claude(), self.env)
        self.assertEqual(list(real.iterdir()), [])


class Hook(Base):
    def test_shim_captures_and_is_silent(self):
        done = self.hook("claude", claude("typed by owner"))
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        self.assertEqual(self.events()[0]["text"], "typed by owner")

    def test_shim_ignores_non_owner_input_and_still_exits_zero(self):
        for agent, payload in (
            ("agy", agy(invocationNum=3)),
            ("claude", claude(agent_id="a")),
            ("codex", {"x": 1}),
        ):
            done = self.hook(agent, payload)
            self.assertEqual((done.returncode, done.stdout), (0, ""))
        self.assertEqual(self.events(), [])

    def test_shim_fails_open_on_garbage_and_unwritable_ledger(self):
        run = subprocess.run(
            [sys.executable, str(SHIM), "capture", "claude"],
            input="{not json",
            env={**os.environ, **self.env},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual((run.returncode, run.stdout, run.stderr), (0, "", ""))
        blocked = Path(self.tmp.name) / "file"
        blocked.write_text("x")
        done = self.hook("claude", claude(), {"LEMELY_FEEDBACK_DIR": str(blocked / "sub")})
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))

    def test_hook_stays_fast(self):
        self.hook("claude", claude())  # warm the bytecode cache
        import time

        started = time.perf_counter()
        self.hook("claude", claude())
        self.assertLess(
            time.perf_counter() - started, 0.5
        )  # process start included; loose on purpose


class Concurrency(Base):
    def test_parallel_appends_keep_every_line_whole(self):
        path = self.dir / "events.jsonl"
        fb.private_dir(self.dir)
        jobs = [(str(path), f"w{n}", 25) for n in range(8)]
        with multiprocessing.Pool(8) as pool:
            pool.map(_append_many, jobs)
        lines = path.read_text().splitlines()
        self.assertEqual(len(lines), 200)
        ids = {json.loads(line)["event_id"] for line in lines}
        self.assertEqual(len(ids), 200)

    def test_parallel_hooks_each_append_one_line(self):
        procs = [
            subprocess.Popen(
                [sys.executable, str(SHIM), "capture", "claude"],
                stdin=subprocess.PIPE,
                env={**os.environ, **self.env},
                text=True,
            )
            for _ in range(12)
        ]
        for proc in procs:
            proc.communicate(json.dumps(claude("parallel turn")))
        self.assertEqual(len(self.events()), 12)
        self.assertEqual(len({e["event_id"] for e in self.events()}), 12)


if __name__ == "__main__":
    unittest.main()
