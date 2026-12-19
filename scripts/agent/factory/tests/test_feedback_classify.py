"""Tests for feedback classification and the owner labelling sample (contract section 8).

Run: PYTHONPATH=scripts/agent python3 -m unittest factory.tests.test_feedback_classify
"""

# ruff: noqa: ANN001, ANN002, ANN003, ANN201, ANN202, ANN204
import contextlib
import io
import json
import os
import sqlite3
import stat
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "scripts/agent"))

from factory import feedback as fb  # noqa: E402
from factory import feedback_classify as cl  # noqa: E402
from factory import feedback_cli as cli  # noqa: E402

SESSION = "01234567-89ab-4cde-8f01-23456789abcd"
INDEX_SQL = (
    "CREATE TABLE feedback_index(event_id TEXT PRIMARY KEY, ts INT, agent TEXT, session_id TEXT, "
    "turn_class TEXT NULL, classified_at INT NULL)"
)


class FakeClassifier:
    def __init__(self, answers=None):
        self.answers, self.calls = answers or {}, []

    def classify(self, texts):
        self.calls.append(list(texts))
        return [self.answers.get(t, "question") for t in texts]


def claude(prompt="please add tests", **extra):
    return {
        "hook_event_name": "UserPromptSubmit",
        "session_id": SESSION,
        "cwd": "/x",
        "prompt": prompt,
        **extra,
    }


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "feedback"
        self.env = {"LEMELY_FEEDBACK_DIR": str(self.dir), "HOME": self.tmp.name}

    def events(self):
        return list(cl.read_events(self.dir))


