# ruff: noqa: ANN001, ANN002, ANN003, ANN201
import itertools
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from factory import db, resume
from factory.resume import FakeAdapter, Liveness, Result

NOW = 1_800_000_000


def event(kind="agy.stop_error", excerpt="boom", ts=NOW, agent="agy", sid="s1"):
    return {
        "agent": agent,
        "session_id": sid,
        "root_session_id": None,
        "cwd": "/w",
        "ts": ts,
        "kind": kind,
        "excerpt": excerpt,
        "hook_version": "t",
    }


def accounts(*windows):
    return [{"provider": "gemini", "windows": [w]} for w in windows]


class ResumeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = db.connect(Path(tmp.name) / "f.db")
        self.addCleanup(self.conn.close)
        patch = mock.patch.dict(os.environ, {"LEMELY_FACTORY_ROOT": "/w"})
        patch.start()
        self.addCleanup(patch.stop)
        self.sigs = itertools.count()
        self.sig = lambda s: f"sig{next(self.sigs)}"  # progress every turn unless a test fixes it
        self.quota = lambda: None

    def process(self, adapter=None, live=True, now=NOW + 3600, sig=None):
        adapters = {"agy": adapter} if adapter else {}
        return resume.process_due(
            self.conn, adapters, live=live, now=now, quotas=self.quota, sig_fn=sig or self.sig
        )

    def stop(self, **kw):
        resume.apply_event(self.conn, {**event(), **kw})

    def session(self, sid="s1"):
        return db.get_session(self.conn, "agy", sid)

    def test_classifier(self):
        cases = {
            ("agy.user_cancel", None): "user_stop",
            ("codex.interrupt", None): "user_stop",
            ("agy.stop_error", "429 rate_limit_error: quota reached. Resets in 2h10m"): "quota",
            ("claude.quota_notice", None): "quota",
            ("claude.stop_failure", "not asked again before 5pm"): "quota",
            ("claude.stop_failure", "529 overloaded"): "overload",
            ("agy.stop_error", "server busy"): "overload",
            ("agy.stop_error", "credits_required"): "needs_human",
            ("codex.model_failed", "Unauthorized"): "needs_human",
            ("agy.stop_error", "402 credits_required"): "needs_human",
            ("agy.stop_error", None): "crash",
            ("stop.noprogress", None): "noprogress",
        }
        for (kind, text), cause in cases.items():
            self.assertEqual(resume.classify(kind, text), cause, (kind, text))

    def test_due_at_is_absolute_per_cause(self):
        self.assertEqual(resume.due_for("quota", NOW, reset=NOW + 7800), NOW + 7800 + 300)
        self.assertEqual(resume.due_for("quota", NOW), NOW + 300)
        self.assertEqual(
            [resume.due_for("overload", NOW, n) for n in (0, 1, 5, 9)],
            [NOW + 60, NOW + 120, NOW + 1920, NOW + 1920],
        )
        self.assertEqual(resume.due_for("crash", NOW), NOW + 60)
        self.assertEqual(resume.due_for("restart", NOW), NOW + 120)
        self.assertIsNone(resume.due_for("needs_human", NOW))

    def test_quota_due_at_is_excerpt_reset_plus_300(self):
        self.stop(excerpt="rate_limit_error: quota reached. Resets in 2h10m")
        self.assertEqual(self.session().due_at, NOW + 2 * 3600 + 10 * 60 + 300)

    def test_quota_due_at_follows_magpie_reset_plus_300(self):
        self.quota = lambda: accounts({"remaining": 0, "resetsAt": "2027-01-15T10:30:00+00:00"})
        reset = resume._epoch("2027-01-15T10:30:00+00:00")
        self.stop(excerpt="429 quota")
        decision = self.process(FakeAdapter("agy"), now=NOW + 300)[
            0
        ]  # due from the hint; magpie says still resting
        self.assertEqual((decision["would_action"], decision["due_at"]), ("wait", reset + 300))
        self.assertEqual(self.session().due_at, reset + 300)
        self.assertEqual(self.process(FakeAdapter("agy"), now=reset + 299), [])
        self.assertEqual(
            self.process(FakeAdapter("agy"), now=reset + 300)[0]["would_action"], "resume"
        )  # quota is back

    def test_magpie_member_available_means_resume_now(self):
        self.quota = lambda: accounts(
            {"remaining": 0, "resetsAt": "2099-01-01T00:00:00+00:00"}, {"remaining": 40}
        )
        self.stop(excerpt="429")
        adapter = FakeAdapter("agy")
        self.assertEqual(self.process(adapter, now=NOW + 400)[0]["would_action"], "resume")
        self.assertIn(
            (
                "resume",
                resume.TEMPLATES["reconcile_first"].format(
                    cause="quota", state_path="STATE.md", initiative=None, worktree="/w"
                ),
            ),
            adapter.calls,
        )

    def test_user_stop_is_never_resumed(self):
        self.stop(kind="agy.user_cancel", excerpt=None)
        self.stop(kind="agy.stop_error", ts=NOW + 10)  # a later error does not revive it
        adapter = FakeAdapter("agy")
        self.assertEqual(self.session().state, "user_stopped")
        self.assertEqual(self.process(adapter, now=NOW + 10**6), [])
        self.assertEqual(adapter.calls, [])

    def test_dry_run_never_calls_an_adapter_and_writes_shadow_rows(self):
        self.stop()
        adapter = FakeAdapter("agy")
        record = self.process(adapter, live=False)[0]
        self.assertEqual(adapter.calls, [])
        self.assertEqual(record["reason"], "dry_run")
        self.assertEqual(self.conn.execute("SELECT result FROM resumes").fetchone()[0], "dry_run")
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM decisions_shadow WHERE module='resume'"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(self.process(adapter, live=False), [])  # not re-decided every tick

    def test_sixth_resume_in_24h_is_blocked_and_paged(self):
        adapter = FakeAdapter("agy")
        for turn in range(5):
            self.stop(ts=NOW + turn)
            self.assertEqual(
                self.process(adapter, now=NOW + 3600 + turn * 600)[0]["would_action"], "resume"
            )
        self.stop(ts=NOW + 5)
        record = self.process(adapter, now=NOW + 3600 + 3000)[0]
        self.assertEqual((record["would_action"], record["reason"]), ("block", "resume_budget"))
        self.assertEqual(sum(c[0] == "resume" for c in adapter.calls), 5)
        self.assertEqual(self.session().state, "blocked")
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM alerts WHERE \"class\"='page'").fetchone()[0], 1
        )

    def test_budget_is_a_rolling_24h_window(self):
        adapter = FakeAdapter("agy")
        for turn in range(5):
            self.stop(ts=NOW + turn)
            self.process(adapter, now=NOW + 3600 + turn)
        self.stop(ts=NOW + 100_000)
        self.assertEqual(
            self.process(adapter, now=NOW + 100_000 + 3600)[0]["would_action"], "resume"
        )

    def test_breaker_trips_after_two_resumed_turns_without_progress(self):
        adapter = FakeAdapter("agy")
        same = lambda s: "unchanged"  # noqa: E731
        actions = []
        for turn in range(3):
            self.stop(ts=NOW + turn)
            actions.append(
                self.process(adapter, now=NOW + 3600 + turn, sig=same)[0]["would_action"]
            )
        self.assertEqual(actions, ["resume", "resume", "block"])
        self.assertEqual(self.session().state, "blocked")
        self.assertEqual(self.conn.execute("SELECT noprogress_turns FROM breaker").fetchone()[0], 2)
        self.assertEqual(sum(c[0] == "resume" for c in adapter.calls), 2)
        self.stop(ts=NOW + 50)  # blocked stays blocked until reset
        self.assertEqual(self.process(adapter, now=NOW + 9000, sig=same), [])

    def test_breaker_reset_unblocks_and_new_progress_clears_the_count(self):
        adapter = FakeAdapter("agy")
        for turn in range(3):
            self.stop(ts=NOW + turn)
            self.process(adapter, now=NOW + 3600 + turn, sig=lambda s: "same")
        self.assertEqual(resume.reset_breaker(self.conn, "s1", NOW + 9000), 1)
        self.assertEqual(self.session().state, "live")
        self.stop(ts=NOW + 9001)
        self.assertEqual(
            self.process(adapter, now=NOW + 9100, sig=lambda s: "new")[0]["would_action"], "resume"
        )
        self.assertEqual(self.conn.execute("SELECT noprogress_turns FROM breaker").fetchone()[0], 0)

    def test_noprogress_hint_from_stop_hook_trips_the_breaker(self):
        self.stop(kind="stop.noprogress", excerpt=None)
        self.assertEqual(self.session().state, "blocked")
        self.assertEqual(self.process(FakeAdapter("agy")), [])

    def test_needs_human_blocks_and_pages_without_resume(self):
        self.stop(excerpt="credits_required")
        self.assertEqual(self.session().state, "blocked")
        self.assertEqual(self.conn.execute("SELECT cause FROM alerts").fetchone()[0], "needs_human")

    def test_live_busy_sessions_are_not_resumed(self):
        for liveness, result in (
            (Liveness(True, True, False, NOW, None), "not_live"),
            (Liveness(True, False, True, NOW, None), "locked"),
        ):
            self.setUp()
            self.stop()
            adapter = FakeAdapter("agy", liveness)
            self.process(adapter)
            self.assertEqual([c[0] for c in adapter.calls], ["probe"])
            self.assertEqual(self.conn.execute("SELECT result FROM resumes").fetchone()[0], result)
        self.assertEqual(self.session().due_at, NOW + 3600 + 120)  # locked: retried soon, absolute

    def test_missing_session_is_blocked_not_resumed(self):
        self.stop()
        adapter = FakeAdapter("agy", Liveness(False, False, False, 0, None))
        self.assertEqual(self.process(adapter)[0]["reason"], "session_missing")
        self.assertEqual([c[0] for c in adapter.calls], ["probe"])

    def test_long_idle_large_transcript_starts_a_fresh_session(self):
        self.stop()
        adapter = FakeAdapter(
            "agy", Liveness(True, False, False, NOW - 7200, 250_000), Result(True, "ok", "new1")
        )
        self.assertEqual(self.process(adapter, now=NOW + 3600)[0]["template"], "fresh_from_state")
        self.assertEqual(self.session("new1").state, "live")

    def test_failed_resume_retries_with_backoff(self):
        self.stop()
        self.process(FakeAdapter("agy", result=Result(False, "exit 1")), now=NOW + 3600)
        self.assertEqual(self.session().due_at, NOW + 3600 + 120)  # one resume used: 60 * 2**1
        self.assertEqual(self.conn.execute("SELECT result FROM resumes").fetchone()[0], "failed")

    def test_out_of_scope_sessions_are_skipped(self):
        resume.apply_event(self.conn, event(sid="far") | {"cwd": "/elsewhere"})
        adapter = FakeAdapter("agy")
        self.assertEqual(self.process(adapter)[0]["reason"], "out_of_scope")
        self.assertEqual(adapter.calls, [])


if __name__ == "__main__":
    unittest.main()
