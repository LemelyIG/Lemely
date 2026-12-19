# ruff: noqa: ANN001, ANN002, ANN003, ANN201, ANN202
import itertools
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from factory import db, resume
from factory.resume import FakeAdapter, Liveness, Result

NOW = 1_800_000_000
LATER = NOW + 3600


def event(kind="agy.stop_error", excerpt="boom", ts=NOW, agent="agy", sid="s1", cwd="/w"):
    return {
        "agent": agent,
        "session_id": sid,
        "root_session_id": None,
        "cwd": cwd,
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
        self.tmp = Path(tmp.name)
        self.conn = db.connect(self.tmp / "f.db")
        self.addCleanup(self.conn.close)
        env = {"LEMELY_FACTORY_ROOT": "/w", "LEMELY_FACTORY_EXTRA_ROOTS": ""}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.sigs = itertools.count()
        self.sig = lambda s: f"sig{next(self.sigs)}"  # progress every turn unless a test fixes it
        self.quota = lambda: None

    def process(self, adapter=None, live=True, now=LATER, sig=None):
        adapters = {"agy": adapter} if adapter else {}
        return resume.process_due(
            self.conn, adapters, live=live, now=now, quotas=self.quota, sig_fn=sig or self.sig
        )

    def stop(self, **kw):
        resume.apply_event(self.conn, {**event(), **kw})

    def session(self, sid="s1"):
        return db.get_session(self.conn, "agy", sid)

    def scalar(self, sql, *args):
        return self.conn.execute(sql, args).fetchone()[0]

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
        due = [resume.due_for("overload", NOW, n) for n in (0, 1, 5, 9)]
        self.assertEqual(due, [NOW + 60, NOW + 120, NOW + 1920, NOW + 1920])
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
        decision = self.process(FakeAdapter("agy"), now=NOW + 300)[0]  # due from the hint
        self.assertEqual((decision["would_action"], decision["due_at"]), ("wait", reset + 300))
        self.assertEqual(self.session().due_at, reset + 300)
        self.assertEqual(self.process(FakeAdapter("agy"), now=reset + 299), [])
        self.assertEqual(
            self.process(FakeAdapter("agy"), now=reset + 300)[0]["would_action"], "resume"
        )

    def test_magpie_member_available_means_resume_now(self):
        self.quota = lambda: accounts(
            {"remaining": 0, "resetsAt": "2099-01-01T00:00:00+00:00"}, {"remaining": 40}
        )
        self.stop(excerpt="429")
        adapter = FakeAdapter("agy")
        self.assertEqual(self.process(adapter, now=NOW + 400)[0]["would_action"], "resume")
        prompt = resume.TEMPLATES["reconcile_first"].format(
            cause="quota", state_path="STATE.md", initiative=None, worktree="/w"
        )
        self.assertIn(("resume", prompt), adapter.calls)

    def test_user_stop_is_never_resumed(self):
        self.stop(kind="agy.user_cancel", excerpt=None)
        self.stop(kind="agy.stop_error", ts=NOW + 10)  # a later error does not revive it
        adapter = FakeAdapter("agy")
        self.assertEqual(self.session().state, "user_stopped")
        self.assertEqual(self.session().updated_at, NOW)  # still the stop time
        self.assertEqual(self.process(adapter, now=NOW + 10**6), [])
        self.assertEqual(adapter.calls, [])

    def test_typed_owner_turn_after_a_stop_lets_later_events_count(self):
        for first, state in (("agy.user_cancel", "user_stopped"), ("agy.stop_error", "blocked")):
            self.setUp()
            self.stop(kind=first, excerpt="credits_required" if state == "blocked" else None)
            self.assertEqual(self.session().state, state)
            self.stop(ts=NOW + 20)
            self.assertEqual(self.session().state, state)  # no typed turn yet
            self.conn.execute(
                "INSERT INTO feedback_index (event_id, ts, agent, session_id) "
                "VALUES ('e', ?, 'agy', 's1')",
                (NOW + 30,),
            )
            self.stop(ts=NOW + 40)
            self.assertEqual(
                (self.session().state, self.session().due_at), ("stopped", NOW + 40 + 60)
            )

    def test_dry_run_probes_but_never_resumes_and_changes_no_budget_or_breaker(self):
        self.stop()
        adapter = FakeAdapter("agy")
        record = self.process(adapter, live=False)[0]
        self.assertEqual([c[0] for c in adapter.calls], ["probe"])
        self.assertEqual((record["reason"], record["cwd"]), ("dry_run", "/w"))
        self.assertTrue(record["probe"]["exists"])
        self.assertEqual(self.scalar("SELECT result FROM resumes"), "dry_run")
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM decisions_shadow WHERE module='resume'"), 1
        )
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM breaker"), 0)
        self.assertEqual((self.session().state, self.session().progress_sig), ("stopped", None))
        self.assertEqual(self.process(adapter, live=False), [])  # not re-decided every tick
        for turn in range(1, 8):  # dry-run rows never use up the live budget
            self.stop(ts=NOW + turn)
            self.process(adapter, live=False, now=LATER + turn * 100)
        self.stop(ts=NOW + 100)
        self.assertEqual(self.process(adapter, now=LATER + 5000)[0]["would_action"], "resume")

    def test_dry_run_shadow_reflects_a_missing_session_without_blocking_it(self):
        self.stop()
        adapter = FakeAdapter("agy", Liveness(False, False, False, 0, None))
        record = self.process(adapter, live=False)[0]
        self.assertEqual((record["would_action"], record["reason"]), ("block", "session_missing"))
        self.assertEqual(self.session().state, "stopped")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM alerts"), 0)

    def test_sixth_resume_in_24h_is_blocked_and_paged(self):
        adapter = FakeAdapter("agy")
        for turn in range(5):
            self.stop(ts=NOW + turn)
            self.assertEqual(
                self.process(adapter, now=LATER + turn * 600)[0]["would_action"], "resume"
            )
        self.stop(ts=NOW + 5)
        record = self.process(adapter, now=LATER + 3000)[0]
        self.assertEqual((record["would_action"], record["reason"]), ("block", "resume_budget"))
        self.assertEqual(sum(c[0] == "resume" for c in adapter.calls), 5)
        self.assertEqual(self.session().state, "blocked")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM alerts WHERE \"class\"='page'"), 1)

    def test_budget_is_a_rolling_24h_window(self):
        adapter = FakeAdapter("agy")
        for turn in range(5):
            self.stop(ts=NOW + turn)
            self.process(adapter, now=LATER + turn)
        self.stop(ts=NOW + 100_000)
        self.assertEqual(
            self.process(adapter, now=NOW + 100_000 + 3600)[0]["would_action"], "resume"
        )

    def test_breaker_reset_also_resets_the_budget(self):
        adapter = FakeAdapter("agy")
        for turn in range(6):
            self.stop(ts=NOW + turn)
            self.process(adapter, now=LATER + turn * 600)
        self.assertEqual(self.session().state, "blocked")
        self.assertEqual(resume.reset_breaker(self.conn, "s1", LATER + 4000), 1)
        self.stop(ts=NOW + 4001)
        self.assertEqual(self.process(adapter, now=LATER + 4100)[0]["would_action"], "resume")

    def test_breaker_trips_after_two_resumed_turns_without_progress(self):
        adapter = FakeAdapter("agy")
        actions = []
        for turn in range(3):
            self.stop(ts=NOW + turn)
            actions.append(
                self.process(adapter, now=LATER + turn, sig=lambda s: "same")[0]["would_action"]
            )
        self.assertEqual(actions, ["resume", "resume", "block"])
        self.assertEqual(self.session().state, "blocked")
        self.assertEqual(self.scalar("SELECT noprogress_turns FROM breaker"), 1)
        self.assertEqual(sum(c[0] == "resume" for c in adapter.calls), 2)
        self.stop(ts=NOW + 50)  # blocked stays blocked until reset
        self.assertEqual(self.process(adapter, now=NOW + 9000, sig=lambda s: "same"), [])

    def test_waiting_ticks_never_move_the_breaker(self):
        busy = FakeAdapter("agy", Liveness(True, False, True, NOW, None))  # locked
        self.stop()
        for tick in range(4):
            self.process(busy, now=LATER + tick * 200, sig=lambda s: "same")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM breaker"), 0)
        free = FakeAdapter("agy")
        self.assertEqual(
            self.process(free, now=LATER + 1000, sig=lambda s: "same")[0]["would_action"], "resume"
        )

    def test_unknown_signature_never_trips_the_breaker(self):
        adapter = FakeAdapter("agy")
        for turn in range(4):
            self.stop(ts=NOW + turn)
            self.assertEqual(
                self.process(adapter, now=LATER + turn, sig=lambda s: None)[0]["would_action"],
                "resume",
            )

    def test_compute_sig_is_none_outside_git_and_follows_head_and_pr_head(self):
        row = db.SessionRow(
            "s1", "agy", None, str(self.tmp), None, "stopped", None, None, None, None, 1
        )
        self.assertIsNone(resume.compute_sig(row))
        git = ["git", "-C", str(self.tmp), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "a"], check=True)
        first = resume.compute_sig(row)
        self.assertEqual(resume.compute_sig(row), first)
        with mock.patch.object(resume, "PR_HEAD_PROVIDER", lambda s: "pr-2"):
            self.assertNotEqual(resume.compute_sig(row), first)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "b"], check=True)
        self.assertNotEqual(resume.compute_sig(row), first)

    def test_breaker_reset_unblocks_and_new_progress_clears_the_count(self):
        adapter = FakeAdapter("agy")
        for turn in range(3):
            self.stop(ts=NOW + turn)
            self.process(adapter, now=LATER + turn, sig=lambda s: "same")
        self.assertEqual(resume.reset_breaker(self.conn, "s1", NOW + 9000), 1)
        self.assertEqual(self.session().state, "live")
        self.stop(ts=NOW + 9001)
        self.assertEqual(
            self.process(adapter, now=NOW + 9100, sig=lambda s: "new")[0]["would_action"], "resume"
        )
        self.assertEqual(self.scalar("SELECT noprogress_turns FROM breaker"), 0)

    def test_noprogress_hint_from_stop_hook_trips_the_breaker(self):
        self.stop(kind="stop.noprogress", excerpt=None)
        self.assertEqual(self.session().state, "blocked")
        self.assertEqual(self.process(FakeAdapter("agy")), [])

    def test_needs_human_blocks_and_pages_without_resume(self):
        self.stop(excerpt="credits_required")
        self.assertEqual(self.session().state, "blocked")
        self.assertEqual(self.scalar("SELECT cause FROM alerts"), "needs_human")

    def test_claude_resumes_only_on_an_explicit_error_or_quota_notice(self):
        resume.apply_event(self.conn, event(kind="claude.stop_failure", agent="claude", sid="c1"))
        resume.apply_event(
            self.conn, event(kind="claude.quota_notice", agent="claude", sid="c2", excerpt=None)
        )
        resume.apply_event(self.conn, event(kind="claude.something_else", agent="claude", sid="c3"))
        due = {s: db.get_session(self.conn, "claude", s).due_at for s in ("c1", "c2", "c3")}
        self.assertEqual(
            (due["c1"] is None, due["c2"] is None, due["c3"] is None), (False, False, True)
        )

    def test_locked_and_running_sessions_are_not_resumed(self):
        for liveness, result in (
            (Liveness(True, True, False, NOW, None), "not_live"),
            (Liveness(True, False, True, NOW, None), "locked"),
        ):
            self.setUp()
            self.stop()
            adapter = FakeAdapter("agy", liveness)
            self.process(adapter)
            self.assertEqual([c[0] for c in adapter.calls], ["probe"])
            self.assertEqual(self.scalar("SELECT result FROM resumes"), result)
        self.assertEqual(self.session().due_at, LATER + 120)  # locked: retried soon, absolute

    def test_missing_session_is_blocked_not_resumed(self):
        self.stop()
        adapter = FakeAdapter("agy", Liveness(False, False, False, 0, None))
        self.assertEqual(self.process(adapter)[0]["reason"], "session_missing")
        self.assertEqual([c[0] for c in adapter.calls], ["probe"])
        self.assertEqual(self.session().state, "blocked")

    def test_long_idle_large_transcript_starts_a_fresh_session(self):
        self.stop()
        liveness = Liveness(True, False, False, NOW - 7200, 250_000)
        adapter = FakeAdapter("agy", liveness, Result(True, "ok", "new1"))
        self.assertEqual(self.process(adapter, now=LATER)[0]["template"], "fresh_from_state")
        self.assertEqual(self.session("new1").state, "live")
        self.assertEqual(self.session().state, "done")  # the old row does not stay resuming

    def test_failed_resume_retries_with_backoff(self):
        self.stop()
        self.process(FakeAdapter("agy", result=Result(False, "exit 1")), now=LATER)
        self.assertEqual(self.session().due_at, LATER + 120)  # one resume used: 60 * 2**1
        self.assertEqual(self.scalar("SELECT result FROM resumes"), "failed")

    def test_resume_is_written_ahead_of_the_adapter_call(self):
        self.stop()
        seen = []

        class Spy(FakeAdapter):
            def resume(inner, session, prompt):
                seen.append(
                    (
                        self.scalar("SELECT result FROM resumes"),
                        self.session().state,
                        self.session().due_at,
                    )
                )
                return super().resume(session, prompt)

        self.process(Spy("agy"))
        self.assertEqual(seen, [("started", "resuming", None)])
        self.assertEqual(self.scalar("SELECT result FROM resumes"), "ok")

    def test_live_without_an_adapter_requeues_the_session(self):
        self.stop()
        record = self.process(None)[0]
        self.assertEqual(record["reason"], "no_adapter")
        self.assertEqual((self.session().state, self.session().due_at), ("stopped", LATER + 600))
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM resumes"), 0)
        self.assertEqual(self.process(None, now=LATER + 599), [])
        adapter = FakeAdapter("agy")  # adapters ship: the session is picked up again
        self.assertEqual(self.process(adapter, now=LATER + 600)[0]["would_action"], "resume")

    def test_dry_run_without_an_adapter_does_not_requeue(self):
        self.stop()
        self.process(None, live=False)
        self.assertIsNone(self.session().due_at)

    def test_saving_state_resuming_stamps_updated_at(self):
        self.stop()
        seen = []

        class Spy(FakeAdapter):
            def resume(inner, session, prompt):
                seen.append(self.session().updated_at)
                return super().resume(session, prompt)

        self.process(Spy("agy"), now=LATER)
        self.assertEqual(seen, [LATER])

    def test_crash_during_resume_neither_repeats_nor_undercounts(self):
        self.stop()

        class Crash(FakeAdapter):
            def resume(self, session, prompt):
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.process(Crash("agy"))
        adapter = FakeAdapter("agy")
        self.assertEqual(self.process(adapter, now=LATER + 5), [])  # not due, still resuming
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM resumes WHERE result='started'"), 1)
        self.assertEqual(resume._recent(self.conn, self.session(), LATER + 5), 1)
        self.assertEqual(self.process(adapter, now=LATER + resume.STARTED_STALE + 1), [])
        self.assertEqual(self.scalar("SELECT detail FROM resumes"), "interrupted")
        self.assertEqual(self.session().state, "live")
        self.assertEqual(adapter.calls, [])

    def test_out_of_scope_sessions_are_skipped_by_path_components(self):
        for cwd in ("/elsewhere", "/w-evil", "/w/../etc"):
            resume.apply_event(self.conn, event(sid="far", cwd=cwd))
            adapter = FakeAdapter("agy")
            self.assertEqual(self.process(adapter)[0]["reason"], "out_of_scope", cwd)
            self.assertEqual(adapter.calls, [])
        self.assertTrue(
            resume.in_scope(
                db.SessionRow("x", "agy", None, "/w/sub", None, "s", None, None, None, None, 1)
            )
        )

    def test_initiative_comes_from_the_session_binding_not_the_daemon_env(self):
        bindings = self.tmp / "repo/.superpowers/sdd/.bindings/agy"
        bindings.mkdir(parents=True)
        (bindings / "s1").write_text("2026-12-19-software-factory\n")
        (bindings / "s2").write_text("../../etc/passwd\n")
        with mock.patch.dict(
            os.environ,
            {"LEMELY_FACTORY_ROOT": str(self.tmp), "LEMELY_AGENT_INITIATIVE": "daemon-env"},
        ):
            for sid in ("s1", "s2", "s3"):
                resume.apply_event(self.conn, event(sid=sid, cwd=str(self.tmp / "repo/lane")))
        got = {s: self.session(s).initiative for s in ("s1", "s2", "s3")}
        self.assertEqual(got, {"s1": "2026-12-19-software-factory", "s2": None, "s3": None})

    def test_a_tick_is_capped_and_one_bad_session_does_not_stop_it(self):
        for n in range(5):
            self.stop(session_id=f"s{n}", ts=NOW + n)
        adapter = FakeAdapter("agy")
        calls = []

        def sig(s):
            calls.append(s.session_id)
            if s.session_id == "s0":
                raise RuntimeError("boom")
            return f"sig-{s.session_id}"

        records = self.process(adapter, sig=sig)
        self.assertEqual(len(records), resume.MAX_RESUMES_PER_TICK)
        self.assertEqual(
            self.session("s0").due_at, LATER + 300
        )  # pushed back, not retried every tick
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM resumes"), resume.MAX_RESUMES_PER_TICK)


if __name__ == "__main__":
    unittest.main()
