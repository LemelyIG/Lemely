# ruff: noqa: S103, D
"""Spool writer and per-harness shim tests (contract section 2).

Run: python3 -m unittest discover -s scripts/agent/factory/tests
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

FACTORY = Path(__file__).resolve().parents[1]
SHIM = FACTORY.parent / "hooks" / "spool-event"
sys.path.insert(0, str(FACTORY))

import spool_write as sw  # noqa: E402

NOW = 1766286847.0  # 2025-12-21T03:14:07Z
TS = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW))


def expected(agent: str, kind: str, session: str, **extra: object) -> dict:
    base = {
        "v": 1,
        "agent": agent,
        "session_id": session,
        "root_session_id": None,
        "cwd": "/work/repo",
        "ts": TS,
        "kind": kind,
        "error_text_excerpt": None,
        "hook_version": "p1.3-1",
    }
    base.update(extra)
    return base


class BuildEventTests(unittest.TestCase):
    def test_claude_stop_failure(self) -> None:
        payload = {
            "hook_event_name": "StopFailure",
            "session_id": "c-1",
            "cwd": "/work/repo",
            "error": "rate_limit",
            "error_details": "quota reached. Resets in 2h10m",
            "last_assistant_message": "SECRET PROMPT TEXT",
        }
        self.assertEqual(
            sw.build_event("claude", payload, now=NOW),
            expected(
                "claude",
                "claude.stop_failure",
                "c-1",
                error_text_excerpt="rate_limit: quota reached. Resets in 2h10m",
            ),
        )

    def test_claude_other_events_ignored(self) -> None:
        payload = {"hook_event_name": "Stop", "session_id": "c-1", "cwd": "/work/repo"}
        self.assertIsNone(sw.build_event("claude", payload, now=NOW))

    def test_codex_model_failed(self) -> None:
        payload = {
            "hook_event_name": "PostModelRequest",
            "session_id": "x-1",
            "cwd": "/work/repo",
            "status": "failed",
            "error": "429 Too Many Requests",
        }
        self.assertEqual(
            sw.build_event("codex", payload, now=NOW),
            expected(
                "codex",
                "codex.model_failed",
                "x-1",
                error_text_excerpt="429 Too Many Requests",
            ),
        )

    def test_claude_quota_notice(self) -> None:
        payload = {
            "hook_event_name": "Notification",
            "notification_type": "quota_auto_resume_scheduled",
            "message": "Usage limit reached. Resuming at 05:00",
            "session_id": "c-1",
            "cwd": "/work/repo",
        }
        self.assertEqual(
            sw.build_event("claude", payload, now=NOW),
            expected(
                "claude",
                "claude.quota_notice",
                "c-1",
                error_text_excerpt="Usage limit reached. Resuming at 05:00",
            ),
        )

    def test_claude_other_notifications_and_interrupt_emit_nothing(self) -> None:
        for event, extra in (
            ("Notification", {"notification_type": "idle_prompt", "message": "waiting"}),
            ("Interrupt", {}),
            ("Stop", {}),
        ):
            payload = {"hook_event_name": event, "session_id": "c-1", "cwd": "/work/repo", **extra}
            self.assertIsNone(sw.build_event("claude", payload, now=NOW), event)

    def test_codex_successful_request_ignored(self) -> None:
        payload = {
            "hook_event_name": "PostModelRequest",
            "session_id": "x-1",
            "cwd": "/work/repo",
            "status": "completed",
        }
        self.assertIsNone(sw.build_event("codex", payload, now=NOW))

    def test_codex_interrupt(self) -> None:
        payload = {"hook_event_name": "Interrupt", "session_id": "x-1", "cwd": "/work/repo"}
        self.assertEqual(
            sw.build_event("codex", payload, now=NOW),
            expected("codex", "codex.interrupt", "x-1"),
        )

    def test_agy_stop_error_top_level(self) -> None:
        payload = {
            "hookEventName": "Stop",
            "conversationId": "a-1",
            "rootConversationId": "a-1",
            "cwd": "/work/repo",
            "terminationReason": "ERROR",
            "error": "rate_limit_error: quota reached",
        }
        self.assertEqual(
            sw.build_event("agy", payload, now=NOW),
            expected(
                "agy",
                "agy.stop_error",
                "a-1",
                error_text_excerpt="rate_limit_error: quota reached",
            ),
        )

    def test_agy_user_cancel_subagent_keeps_root(self) -> None:
        payload = {
            "hookEventName": "Stop",
            "conversationId": "a-child",
            "rootConversationId": "a-root",
            "cwd": "/work/repo",
            "terminationReason": "USER_CANCELED",
            "error": "should not be copied",
        }
        self.assertEqual(
            sw.build_event("agy", payload, now=NOW),
            expected("agy", "agy.user_cancel", "a-child", root_session_id="a-root"),
        )

    def test_agy_other_reasons_ignored(self) -> None:
        payload = {"conversationId": "a-1", "terminationReason": "NO_TOOL_CALL"}
        self.assertIsNone(sw.build_event("agy", payload, now=NOW))

    def test_missing_session_id_ignored(self) -> None:
        payload = {"hook_event_name": "Interrupt", "cwd": "/work/repo"}
        self.assertIsNone(sw.build_event("codex", payload, now=NOW))

    def test_agy_cwd_falls_back_to_first_workspace_path(self) -> None:
        payload = {
            "hookEventName": "Stop",
            "conversationId": "a-1",
            "workspacePaths": ["/work/other", "/x"],
            "terminationReason": "USER_CANCELED",
        }
        self.assertEqual(sw.build_event("agy", payload, now=NOW)["cwd"], "/work/other")

    def test_agy_requires_stop_event_name(self) -> None:
        payload = {"conversationId": "a-1", "cwd": "/work/repo", "terminationReason": "ERROR"}
        self.assertIsNone(sw.build_event("agy", payload, now=NOW))

    def test_unsafe_session_ids_are_dropped(self) -> None:
        for bad in ("--foo", "-x", "a b", "a;b", "a/b", "", "x" * 129, "a\nb", "$(id)", "é"):
            payload = {"hook_event_name": "Interrupt", "session_id": bad, "cwd": "/work/repo"}
            self.assertIsNone(sw.build_event("codex", payload, now=NOW), repr(bad))
        for good in (
            "019a-b.c_d:e",
            "ses_abc123",
            "7f3c9d2e-1111-2222-3333-444455556666",
            "x" * 128,
        ):
            payload = {"hook_event_name": "Interrupt", "session_id": good, "cwd": "/work/repo"}
            self.assertEqual(sw.build_event("codex", payload, now=NOW)["session_id"], good)

    def test_unsafe_cwd_is_dropped(self) -> None:
        for bad in (
            "relative/dir",
            ".",
            "~/x",
            "/a/../b",
            "/a//b",
            "/a\0b",
            "/" + "d/" * 3000,
            7,
            "",
        ):
            payload = {"hook_event_name": "Interrupt", "session_id": "x-1", "cwd": bad}
            self.assertIsNone(sw.build_event("codex", payload, now=NOW), repr(bad))
        payload = {"hook_event_name": "Interrupt", "session_id": "x-1", "cwd": "/work/repo/"}
        self.assertEqual(sw.build_event("codex", payload, now=NOW)["cwd"], "/work/repo/")

    def test_unsafe_root_session_id_becomes_null(self) -> None:
        payload = {
            "hookEventName": "Stop",
            "conversationId": "a-child",
            "rootConversationId": "--evil root",
            "cwd": "/work/repo",
            "terminationReason": "USER_CANCELED",
        }
        self.assertIsNone(sw.build_event("agy", payload, now=NOW)["root_session_id"])

    def test_unknown_agent_and_junk_payload(self) -> None:
        self.assertIsNone(sw.build_event("nope", {"session_id": "s"}, now=NOW))
        self.assertIsNone(sw.build_event("claude", "not a dict", now=NOW))  # type: ignore[arg-type]

    def test_cwd_falls_back_to_process_cwd(self) -> None:
        payload = {"hook_event_name": "Interrupt", "session_id": "x-1"}
        event = sw.build_event("codex", payload, now=NOW)
        self.assertEqual(event["cwd"], os.getcwd())


class RedactionTests(unittest.TestCase):
    def test_secret_shapes_are_masked(self) -> None:
        secrets = [
            "sk-ant-api03-abcdefghijklmnop",
            "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
            "github_pat_11ABCDEFG0abcdefghijkl",
            "xoxb-123456789012-abcdefghijkl",
            "AKIAABCDEFGHIJKLMNOP",
            "AIzaSyA1234567890abcdefghijklmnop",
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghijk",
            "0123456789abcdef0123456789abcdef01234567",
            "student@example.com",
        ]
        for secret in secrets:
            with self.subTest(secret=secret):
                out = sw.excerpt(f"request failed near {secret} please retry")
                self.assertNotIn(secret, out)
                self.assertIn("[redacted]", out)
                self.assertTrue(out.startswith("request failed near"))
                self.assertTrue(out.endswith("please retry"))

    def test_key_value_and_bearer_masked(self) -> None:
        for text in (
            "Authorization: Bearer abc.def-ghi123",
            "api_key=hunter2hunter2",
            "token: s3cr3t-value",
            "password=letmein",
        ):
            with self.subTest(text=text):
                out = sw.excerpt(text)
                for leaked in ("abc.def-ghi123", "hunter2", "s3cr3t", "letmein"):
                    self.assertNotIn(leaked, out)

    def test_home_user_masked(self) -> None:
        out = sw.excerpt("cannot open /home/alice/Code/x and /Users/bob/y")
        self.assertNotIn("alice", out)
        self.assertNotIn("bob", out)

    def test_plain_quota_text_survives(self) -> None:
        text = "rate_limit_error: quota reached. Resets in 2h10m"
        self.assertEqual(sw.excerpt(text), text)

    def test_excerpt_capped_at_512_and_whitespace_collapsed(self) -> None:
        out = sw.excerpt("word \n\t " * 400)
        self.assertLessEqual(len(out), 512)
        self.assertNotIn("\n", out)
        self.assertNotIn("  ", out)

    def test_excerpt_none_for_empty_or_non_string(self) -> None:
        self.assertIsNone(sw.excerpt(""))
        self.assertIsNone(sw.excerpt(None))
        self.assertIsNone(sw.excerpt(42))


class WriteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "spool"

    def test_atomic_write_modes_and_name(self) -> None:
        event = expected("agy", "agy.stop_error", "a-1")
        path = sw.write_event(event, self.dir, now=NOW, rand="deadbeef")
        self.assertEqual(path.name, f"{int(NOW * 1000)}-agy-deadbeef.json")
        self.assertEqual(json.loads(path.read_text()), event)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.dir.stat().st_mode), 0o700)
        self.assertEqual([p.name for p in self.dir.iterdir()], [path.name])  # no tmp left

    def test_existing_loose_dir_is_tightened(self) -> None:
        self.dir.mkdir(mode=0o755)
        os.chmod(self.dir, 0o755)
        sw.write_event(expected("agy", "agy.stop_error", "a-1"), self.dir, now=NOW)
        self.assertEqual(stat.S_IMODE(self.dir.stat().st_mode), 0o700)

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory modes")
    def test_read_only_dir_returns_none(self) -> None:
        self.dir.mkdir(mode=0o500)
        os.chmod(self.dir, 0o500)
        self.addCleanup(os.chmod, self.dir, 0o700)
        self.assertIsNone(sw.write_event(expected("agy", "agy.stop_error", "a"), self.dir))

    def test_symlinked_spool_dir_is_refused(self) -> None:
        target = Path(self.tmp.name) / "elsewhere"
        target.mkdir()
        self.dir.symlink_to(target)
        self.assertIsNone(sw.write_event(expected("agy", "agy.stop_error", "a"), self.dir))
        self.assertEqual(list(target.iterdir()), [])

    def test_unwritable_parent_returns_none(self) -> None:
        blocker = Path(self.tmp.name) / "file"
        blocker.write_text("x")
        self.assertIsNone(sw.write_event(expected("agy", "agy.stop_error", "a"), blocker / "d"))

    def test_write_is_fast(self) -> None:
        event = expected("agy", "agy.stop_error", "a-1")
        sw.write_event(event, self.dir)  # create dir
        start = time.perf_counter()
        sw.write_event(event, self.dir)
        self.assertLess(time.perf_counter() - start, 0.05)


class ShimTests(unittest.TestCase):
    """Native-shaped payloads through the real shim, as the harness runs it."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "spool"

    def run_shim(
        self, *args: str, payload: object, spool: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "LEMELY_SPOOL_DIR": str(spool or self.dir)}
        data = payload if isinstance(payload, str) else json.dumps(payload)
        return subprocess.run(
            [sys.executable, str(SHIM), *args],
            input=data,
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
        )

    def spooled(self) -> list[dict]:
        if not self.dir.exists():
            return []
        return [json.loads(p.read_text()) for p in sorted(self.dir.glob("*.json"))]

    def test_claude_shim_writes_one_event_and_no_output(self) -> None:
        result = self.run_shim(
            "claude",
            payload={
                "hook_event_name": "StopFailure",
                "session_id": "c-9",
                "cwd": "/work/repo",
                "error": "server_error",
                "error_details": "overloaded",
            },
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        (event,) = self.spooled()
        self.assertEqual(event["kind"], "claude.stop_failure")
        self.assertEqual(event["error_text_excerpt"], "server_error: overloaded")
        self.assertRegex(event["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_codex_shim_event_name_argument_wins_when_payload_lacks_it(self) -> None:
        result = self.run_shim(
            "codex", "Interrupt", payload={"session_id": "x-9", "cwd": "/work/repo"}
        )
        self.assertEqual(result.returncode, 0)
        (event,) = self.spooled()
        self.assertEqual(event["kind"], "codex.interrupt")

    def test_agy_shim(self) -> None:
        self.run_shim(
            "agy",
            payload={
                "hookEventName": "Stop",
                "cwd": "/work/repo",
                "conversationId": "a-9",
                "rootConversationId": "a-9",
                "terminationReason": "ERROR",
                "error": "contact me at me@example.com",
            },
        )
        (event,) = self.spooled()
        self.assertEqual(event["kind"], "agy.stop_error")
        self.assertNotIn("me@example.com", event["error_text_excerpt"])

    def test_regexes_compile_lazily(self) -> None:
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); import spool_write as sw;"
            "sw.build_event('codex',"
            " {'hook_event_name': 'Interrupt', 'session_id': 'x', 'cwd': '/w'});"
            "print(sw._secret_patterns.cache_info().currsize)"
        )
        done = subprocess.run(
            [sys.executable, "-c", code, str(FACTORY)], capture_output=True, text=True, check=True
        )
        self.assertEqual(done.stdout.strip(), "0")

    def test_p95_latency_report(self) -> None:
        payload = json.dumps(
            {"hook_event_name": "Interrupt", "session_id": "x-9", "cwd": "/work/repo"}
        )
        samples = []
        for _ in range(20):
            start = time.perf_counter()
            self.run_shim("codex", payload=payload)
            samples.append(time.perf_counter() - start)
        p95 = sorted(samples)[18]
        print(f"spool-event p95 wall (incl. python start): {p95 * 1000:.0f} ms")
        self.assertLess(p95, 0.25)  # generous: loaded CI; measured value is printed above

    def test_fail_open_on_bad_input(self) -> None:
        for payload in ("", "not json", "[]", "null", '{"session_id": 3}'):
            with self.subTest(payload=payload):
                result = self.run_shim("codex", payload=payload)
                self.assertEqual((result.returncode, result.stdout), (0, ""))
        self.assertEqual(self.spooled(), [])

    def test_fail_open_without_agent_argument(self) -> None:
        result = self.run_shim(payload={"session_id": "x"})
        self.assertEqual(result.returncode, 0)

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory modes")
    def test_read_only_spool_dir_exits_zero(self) -> None:
        self.dir.mkdir(mode=0o500)
        os.chmod(self.dir, 0o500)
        self.addCleanup(os.chmod, self.dir, 0o700)
        result = self.run_shim(
            "codex", "Interrupt", payload={"session_id": "x-9", "cwd": "/work/repo"}
        )
        self.assertEqual((result.returncode, result.stdout), (0, ""))

    def test_no_network_or_exec_imports(self) -> None:
        source = (FACTORY / "spool_write.py").read_text() + SHIM.read_text()
        for banned in ("subprocess", "socket", "urllib", "http.client", "os.system", "os.popen"):
            self.assertNotIn(banned, source)

    def test_module_size(self) -> None:
        self.assertLessEqual(len((FACTORY / "spool_write.py").read_text().splitlines()), 800)


if __name__ == "__main__":
    unittest.main()
