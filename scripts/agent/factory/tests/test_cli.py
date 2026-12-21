# ruff: noqa: ANN001, ANN002, ANN201, ANN202
import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import time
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
            "LEMELY_FACTORY_EXTRA_ROOTS": "",
        }
        env["LEMELY_FACTORY_CONFIG"] = str(self.root / "factory.toml")  # absent: no network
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
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)
        self.assertEqual(
            conn.execute("SELECT state, last_cause FROM sessions").fetchone()[:],
            ("stopped", "overload"),
        )

    def test_commands_close_their_connections(self):
        for argv in (("ingest",), ("run", "--once"), ("breaker", "reset", "missing")):
            with self.subTest(argv=argv):
                conn = db.connect()
                self.addCleanup(conn.close)
                with mock.patch.object(cli.db, "connect", return_value=conn):
                    self.call(*argv)
                with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed database"):
                    conn.execute("SELECT 1")

    def test_run_once_is_dry_run_by_default(self):
        spool.write_spool(self.root / "spool", RECORD)
        with mock.patch.object(cli.resume, "process_due", wraps=cli.resume.process_due) as process:
            code, out, _ = self.call("run", "--once")
        self.assertEqual(code, 0)
        self.assertIs(process.call_args.kwargs["live"], False)
        self.assertIn("dry-run", out)

    def heartbeat(self):
        return json.loads((self.root / "state" / "heartbeat.json").read_text())

    def test_heartbeat_is_written_every_tick_even_when_stopped(self):
        self.call("run", "--once")
        beat = self.heartbeat()
        self.assertEqual((beat["dry_run"], beat["error"]), (True, None))
        self.assertEqual((self.root / "state" / "heartbeat.json").stat().st_mode & 0o777, 0o600)
        (self.root / "state" / "STOP").write_text("")
        before = beat["ts"]
        self.call("run", "--once")
        self.assertGreaterEqual(self.heartbeat()["ts"], before)

    def test_a_failing_tick_is_logged_and_reported_not_fatal(self):
        boom = sqlite3.OperationalError("database is locked")
        with mock.patch.object(cli, "tick", side_effect=boom), self.assertLogs("factoryd") as logs:
            code, _, _ = self.call("run", "--once")
        self.assertEqual(code, 1)
        self.assertIn("tick failed: OperationalError", logs.output[0])
        self.assertEqual(self.heartbeat()["error"], "OperationalError")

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
        with contextlib.closing(db.connect()) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)
        self.assertEqual(len(list((self.root / "spool").glob("*.json"))), 1)

    def test_breaker_reset(self):
        conn = db.connect()
        self.addCleanup(conn.close)
        db.save_session(
            conn,
            db.SessionRow("s1", "agy", None, "/w", None, "blocked", "blocked", None, None, None, 1),
        )
        self.assertEqual(self.call("breaker", "reset", "s1")[:2], (0, "cleared 1\n"))
        self.assertEqual(db.get_session(conn, "agy", "s1").state, "live")
        self.assertEqual(self.call("breaker", "reset", "nope")[0], 1)

    def config(self, text):
        path = self.root / "factory.toml"
        path.write_text(text, encoding="utf-8")
        path.chmod(0o600)

    def test_run_pings_the_heartbeat_and_sends_queued_pages(self):
        self.config('heartbeat_url = "https://hc-ping.com/t"\n[simplepush]\nkey = "k"\n')
        conn = db.connect()
        self.addCleanup(conn.close)
        self.assertTrue(db.add_alert(conn, int(time.time()), "page", "needs_human", "s1"))
        conn.commit()
        calls = []

        def transport(method, url, headers, body):
            calls.append((method, url.split("/")[2]))
            return True

        with mock.patch.object(cli.alerts, "urllib_transport", transport):
            self.assertEqual(self.call("run", "--once")[0], 0)
            self.assertEqual(cli.send_alerts(conn), 0)  # delivered once, not resent
        self.assertEqual(calls, [("GET", "hc-ping.com"), ("POST", "api.simplepush.io")])
        sent = conn.execute("SELECT channel, sent FROM alerts WHERE sent != 0").fetchall()
        self.assertEqual([tuple(r) for r in sent], [("simplepush", 1)])

    def queued_page(self):
        self.config('[simplepush]\nkey = "k"\n')
        conn = db.connect()
        self.addCleanup(conn.close)
        db.add_alert(conn, 1000, "page", "blocked", "s1")
        conn.commit()
        return conn

    def send_at(self, conn, now, ok):
        calls = []

        def transport(method, url, headers, body):
            calls.append(method)
            return ok

        with (
            mock.patch.object(cli.alerts, "urllib_transport", transport),
            mock.patch.object(cli.time, "time", return_value=now),
        ):
            return cli.send_alerts(conn), len(calls)

    def queue_state(self, conn):
        return conn.execute("SELECT channel FROM alerts WHERE id = 1").fetchone()[0]

    def test_failed_page_is_retried_after_backoff(self):
        conn = self.queued_page()
        self.assertEqual(self.send_at(conn, 1000, False), (0, 1))
        self.assertIsNone(self.queue_state(conn))  # still queued
        self.assertEqual(self.send_at(conn, 1299, True), (0, 0))  # inside the 5 min backoff
        self.assertEqual(self.send_at(conn, 1300, True), (1, 1))
        self.assertEqual(self.queue_state(conn), "queue_done")
        self.assertEqual(self.send_at(conn, 1400, True), (0, 0))

    def test_page_gives_up_after_max_attempts(self):
        conn = self.queued_page()
        for now in (1000, 1300, 2200, 5800):  # backoff 5, 15, 60 min
            self.assertEqual(self.send_at(conn, now, False), (0, 1))
        self.assertEqual(self.queue_state(conn), "queue_failed")
        self.assertEqual(self.send_at(conn, 20000, True), (0, 0))

    def test_backing_off_rows_do_not_starve_new_pages(self):
        conn = self.queued_page()
        self.send_at(conn, 1000, False)  # s1 now backing off
        for i in range(25):
            db.add_alert(conn, 1001 + i, "page", "blocked", f"old{i}")
        conn.commit()
        self.send_at(conn, 1030, False)  # all fail, all backing off
        db.add_alert(conn, 1040, "page", "needs_human", "new")
        conn.commit()
        self.send_at(conn, 1050, True)
        row = conn.execute("SELECT channel FROM alerts WHERE session_id = 'new' AND sent = 0")
        self.assertEqual(row.fetchone()[0], "queue_done")

    def test_non_page_cause_is_retired_at_once(self):
        self.config('[simplepush]\nkey = "k"\n')
        conn = db.connect()
        self.addCleanup(conn.close)
        db.add_alert(conn, 1000, "page", "resume_done", "s1")
        conn.commit()
        self.assertEqual(self.send_at(conn, 1000, True)[1], 0)
        self.assertEqual(self.queue_state(conn), "queue_skipped")

    def test_config_error_leaves_the_page_queued(self):
        conn = self.queued_page()
        with (
            mock.patch.object(cli.alerts, "build_channels", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            cli.send_alerts(conn)
        self.assertIsNone(self.queue_state(conn))
        self.assertEqual(self.send_at(conn, 1000, True), (1, 1))

    def test_run_without_config_makes_no_network_call(self):
        with mock.patch.object(cli.alerts, "urllib_transport") as transport:
            self.assertEqual(self.call("run", "--once")[0], 0)
        transport.assert_not_called()

    def test_later_commands_say_not_implemented(self):
        code, out, _ = self.call("dispatch")
        self.assertEqual((code, out), (0, "dispatch: not implemented (Phase 3)\n"))

    def test_status_runs_through_the_cli(self):
        fixture = Path(__file__).parent / "fixtures" / "status_mock.json"
        out_dir = self.root / "status"
        code, _, err = self.call(
            "status", "--format", "md", "--from-json", str(fixture), "--out", str(out_dir)
        )
        self.assertEqual((code, err), (0, ""))
        self.assertTrue((out_dir / "status.md").exists())


if __name__ == "__main__":
    unittest.main()
