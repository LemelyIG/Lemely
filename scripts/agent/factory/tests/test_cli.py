# ruff: noqa: ANN002, ANN201
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from factory import cli, db, spool

RECORD = {
    "v": 1,
    "agent": "agy",
    "session_id": "s1",
    "root_session_id": None,
    "cwd": "/w",
    "ts": "2026-12-21T03:14:07Z",
    "kind": "agy.stop_error",
    "error_text_excerpt": "overloaded 529",
    "hook_version": "t",
}


class CliTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = {
            "LEMELY_FACTORY_STATE": str(self.root / "state"),
            "LEMELY_SPOOL_DIR": str(self.root / "spool"),
            "LEMELY_FACTORY_ROOT": "/w",
        }
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("LEMELY_RECOVERY_HOST", None)

    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_ingest_moves_spool_to_events(self):
        spool.write_spool(self.root / "spool", RECORD)
        self.assertEqual(self.call("ingest"), (0, "ingested 1\n", ""))
        conn = db.connect()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)
        self.assertEqual(
            conn.execute("SELECT state, last_cause FROM sessions").fetchone()[:],
            ("stopped", "overload"),
        )

    def test_run_once_is_dry_run_by_default(self):
        spool.write_spool(self.root / "spool", RECORD)
        with mock.patch.object(cli.resume, "process_due", wraps=cli.resume.process_due) as process:
            code, out, _ = self.call("run", "--once")
        self.assertEqual(code, 0)
        self.assertIs(process.call_args.kwargs["live"], False)
        self.assertIn("dry-run", out)

    def test_live_needs_the_host_env(self):
        code, _, err = self.call("run", "--live", "--once")
        self.assertEqual(code, 2)
        self.assertIn("LEMELY_RECOVERY_HOST", err)
        with mock.patch.dict(os.environ, {"LEMELY_RECOVERY_HOST": "1"}):
            self.assertTrue(cli.live_allowed(True))
            self.assertFalse(cli.live_allowed(False))

    def test_stop_file_makes_the_tick_a_no_op(self):
        spool.write_spool(self.root / "spool", RECORD)
        (self.root / "state").mkdir()
        (self.root / "state" / "STOP").write_text("")
        self.assertEqual(self.call("run", "--once")[0], 0)
        self.assertEqual(db.connect().execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)
        self.assertEqual(len(list((self.root / "spool").glob("*.json"))), 1)

    def test_breaker_reset(self):
        conn = db.connect()
        db.save_session(
            conn,
            db.SessionRow("s1", "agy", None, "/w", None, "blocked", "blocked", None, None, None, 1),
        )
        self.assertEqual(self.call("breaker", "reset", "s1")[:2], (0, "cleared 1\n"))
        self.assertEqual(db.get_session(conn, "agy", "s1").state, "live")
        self.assertEqual(self.call("breaker", "reset", "nope")[0], 1)

    def test_later_commands_say_not_implemented(self):
        code, out, _ = self.call("dispatch")
        self.assertEqual((code, out), (0, "dispatch: not implemented (Phase 3)\n"))


if __name__ == "__main__":
    unittest.main()
