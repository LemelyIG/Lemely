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
from types import MappingProxyType
from unittest import mock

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


def agy(text="ship it", drop=(), **extra):
    base = {
        "hookEventName": "PreInvocation",
        "conversationId": SESSION,
        "rootConversationId": SESSION,  # a top-level conversation is its own root
        "invocationNum": 0,
        "lastUserInput": text,
    }
    return {k: v for k, v in {**base, **extra}.items() if k not in drop}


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
        self.assertEqual(len(self.events()), 1)

    def test_agy_without_a_root_id_is_never_captured(self):
        # A missing or empty root might be a subagent brief: fail closed.
        self.assertFalse(fb.capture("agy", agy(drop=("rootConversationId",)), self.env))
        self.assertFalse(fb.capture("agy", agy(rootConversationId=None), self.env))
        self.assertFalse(fb.capture("agy", agy(rootConversationId=""), self.env))
        self.assertEqual(self.events(), [])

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
            "This session is being continued from a previous conversation that ran out of context.",
            "   ",
            "",
            None,
            42,
        ):
            self.assertFalse(fb.capture("claude", claude(prompt=text), self.env), text)
            self.assertFalse(fb.capture("agy", agy(text=text), self.env), text)
        self.assertEqual(self.events(), [])

    def test_lemely_continuations_never_captured(self):
        from factory import resume, stophook

        texts = [stophook.GATE_MESSAGE, stophook.KEEP_GOING_MESSAGE, stophook.COMPOUND_MESSAGE]
        fields = {
            "cause": "quota",
            "state_path": "/s/STATE.md",
            "initiative": "i",
            "worktree": "/w",
        }
        texts += [template.format(**fields) for template in resume.TEMPLATES.values()]
        for text in texts:
            for agent, payload in (
                ("claude", claude(prompt=text)),
                ("agy", agy(text=text)),
                ("opencode", {"sessionID": "ses_1", "text": text, "cwd": "/x"}),
            ):
                self.assertFalse(fb.capture(agent, payload, self.env), (agent, text))
        self.assertEqual(self.events(), [])

    def test_opencode_plugin_payload_maps_to_ledger_fields(self):
        payload = {"sessionID": "ses_1", "text": "hello", "cwd": "/x", "type": "prompt"}
        self.assertTrue(fb.capture("opencode", payload, self.env))
        event = self.events()[0]
        self.assertEqual(event["session_id"], "ses_1")
        self.assertIsNone(event["root_session_id"])  # the plugin forwards root sessions only
        self.assertEqual(event["turn_index"], -1)  # the hook carries no turn number
        self.assertEqual(event["text"], "hello")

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
        # Secret-looking fixtures are assembled at run time so no scanner flags them.
        pem = "-----BEGIN " + "PRIVATE KEY-----\nMIIEvQIBADANBg\n-----END " + "PRIVATE KEY-----"
        jwt = ".".join(["eyJhbGciOiJIUzI1", "eyJzdWIiOiIxMjM0", "SflKxwRJSMeKKF2QT4"])
        samples = {
            "mail me at jane.doe+x@example.co.uk now": "jane.doe",
            "use sk" + "-abcdefghijklmnopqrstuvwx": "abcdefghijkl",
            "gh" + "p_abcdefghijklmnopqrstuvwxyz0123456789": "abcdefghijkl",
            "Authorization: Bearer abc.def-ghi_jklmnop": "abc.def-ghi",
            "password" + "=hunter2hunter2": "hunter2",
            "API_" + "KEY: s3cr3tvalue": "s3cr3tvalue",
            '{"api_' + 'key": "s3cr3tvalue"}': "s3cr3tvalue",
            "the password" + " is hunter2hunter2 ok": "hunter2",
            "my token" + " is abc123xyz": "abc123xyz",
            "aws AKIA" + "ABCDEFGHIJKLMNOP here": "ABCDEFGHIJKLMNOP",
            "postgres://admin:pw123@db.local/x": "pw123",
            jwt: "SflKxwRJSMeKKF2QT4",
            "key 0123456789abcdef0123456789abcdef0123 end": "0123456789abcdef0123",
            pem: "MIIEvQ",
            "see /home/sico/Code/Lemely/x": "sico",
            "call me on +20 100 123 4567 please": "123 4567",
            "my number is 01012345678": "01012345678",
            "reach (415) 555-0132 today": "555-0132",
        }
        for text, leaked in samples.items():
            self.assertIn(leaked, text)
            out = fb.redact(text)
            self.assertNotIn(leaked, out, text)
            self.assertNotEqual(out, text)

    def test_dates_and_counts_are_not_mistaken_for_phones(self):
        text = "on 2026-12-19 we merged 12 PRs at 22:37:02 across 1200 lines"
        self.assertEqual(fb.redact(text), text)

    def test_benign_numbers_and_shas_are_kept(self):
        sha = "3f9c2a1b7d4e5f60718293a4b5c6d7e8f9012345"
        cases = (
            f"merged as {sha}",
            f"commit {sha} broke it",
            f"HEAD is `{sha}`",
            f"pin actions/checkout@{sha}",
            f"commit {sha} then commit {sha[::-1]}",
            "started at 1797876863 and again at 1012345678",
            "see PR #604 and issue 12345678901",
            "bump to v2.3.2 then 10.12.345",
            "serve on port 8080",
            "short sha 3f9c2a1 is fine",
        )
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(fb.redact(text), text)

    def test_sensitive_numbers_and_hex_still_masked(self):
        sha = "3f9c2a1b7d4e5f60718293a4b5c6d7e8f9012345"
        cases = (
            ("value " + "ab" * 32 + " end", "ab" * 32),
            ("sha256 " + "cd" * 32, "cd" * 32),
            (f"token {sha}", sha),
            ("token" + f"={sha}", sha),
            (f"commit secret {sha}", sha),
            (f"token sha {sha}", sha),
            (f"my api key, commit {sha}", sha),
            (f"Bearer HEAD {sha}", sha),
            (f"secret @{sha}", sha),
            (f"git@{sha}", sha),
            (f"x @{sha}", sha),
            (sha, sha),
            ("+20 10 1234 5678", "1234 5678"),
            ("0020 1012345678", "1012345678"),
            ("01012345678", "01012345678"),
            ("call 010-1234-5678", "1234-5678"),
            ("+1 (555) 123-4567", "123-4567"),
        )
        for text, leaked in cases:
            with self.subTest(text=text):
                self.assertNotIn(leaked, fb.redact(text))

    def test_shield_marker_in_input_cannot_restore_secrets(self):
        sha = "3f9c2a1b7d4e5f60718293a4b5c6d7e8f9012345"
        out = fb.redact(f"\x000\x00 commit {sha} and {'ef' * 20}")
        self.assertIn(sha, out)
        self.assertNotIn("ef" * 20, out)
        self.assertNotIn("\x00", out)
        self.assertEqual(fb.redact("\x000\x00"), "0")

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

    def test_dir_that_is_not_a_directory_is_refused(self):
        self.dir.write_text("not a dir")
        with self.assertRaises(OSError):
            fb.private_dir(self.dir)

    def test_dir_owned_by_someone_else_is_refused(self):
        self.dir.mkdir(mode=0o700)
        with mock.patch("os.getuid", return_value=os.getuid() + 1), self.assertRaises(ValueError):
            fb.private_dir(self.dir)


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


