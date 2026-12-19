# ruff: noqa: ANN001, ANN003, ANN201, ANN202
import argparse
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from factory import admit, cli, db

SCHEMA_KEYS = {
    "v", "ts", "group", "window", "headroom_pct", "burn_pct_per_h", "reserve_pct",
    "weekly_pace_ok", "night_drain", "swarm_size", "swarm_cap", "decision", "subject",
    "would_tier", "reason",
}  # fmt: skip
NOW = int(datetime(2026, 12, 20, 12, 0, tzinfo=UTC).timestamp())  # midday: not night
WEEK = 7 * 24 * 3600


def account(provider, remaining, *, used=10, week_used=10, week_elapsed=50, kind="subscription"):
    """A fixture account shaped like GET /v1/magpie/quotas; no real identifiers."""
    resets = datetime.fromtimestamp(NOW + WEEK * (100 - week_elapsed) // 100, UTC).isoformat()
    return {
        "provider": provider,
        "kind": kind,
        "plan": "max",
        "windows": [
            {"name": "5 hours", "used": 100 - remaining, "remaining": remaining},
            {"name": "7 days", "used": week_used, "remaining": 100 - week_used, "resetsAt": resets,
             "holds": {"cost": 200.0, "used": used, "since": "2026-12-13T20:00:00+02:00",
                       "routed": {"cost": 50.0}}},
            {"name": "7 days · Fable", "used": 0, "remaining": 100},
        ],
    }  # fmt: skip


def pay(claude, codex, **kw):
    """Quota payload: groups see opus=claude, low=codex, med=best of both (see POLICY ladder)."""
    return {"data": [account("claude", claude, **kw), account("codex", codex, **kw)]}


class AdmitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conn = db.connect(Path(self.tmp.name) / "factory.db")
        self.addCleanup(self.conn.close)

    def run_eval(self, payload, swarm=1, now=NOW):
        return {
            (r["group"], r["decision"]): r for r in admit.evaluate(self.conn, payload, swarm, now)
        }

    def decisions(self, payload, swarm=1, now=NOW):
        return {
            r["group"]: (r["decision"], r["would_tier"])
            for r in admit.evaluate(self.conn, payload, swarm, now)
            if r["subject"].startswith("tick:")
        }

    def test_record_matches_contract_schema(self):
        records = admit.evaluate(self.conn, pay(80, 80), 1, NOW)
        self.assertEqual(len(records), 3)
        for rec in records:
            self.assertEqual(set(rec), SCHEMA_KEYS)
            self.assertEqual(rec["v"], 1)
            self.assertEqual(rec["window"], "5h")
            self.assertIn(rec["decision"], {"defer", "allow", "degrade", "cap_swarm"})
            self.assertRegex(rec["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_allow_when_above_reserve_and_on_pace(self):
        got = self.decisions(pay(80, 80))
        self.assertEqual(
            set(got.values()) - {("allow", "T2"), ("allow", "T1"), ("allow", "T0")}, set()
        )

    def test_reserve_breach_degrades_to_a_lower_tier(self):
        got = self.decisions(pay(25, 80))
        self.assertEqual(got["plan-first-opus"], ("degrade", "T1"))  # codex lifts T1

    def test_degrade_before_stop_skips_breached_tiers(self):
        payload = {"data": [account("claude", 10), account("codex", 90)]}
        got = self.decisions(payload)
        self.assertEqual(got["plan-first-opus"][0], "degrade")
        self.assertNotEqual(got["plan-first-opus"][1], "T2")

    def test_defer_only_when_nothing_lower_is_left(self):
        got = self.decisions(pay(10, 10))
        self.assertEqual(got["plan-first-opus"][0], "defer")
        self.assertEqual(got["plan-first-low"][0], "defer")

    def test_exactly_at_reserve_is_allowed(self):
        self.assertEqual(self.decisions(pay(30, 30))["plan-first-opus"], ("allow", "T2"))

    def test_pace_line_over_degrades_and_under_allows(self):
        over = pay(80, 80, week_used=60, week_elapsed=10)
        under = pay(80, 80, week_used=40, week_elapsed=50)
        self.assertEqual(self.decisions(over)["plan-first-opus"][0], "degrade")
        self.assertTrue(
            all(not r["weekly_pace_ok"] for r in admit.evaluate(self.conn, over, 1, NOW))
        )
        self.assertEqual(self.decisions(under)["plan-first-opus"][0], "allow")

    def test_pace_slack_is_tolerated(self):
        self.assertEqual(
            self.decisions(pay(80, 80, week_used=54, week_elapsed=50))["plan-first-opus"][0],
            "allow",
        )

    def test_lowest_tier_over_pace_is_not_stopped(self):
        over = pay(80, 80, week_used=60, week_elapsed=10)
        self.assertEqual(self.decisions(over)["plan-first-low"], ("allow", "T0"))

    def test_swarm_cap_below_half_headroom(self):
        records = admit.evaluate(self.conn, pay(40, 80), 5, NOW)
        cap = [r for r in records if r["decision"] == "cap_swarm"]
        self.assertEqual(len(cap), 1)
        self.assertEqual(cap[0]["swarm_cap"], 3)
        self.assertEqual(cap[0]["group"], "plan-first-opus")
        self.assertTrue(all(r["swarm_cap"] == 3 for r in records))

    def test_no_cap_record_when_swarm_already_small_or_headroom_high(self):
        small = admit.evaluate(self.conn, pay(40, 80), 3, NOW)
        high = admit.evaluate(self.conn, pay(60, 80), 5, NOW)
        self.assertFalse([r for r in small if r["decision"] == "cap_swarm"])
        self.assertFalse([r for r in high if r["decision"] == "cap_swarm"])
        self.assertEqual({r["swarm_cap"] for r in high}, {admit.POLICY["swarm_max"]})

    def test_night_window_boundaries_winter(self):
        def at(h, m):  # 2026-12-20 Cairo is UTC+2
            return int(
                (datetime(2026, 12, 20, tzinfo=UTC) + timedelta(hours=h - 2, minutes=m)).timestamp()
            )

        self.assertFalse(admit.in_night_drain(at(0, 29)))
        self.assertTrue(admit.in_night_drain(at(0, 30)))
        self.assertTrue(admit.in_night_drain(at(6, 59)))
        self.assertFalse(admit.in_night_drain(at(7, 0)))

    @unittest.skipUnless(
        getattr(admit.CAIRO, "key", None) == "Africa/Cairo", "tz database not installed"
    )
    def test_night_window_follows_egypt_dst(self):
        def utc(month, day, h, m):
            return int(datetime(2026, month, day, h, m, tzinfo=UTC).timestamp())

        # July is UTC+3 (DST): 21:15Z is 00:15 local, 21:30Z is 00:30, 04:00Z is 07:00.
        self.assertFalse(admit.in_night_drain(utc(7, 1, 21, 15)))
        self.assertTrue(admit.in_night_drain(utc(7, 1, 21, 30)))
        self.assertTrue(admit.in_night_drain(utc(7, 2, 3, 59)))
        self.assertFalse(admit.in_night_drain(utc(7, 2, 4, 0)))
        # December is UTC+2: the same instants are an hour earlier on the local clock.
        self.assertTrue(admit.in_night_drain(utc(12, 1, 22, 30)))
        self.assertFalse(admit.in_night_drain(utc(12, 1, 22, 15)))
        self.assertTrue(admit.in_night_drain(utc(12, 2, 4, 59)))
        self.assertFalse(admit.in_night_drain(utc(12, 2, 5, 0)))

    def test_night_records_flag_draft_only(self):
        night = int(datetime(2026, 12, 20, 23, 0, tzinfo=UTC).timestamp())  # 01:00 Cairo
        for rec in admit.evaluate(self.conn, pay(80, 80), 1, night):
            self.assertTrue(rec["night_drain"])
            self.assertIn("draft PRs only", rec["reason"])
        for rec in admit.evaluate(self.conn, pay(80, 80), 1, NOW):
            self.assertFalse(rec["night_drain"])

    def test_unreachable_magpie_fails_open(self):
        records = admit.evaluate(self.conn, None, 4, NOW)
        self.assertEqual({r["decision"] for r in records}, {"allow"})
        self.assertTrue(all(set(r) == SCHEMA_KEYS for r in records))
        self.assertTrue(all(r["headroom_pct"] is None for r in records))

    def test_fetch_json_returns_none_when_unreachable(self):
        with mock.patch.dict(os.environ, {"LEMELY_MAGPIE_URL": "http://127.0.0.1:1"}):
            self.assertIsNone(admit.fetch_json("/v1/magpie/quotas", timeout=1))

    def test_tick_writes_rows_and_never_raises(self):
        records = admit.tick(self.conn, now=NOW, fetch=lambda _: pay(80, 80))
        rows = self.conn.execute("SELECT ts, module, record FROM decisions_shadow").fetchall()
        self.assertEqual(len(rows), len(records))
        self.assertEqual({r["module"] for r in rows}, {"admit"})
        self.assertEqual(json.loads(rows[0]["record"]), records[0])

        def boom(_):
            raise RuntimeError("down")

        with self.assertLogs("factoryd.admit", "ERROR"):
            self.assertEqual(admit.tick(self.conn, now=NOW + 60, fetch=boom), [])
        self.assertEqual(
            admit.tick(self.conn, now=NOW + 120, fetch=lambda _: None)[0]["decision"], "allow"
        )

    def test_shadow_only_no_enforcement_surface(self):
        self.assertFalse(hasattr(admit, "enforce"))
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
            admit.main(argparse.Namespace(rest=["--enforce"]))

    def test_non_subscription_and_stale_windows_are_never_headroom(self):
        balance = account("claude", 100, kind="balance")  # paid overage / credits
        stale = account("claude", 100)
        stale["windows"][0]["notReadSince"] = "2026-12-16T17:50:00+02:00"
        real = account("claude", 20)
        got = admit.group_status({"data": [balance, stale, real]}, ("claude",), NOW)
        self.assertEqual(got["headroom_pct"], 20.0)
        none = admit.group_status({"data": [balance, stale]}, ("claude",), NOW)
        self.assertIsNone(none["headroom_pct"])

    def test_burn_rate_from_earlier_ticks_and_reset_restarts_baseline(self):
        def row(ts, headroom):
            rec = {
                "group": "plan-first-opus",
                "subject": "tick:plan-first-opus",
                "headroom_pct": headroom,
            }
            self.conn.execute(
                "INSERT INTO decisions_shadow (ts, module, record) VALUES (?, 'admit', ?)",
                (ts, json.dumps(rec)),
            )

        row(NOW - 1800, 70.0)
        row(NOW - 900, 60.0)
        self.assertEqual(admit.burn_per_hour(self.conn, "plan-first-opus", 50.0, NOW), 40.0)
        self.assertEqual(admit.burn_per_hour(self.conn, "plan-first-med", 50.0, NOW), 0.0)
        self.assertEqual(
            admit.burn_per_hour(self.conn, "plan-first-opus", 100.0, NOW), 0.0
        )  # reset

    def test_calibrate_reports_ratio_without_identifiers(self):
        usage = {
            "since": "2026-12-14T00:00:00+02:00",
            "providers": [{"id": "claude", "cost": 100.0}],
        }
        out = admit.calibrate(pay(80, 80), usage)
        claude = next(row for row in out if row["provider"] == "claude")
        self.assertEqual(claude["ratio_holds_to_usage"], 2.0)
        self.assertEqual(claude["routed_share"], 0.25)
        self.assertEqual(claude["usd_per_window_pct"], 20.0)
        self.assertNotIn("@", json.dumps(out))

    def test_main_calibrate_unreachable_exits_zero(self):
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"LEMELY_MAGPIE_URL": "http://127.0.0.1:1"}),
            redirect_stdout(out),
        ):
            self.assertEqual(admit.main(argparse.Namespace(rest=["calibrate"])), 0)
        self.assertIn("unreachable", out.getvalue())

    def test_main_default_runs_one_shadow_tick(self):
        with (
            mock.patch.dict(
                os.environ,
                {"LEMELY_MAGPIE_URL": "http://127.0.0.1:1", "LEMELY_FACTORY_STATE": self.tmp.name},
            ),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(admit.main(argparse.Namespace(rest=["--shadow"])), 0)
        conn = db.connect(Path(self.tmp.name) / "factory.db")
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM decisions_shadow").fetchone()[0], 3)


class CliWiringTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        patch = mock.patch.dict(
            os.environ,
            {
                "LEMELY_FACTORY_STATE": str(self.root / "state"),
                "LEMELY_SPOOL_DIR": str(self.root / "spool"),
                "LEMELY_MAGPIE_URL": "http://127.0.0.1:1",  # unreachable: fails open
            },
        )
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("LEMELY_RECOVERY_HOST", None)

    def shadow_rows(self):
        conn = db.connect()
        self.addCleanup(conn.close)
        return conn.execute("SELECT module FROM decisions_shadow").fetchall()

    def test_admit_subcommand_dispatches_and_writes_shadow_rows(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["admit", "--shadow"]), 0)
        self.assertEqual([r["module"] for r in self.shadow_rows()], ["admit"] * 3)

    def test_run_once_admit_flag_adds_a_shadow_tick_and_default_does_not(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["run", "--once"]), 0)
        self.assertEqual(self.shadow_rows(), [])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["run", "--once", "--admit"]), 0)
        self.assertEqual(len(self.shadow_rows()), 3)


if __name__ == "__main__":
    unittest.main()
