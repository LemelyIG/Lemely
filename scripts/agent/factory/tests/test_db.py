# ruff: noqa: ANN201
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from factory import db

TABLES = {
    "sessions",
    "events",
    "resumes",
    "budgets",
    "breaker",
    "decisions_shadow",
    "metrics_runs",
    "feedback_index",
    "alerts",
}


class DbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "state" / "factory.db"

    def test_migration_one_creates_every_contract_table(self):
        conn = db.connect(self.path)
        self.addCleanup(conn.close)
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue(names >= TABLES)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], len(db.MIGRATIONS))

    def test_file_is_private_wal_and_reopen_is_idempotent(self):
        db.connect(self.path).close()
        conn = db.connect(self.path)
        self.addCleanup(conn.close)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 5000)

    def test_failed_migration_rolls_back_and_keeps_version(self):
        conn = db.connect(self.path)
        self.addCleanup(conn.close)
        db.MIGRATIONS.append(("CREATE TABLE x (a)", "CREATE TABLE x (a)"))
        self.addCleanup(db.MIGRATIONS.pop)
        with self.assertRaises(sqlite3.OperationalError):
            db.migrate(conn)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 1)
        self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='x'").fetchone())

    def test_txn_commits_or_rolls_back_as_one(self):
        conn = db.connect(self.path)
        self.addCleanup(conn.close)
        with self.assertRaises(ZeroDivisionError), db.txn(conn):
            db.shadow(conn, "resume", {}, 1)
            raise ZeroDivisionError
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM decisions_shadow").fetchone()[0], 0)
        with db.txn(conn):
            db.shadow(conn, "resume", {}, 1)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM decisions_shadow").fetchone()[0], 1)

    def test_roots_compare_path_components_and_resolve_symlinks(self):
        base = Path(self.tmp.name)
        (base / "repo").mkdir()
        (base / "repo-evil").mkdir()
        os.symlink(base / "repo-evil", base / "repo" / "link")
        env = {"LEMELY_FACTORY_ROOT": str(base / "repo"), "LEMELY_FACTORY_EXTRA_ROOTS": ""}
        with mock.patch.dict(os.environ, env):
            self.assertTrue(db.under_roots(str(base / "repo" / "lane")))
            self.assertFalse(db.under_roots(str(base / "repo-evil")))
            self.assertFalse(db.under_roots(str(base / "repo" / "link")))  # escapes via symlink
            self.assertFalse(db.under_roots(str(base / "repo" / ".." / "x")))

    def test_session_roundtrip_and_alert_dedupe(self):
        conn = db.connect(self.path)
        self.addCleanup(conn.close)
        row = db.SessionRow("s1", "agy", None, "/w", None, "stopped", "crash", None, None, 100, 1)
        db.save_session(conn, row)
        self.assertEqual(db.get_session(conn, "agy", "s1"), row)
        self.assertEqual([r.session_id for r in db.due_sessions(conn, 100)], ["s1"])
        self.assertEqual(db.due_sessions(conn, 99), [])
        self.assertTrue(db.add_alert(conn, 1000, "page", "blocked", "s1"))
        self.assertFalse(db.add_alert(conn, 1000 + 3600, "page", "blocked", "s1"))
        self.assertTrue(db.add_alert(conn, 1000 + db.SIX_HOURS + 1, "page", "blocked", "s1"))


if __name__ == "__main__":
    unittest.main()