class Index(Base):
    def db(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute(INDEX_SQL)
        return db

    def seed(self, *prompts):
        for prompt in prompts:
            fb.capture("claude", claude(prompt), self.env)

    def test_sync_mirrors_ids_without_text_and_is_idempotent(self):
        self.seed("secret turn text", "second")
        db = self.db()
        self.assertEqual(cl.sync_index(db, self.events()), 2)
        self.assertEqual(cl.sync_index(db, self.events()), 0)
        rows = db.execute("SELECT * FROM feedback_index").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertNotIn("secret turn text", json.dumps(rows))

    def test_classify_labels_pending_only_and_clamps_unknown_classes(self):
        self.seed("looks good", "no that's wrong", "weird")
        db = self.db()
        cl.sync_index(db, self.events())
        fake = FakeClassifier(
            {"looks good": "approval", "no that's wrong": "correction", "weird": "banana"}
        )
        self.assertEqual(cl.classify_pending(db, self.dir, fake, now=lambda: 100), 3)
        classes = sorted(r[0] for r in db.execute("SELECT turn_class FROM feedback_index"))
        self.assertEqual(classes, ["approval", "correction", "other"])
        self.assertEqual(cl.classify_pending(db, self.dir, fake), 0)
        self.assertEqual(len(fake.calls), 1)

    def test_wrong_length_reply_labels_nothing(self):
        self.seed("a", "b")
        db = self.db()
        cl.sync_index(db, self.events())

        class Short:
            def classify(self, texts):
                return ["approval"]

        self.assertEqual(cl.classify_pending(db, self.dir, Short()), 0)
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM feedback_index WHERE turn_class IS NULL").fetchone()[
                0
            ],
            2,
        )

    def test_batches(self):
        self.seed(*[f"turn {i}" for i in range(5)])
        db = self.db()
        cl.sync_index(db, self.events())
        fake = FakeClassifier()
        self.assertEqual(cl.classify_pending(db, self.dir, fake, batch=2), 5)
        self.assertEqual([len(c) for c in fake.calls], [2, 2, 1])

    def test_events_file_is_never_rewritten(self):
        self.seed("x")
        before = (self.dir / "events.jsonl").read_bytes()
        db = self.db()
        cl.sync_index(db, self.events())
        cl.classify_pending(db, self.dir, FakeClassifier())
        self.assertEqual((self.dir / "events.jsonl").read_bytes(), before)

    def test_open_db_requires_existing_schema(self):
        with self.assertRaises(SystemExit):
            cl.open_db(Path(self.tmp.name) / "nope.db")
        empty = Path(self.tmp.name) / "empty.db"
        sqlite3.connect(empty).close()
        with self.assertRaises(SystemExit):
            cl.open_db(empty)

    def test_classify_command_is_dry_run_by_default(self):
        self.seed("x")
        db_path = Path(self.tmp.name) / "f.db"
        with contextlib.closing(sqlite3.connect(db_path)) as db:
            db.execute(INDEX_SQL)
        os.environ.update(self.env)
        self.addCleanup(lambda: [os.environ.pop(k) for k in self.env])
        fake = FakeClassifier()
        args = cli.parser().parse_args(["classify", "--db", str(db_path)])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.classify_command(args, fake), 0)
        self.assertIn("upstream model provider", out.getvalue())
        self.assertEqual(fake.calls, [])
        with contextlib.closing(sqlite3.connect(db_path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM feedback_index").fetchone()[0], 0)
        live = cli.parser().parse_args(["classify", "--live", "--db", str(db_path)])
        self.assertEqual(cli.classify_command(live, fake), 0)
        with contextlib.closing(sqlite3.connect(db_path)) as db:
            self.assertEqual(
                db.execute("SELECT turn_class FROM feedback_index").fetchone()[0], "question"
            )


class Labelling(Base):
    def seed(self, count):
        for i in range(count):
            fb.capture("claude", claude(f"turn number {i}"), self.env)

    def test_sample_is_seeded_stable_and_resumable(self):
        self.seed(30)
        os.environ["LEMELY_FEEDBACK_DIR"] = str(self.dir)
        self.addCleanup(os.environ.pop, "LEMELY_FEEDBACK_DIR")
        first = cli.make_sample(self.dir, 10, seed=3)
        self.assertEqual(len(first), 10)
        self.assertEqual(cli.make_sample(self.dir, 10, seed=99), first)
        self.assertEqual(stat.S_IMODE((self.dir / "sample.json").stat().st_mode), 0o600)
        self.assertNotIn("turn number", (self.dir / "sample.json").read_text())

    def test_labelling_records_ids_and_classes_only_and_resumes(self):
        self.seed(4)
        sample = cli.make_sample(self.dir, 4)
        answers = iter(["a", "zzz", "c", "s", "x"])  # invalid input re-asks; skip leaves it open
        shown = []
        n = cli.label_sample(self.dir, ask=lambda _: next(answers), show=shown.append)
        self.assertEqual(n, 2)
        labels = cli.read_labels(self.dir)
        self.assertEqual([labels[i] for i in sample[:2]], ["approval", "correction"])
        self.assertTrue(
            all(
                "label" in line and "turn number" not in line
                for line in cli.labels_path(self.dir).read_text().splitlines()
            )
        )
        self.assertEqual(stat.S_IMODE(cli.labels_path(self.dir).stat().st_mode), 0o600)
        answers = iter(["o", "o", "o"])
        self.assertEqual(
            cli.label_sample(self.dir, ask=lambda _: next(answers), show=lambda _: None), 2
        )
        self.assertEqual(len(cli.read_labels(self.dir)), 4)

    def test_score_precision_and_threshold(self):
        owner = {f"e{i}": "approval" for i in range(100)}
        wrong = {f"e{i}": ("approval" if i >= 9 else "question") for i in range(100)}
        result = cli.score(owner, wrong)
        self.assertEqual(
            (result["labelled"], result["precision"], result["passes"]), (100, 0.91, True)
        )
        self.assertEqual(result["per_class"]["approval"]["precision"], 1.0)
        self.assertAlmostEqual(result["per_class"]["approval"]["recall"], 0.91)
        bad = {f"e{i}": ("approval" if i >= 11 else "question") for i in range(100)}
        self.assertFalse(cli.score(owner, bad)["passes"])
        few = cli.score({"a": "approval"}, {"a": "approval"})
        self.assertEqual((few["precision"], few["enough"], few["passes"]), (1.0, False, False))
        self.assertEqual(cli.score({"a": "approval"}, {})["labelled"], 0)

    def test_unclassified_turns_do_not_count_toward_the_score(self):
        self.assertEqual(
            cli.score({"a": "approval", "b": "nudge"}, {"a": "approval", "b": None})["labelled"], 1
        )


class MagpieClassifierTests(unittest.TestCase):
    def test_parses_a_json_array_reply(self):
        import io
        from unittest import mock

        body = json.dumps(
            {"choices": [{"message": {"content": 'Sure: ["approval", "nudge"]'}}]}
        ).encode()
        sent = {}

        def fake_open(request, timeout):
            sent["body"] = json.loads(request.data)
            sent["url"] = request.full_url
            return io.BytesIO(body)

        with mock.patch("urllib.request.urlopen", fake_open):
            labels = cl.MagpieClassifier().classify(["yes do it", "keep going"])
        self.assertEqual(labels, ["approval", "nudge"])
        self.assertEqual(sent["url"], "http://127.0.0.1:3425/v1/chat/completions")
        self.assertEqual(sent["body"]["model"], "group/plan-first-low")


if __name__ == "__main__":
    unittest.main()
