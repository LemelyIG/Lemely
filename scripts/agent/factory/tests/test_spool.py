# ruff: noqa: ANN001, ANN003, ANN201
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from factory import db, spool


def record(**over):
    base = {
        "v": 1,
        "agent": "agy",
        "session_id": "s1",
        "root_session_id": None,
        "cwd": "/w",
        "ts": "2026-12-21T03:14:07Z",
        "kind": "agy.stop_error",
        "error_text_excerpt": "x",
        "hook_version": "p1.3-1",
    }
    return {**base, **over}


class SpoolTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "spool"
        self.conn = db.connect(Path(tmp.name) / "f.db")
        self.addCleanup(self.conn.close)
        self.seen = []
        patch = mock.patch.dict(
            os.environ, {"LEMELY_FACTORY_ROOT": "/w", "LEMELY_FACTORY_EXTRA_ROOTS": ""}
        )
        patch.start()
        self.addCleanup(patch.stop)

    def run_ingest(self, now=None, limit=None):
        now = now or int(time.time())
        return spool.ingest(self.conn, self.dir, lambda c, e: self.seen.append(e), now, limit)

    def bad_count(self):
        return len(list((self.dir / "bad").iterdir()))

    def test_ids_and_cwd_are_validated_before_anything_uses_them(self):
        bad = [
            {"session_id": "../../etc/passwd"},
            {"session_id": "a b"},
            {"session_id": "x" * 129},
            {"session_id": ""},
            {"root_session_id": "../x"},
            {"cwd": "relative/dir"},
            {"cwd": "/elsewhere"},
            {"cwd": "/w-evil"},
            {"cwd": "/w/../etc"},
            {"cwd": "/w/\0x"},
            {"cwd": "/w/" + "d" * 5000},
        ]
        for over in bad:
            spool.write_spool(self.dir, record(**over))
        spool.write_spool(self.dir, record(session_id="7f3c-A_b.c:d", cwd="/w/lane/../lane2"))
        self.assertEqual(self.run_ingest(), 1)
        self.assertEqual(self.bad_count(), len(bad))
        self.assertEqual(self.seen[0]["cwd"], "/w/lane2")

    def test_symlinked_and_oversized_files_go_to_bad(self):
        self.dir.mkdir(parents=True)
        target = self.dir.parent / "target.json"
        target.write_text(json.dumps(record()))
        os.symlink(target, self.dir / "1-agy-link.json")
        (self.dir / "2-agy-big.json").write_text(
            json.dumps(record(error_text_excerpt="x" * 70_000))
        )
        self.assertEqual(self.run_ingest(), 0)
        self.assertEqual(self.bad_count(), 2)
        self.assertTrue(target.exists())

    def test_limit_caps_one_pass_and_the_rest_waits(self):
        for n in range(5):
            spool.write_spool(self.dir, record(session_id=f"s{n}"))
        self.assertEqual(self.run_ingest(limit=2), 2)
        self.assertEqual(self.run_ingest(), 3)

    def test_good_file_becomes_event_and_moves_to_done(self):
        path = spool.write_spool(self.dir, record(root_session_id="r"))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(self.run_ingest(), 1)
        self.assertTrue((self.dir / "done" / path.name).exists())
        self.assertFalse(path.exists())
        self.assertEqual(
            self.conn.execute("SELECT agent, session_id, kind, ts FROM events").fetchone()[:],
            ("agy", "s1", "agy.stop_error", 1797822847),
        )
        self.assertEqual(self.seen[0]["root_session_id"], "r")

    def test_unparseable_and_invalid_files_go_to_bad(self):
        self.dir.mkdir(parents=True)
        (self.dir / "1-a-x.json").write_text("{not json")
        spool.write_spool(self.dir, record(kind="made.up"))
        spool.write_spool(self.dir, record(v=2))
        self.assertEqual(self.run_ingest(), 0)
        self.assertEqual(len(list((self.dir / "bad").iterdir())), 3)
        self.assertEqual(self.seen, [])

    def test_dot_files_are_ignored(self):
        self.dir.mkdir(parents=True)
        (self.dir / ".1-agy-x.json.tmp").write_text("{}")
        (self.dir / ".hidden.json").write_text("{}")
        self.assertEqual(self.run_ingest(), 0)
        self.assertFalse((self.dir / "bad").exists())

    def test_excerpt_is_redacted_and_capped(self):
        text = "rate limit for me@example.com key sk-abcdefgh12345 " + "z" * 600
        spool.write_spool(self.dir, record(error_text_excerpt=text))
        self.run_ingest()
        excerpt = self.seen[0]["excerpt"]
        self.assertLessEqual(len(excerpt), 512)
        self.assertNotIn("example.com", excerpt)
        self.assertNotIn("sk-abcdefgh", excerpt)

    def test_old_done_files_are_pruned_after_seven_days(self):
        spool.write_spool(self.dir, record())
        self.run_ingest()
        done = next((self.dir / "done").iterdir())
        os.utime(done, (1, 1))
        self.run_ingest()
        self.assertFalse(done.exists())


if __name__ == "__main__":
    unittest.main()