class HookConfigs(Base):
    """The registered commands must never block a prompt (Codex blocks on exit 2)."""

    CONFIGS = MappingProxyType(
        {
            "claude": ".claude/settings.json",
            "codex": ".codex/hooks.json",
            "agy": ".agents/hooks.json",
        }
    )

    def command(self, agent):
        found = []

        def walk(node):
            if isinstance(node, dict):
                if "scripts/agent/feedback" in str(node.get("command", "")):
                    found.append(node["command"])
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(json.loads((ROOT / self.CONFIGS[agent]).read_text()))
        self.assertEqual(len(found), 1, agent)
        return found[0]

    def run_command(self, agent, payload, cwd, env=None):
        return subprocess.run(
            ["sh", "-c", self.command(agent)],
            input=json.dumps(payload),
            cwd=cwd,
            env={**os.environ, **self.env, **(env or {})},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_every_command_swallows_failure(self):
        for agent in self.CONFIGS:
            self.assertTrue(self.command(agent).endswith("2>/dev/null || true"), agent)

    def test_missing_script_or_repo_still_exits_zero_silently(self):
        for agent, payload in (("claude", claude()), ("codex", claude()), ("agy", agy())):
            done = self.run_command(
                agent, payload, self.tmp.name, {"CLAUDE_PROJECT_DIR": self.tmp.name}
            )
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""), agent)
        self.assertEqual(self.events(), [])

    def test_commands_capture_from_a_repo_subdirectory(self):
        for agent, payload in (("claude", claude()), ("codex", claude()), ("agy", agy())):
            done = self.run_command(
                agent, payload, ROOT / "scripts/agent", {"CLAUDE_PROJECT_DIR": str(ROOT)}
            )
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""), agent)
        self.assertEqual(len(self.events()), 3)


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
