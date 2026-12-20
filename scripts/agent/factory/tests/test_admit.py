# ruff: noqa: ANN001, ANN003, ANN201, ANN202
import argparse
import importlib
import io
import json
import os
import sys
import tempfile
import unittest
import zoneinfo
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
OPUS, MED, LOW = "plan-first-opus", "plan-first-med", "plan-first-low"
# Members as the live `magpie groups` shows them (providers only).
LIVE_GROUPS = {
    OPUS: ("claude", "codex"),
    MED: ("claude", "agy-cli", "codex", "opencode-zen-free"),
    LOW: ("claude", "codex", "opencode-zen-free"),
}
# Separable groups: only claude backs opus, only codex backs med and low.
SPLIT = {OPUS: ("claude",), MED: ("codex",), LOW: ("codex",)}
GROUPS_TEXT = """\
  Plan first - Med+       group/plan-first-opus   pace                   claude/claude-opus-5-5 · codex/gpt-6.2-sol  ← Antigravity
  Plan first - Med        group/plan-first-med    pace                   claude/claude-sonnet-5-5 · agy-cli/gemini-4-hydrogen · codex/gpt-6.1-terra · opencode-zen-free/nemotron-3.5-super-vl-free  ← Claude Code
  Super Smart             group/super-smart       order · 5 rules        group/plan-first-opus → group/plan-first-med → group/plan-first-low
  Kimi K3                 auto/kimi-k3            smart no member ready  perplexity/kimi-k3 (not served) · copilot/kimi-k3 (not served)
"""  # noqa: E501


def account(provider, remaining, *, pin=None, last=False, week_used=10, week_elapsed=50,
            kind="subscription", used=10):  # fmt: skip
    """A fixture account shaped like GET /v1/magpie/quotas; no real identifiers."""
    resets = datetime.fromtimestamp(NOW + WEEK * (100 - week_elapsed) // 100, UTC).isoformat()
    acct = {
        "provider": provider,
        "kind": kind,
        "plan": "max",
        "pin": pin or f"{provider}/aaaa",
        "windows": [
            {"name": "5 hours", "used": 100 - remaining, "remaining": remaining},
            {"name": "7 days", "used": week_used, "remaining": 100 - week_used, "resetsAt": resets,
             "holds": {"cost": 200.0, "used": used, "since": "2026-12-13T20:00:00+02:00",
                       "routed": {"cost": 50.0}}},
            {"name": "7 days · Fable", "used": 0, "remaining": 100},
        ],
    }  # fmt: skip
    if last:
        acct["last"] = True
    return acct


def pay(claude, codex, **kw):
    """Quota payload: one claude (owner by default) and one codex account."""
    return {"data": [account("claude", claude, last=True, **kw), account("codex", codex, **kw)]}


class Hermetic(unittest.TestCase):
    """No real home config, no real magpie CLI or server."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        patch = mock.patch.dict(
            os.environ,
            {
                "LEMELY_FACTORY_STATE": str(self.root / "state"),
                "LEMELY_SPOOL_DIR": str(self.root / "spool"),
                "LEMELY_FACTORY_CONFIG": str(self.root / "factory.toml"),
                "LEMELY_MAGPIE_BIN": "/nonexistent/magpie",
                "LEMELY_MAGPIE_URL": "http://127.0.0.1:1",  # unreachable: fails open
            },
        )
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("LEMELY_RECOVERY_HOST", None)
        admit._groups_cache.update(at=0.0, value=None)


class AdmitTest(Hermetic):
    def setUp(self):
        super().setUp()
        self.conn = db.connect(self.root / "factory.db")
        self.addCleanup(self.conn.close)

    def records(self, payload, swarm=1, now=NOW, groups=LIVE_GROUPS, pins=()):
        return admit.evaluate(self.conn, payload, swarm, now, groups=groups, owner_pins=pins)

    def decisions(self, payload, **kw):
        return {
            r["group"]: (r["decision"], r["would_tier"])
            for r in self.records(payload, **kw)
            if r["subject"].startswith("tick:")
        }

    # --- schema, fail open -------------------------------------------------------------
    def test_record_matches_contract_schema(self):
        records = self.records(pay(80, 80))
        self.assertEqual(len(records), 3)
        for rec in records:
            self.assertEqual(set(rec), SCHEMA_KEYS)
            self.assertEqual((rec["v"], rec["window"]), (1, "5h"))
            self.assertIn(rec["decision"], {"defer", "allow", "degrade", "cap_swarm"})
            self.assertRegex(rec["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_allow_when_everything_is_green(self):
        got = self.decisions(pay(80, 80))
        self.assertEqual(got, {OPUS: ("allow", "T2"), MED: ("allow", "T1"), LOW: ("allow", "T0")})

    def test_unreachable_magpie_fails_open(self):
        records = admit.evaluate(self.conn, None, 4, NOW)
        self.assertEqual({r["decision"] for r in records}, {"allow"})
        self.assertTrue(all(set(r) == SCHEMA_KEYS for r in records))
        self.assertTrue(all(r["headroom_pct"] is None for r in records))

    def test_fetch_json_returns_none_when_unreachable(self):
        self.assertIsNone(admit.fetch_json("/v1/magpie/quotas", timeout=1))

    def test_evaluate_exception_writes_a_fail_open_error_row(self):
        def boom(_):
            raise RuntimeError("down")

        with self.assertLogs("factoryd.admit", "ERROR"):
            records = admit.tick(self.conn, now=NOW, fetch=boom, groups=lambda: None)
        self.assertEqual(len(records), 1)
        rows = self.conn.execute("SELECT module, record FROM decisions_shadow").fetchall()
        self.assertEqual(len(rows), 1)
        rec = json.loads(rows[0]["record"])
        self.assertEqual(set(rec), SCHEMA_KEYS)
        self.assertEqual((rec["decision"], rec["subject"]), ("allow", "tick:error"))
        self.assertIn("RuntimeError", rec["reason"])
        self.assertIn("fail open", rec["reason"])

    def test_tick_writes_one_row_per_record(self):
        records = admit.tick(
            self.conn,
            now=NOW,
            fetch=lambda _: pay(80, 80),
            groups=lambda: LIVE_GROUPS,
            owner_pins=(),
        )
        rows = self.conn.execute("SELECT ts, module, record FROM decisions_shadow").fetchall()
        self.assertEqual(len(rows), len(records))
        self.assertEqual({r["module"] for r in rows}, {"admit"})
        self.assertEqual(json.loads(rows[0]["record"]), records[0])
        down = admit.tick(self.conn, now=NOW + 60, fetch=lambda _: None, groups=lambda: None)
        self.assertEqual(down[0]["decision"], "allow")

    # --- HIGH1: ladder from live group members -----------------------------------------
    def test_parse_groups_reads_members_and_skips_nested_groups(self):
        got = admit.parse_groups(GROUPS_TEXT)
        self.assertEqual(got[OPUS], ("claude", "codex"))
        self.assertEqual(got[MED], ("claude", "agy-cli", "codex", "opencode-zen-free"))
        self.assertEqual(got["super-smart"], ())  # nested group members are not providers
        self.assertNotIn("kimi-k3", got)  # auto/ ids are not groups

    def test_group_members_come_from_magpie_not_the_fallback(self):
        # Fallback says every group is claude+codex; real members say opus is claude only.
        payload = pay(20, 90)
        live = self.decisions(payload, groups={OPUS: ("claude",), MED: ("codex",), LOW: ("codex",)})
        self.assertEqual(live[MED], ("allow", "T1"))
        self.assertEqual(live[OPUS][0], "degrade")
        fallback = self.decisions(payload, groups=None)
        self.assertNotEqual(fallback[MED], ("allow", "T1"))  # claude is a fallback member

    def test_load_groups_caches_and_falls_back_to_none(self):
        self.assertIsNone(admit.load_groups(NOW))  # bad binary
        script = self.root / "magpie"
        script.write_text("#!/bin/sh\ncat <<'EOF'\n" + GROUPS_TEXT + "EOF\n")
        script.chmod(0o755)
        os.environ["LEMELY_MAGPIE_BIN"] = str(script)
        got = admit.load_groups(NOW)
        self.assertEqual(got[OPUS], ("claude", "codex"))
        script.unlink()
        self.assertEqual(admit.load_groups(NOW + 10), got)  # served from cache

    # --- HIGH2: per-provider headroom, degrade only to a safe lower tier ---------------
    def test_owner_breach_pins_in_place_when_each_lower_tier_shares_the_breach(self):
        records = self.records(pay(25, 90))  # Claude is in every group, Codex is safe
        for record, tier in zip(records, ("T2", "T1", "T0"), strict=True):
            self.assertEqual((record["decision"], record["would_tier"]), ("degrade", tier))
            self.assertIn("pin to safe providers", record["reason"])
            self.assertEqual(record["headroom_pct"], 25.0)

    def test_owner_breach_drops_tier_when_only_lower_tier_has_safe_route(self):
        groups = {**LIVE_GROUPS, OPUS: ("claude",)}
        opus = self.records(pay(25, 90), groups=groups)[0]
        self.assertEqual((opus["decision"], opus["would_tier"]), ("degrade", "T1"))
        self.assertIn("pin to safe providers", opus["reason"])

    def test_degrade_prefers_a_clean_lower_tier(self):
        got = self.decisions(pay(20, 90), groups=SPLIT)
        self.assertEqual(got[OPUS], ("degrade", "T1"))
        self.assertEqual(got[MED], ("allow", "T1"))

    def test_shared_provider_means_no_degrade_only_defer(self):
        # Lower tiers draw on the same breached claude account only: nothing safe below.
        got = self.decisions(
            pay(20, 90), groups={OPUS: ("claude",), MED: ("claude",), LOW: ("claude",)}
        )
        self.assertEqual({v[0] for v in got.values()}, {"defer"})

    def test_defer_when_every_provider_is_below_reserve(self):
        got = self.decisions(pay(10, 10))
        self.assertEqual({v[0] for v in got.values()}, {"defer"})

    def test_exactly_at_reserve_is_allowed(self):
        self.assertEqual(self.decisions(pay(30, 30))[OPUS], ("allow", "T2"))

    def test_unreadable_providers_are_ignored_and_named(self):
        recs = {r["group"]: r for r in self.records(pay(80, 80))}
        self.assertIn("unreadable (ignored): agy-cli,opencode-zen-free", recs[MED]["reason"])
        only = self.records(
            pay(80, 80), groups={OPUS: ("agy-cli",), MED: ("agy-cli",), LOW: ("agy-cli",)}
        )
        self.assertEqual({r["decision"] for r in only}, {"allow"})
        self.assertTrue(all(r["headroom_pct"] is None for r in only))
        self.assertIn("no readable 5h window", only[0]["reason"])

    # --- HIGH3: owner reserve is never masked ------------------------------------------
    def test_second_account_never_masks_an_owner_breach(self):
        payload = {
            "data": [
                account("claude", 20, pin="claude/owner", last=True),
                account("claude", 100, pin="claude/spare"),
                account("codex", 90),
            ]
        }
        status = admit.provider_status(payload, admit.owner_accounts(payload, ()), NOW)
        self.assertEqual(status["claude"]["headroom"], 20.0)
        self.assertEqual(self.decisions(payload, groups=SPLIT)[OPUS][0], "degrade")

    def test_configured_owner_accounts_win_over_the_default(self):
        payload = {
            "data": [
                account("claude", 20, pin="claude/first", last=True),
                account("claude", 100, pin="claude/mine"),
            ]
        }
        mine = admit.owner_accounts(payload, ["claude/mine"])
        self.assertEqual([a["pin"] for a in mine], ["claude/mine"])
        self.assertEqual(admit.provider_status(payload, mine, NOW)["claude"]["headroom"], 100.0)

    def test_owner_config_file_is_read_and_defaults_apply_without_it(self):
        payload = {
            "data": [account("claude", 20, pin="claude/a"), account("claude", 90, pin="claude/b")]
        }
        self.assertEqual(admit.owner_accounts(payload)[0]["pin"], "claude/a")  # first claude
        (self.root / "factory.toml").write_text('[admit]\nowner_accounts = ["claude/b"]\n')
        self.assertEqual(admit.owner_accounts(payload)[0]["pin"], "claude/b")
        (self.root / "factory.toml").write_text("not = [toml")
        self.assertEqual(admit.owner_accounts(payload)[0]["pin"], "claude/a")

    def test_default_owner_prefers_the_last_served_claude_account(self):
        payload = {
            "data": [
                account("claude", 90, pin="claude/a"),
                account("claude", 20, pin="claude/b", last=True),
            ]
        }
        self.assertEqual(admit.owner_accounts(payload, ())[0]["pin"], "claude/b")

    def test_unowned_provider_uses_its_best_account(self):
        payload = {
            "data": [account("codex", 10, pin="codex/x"), account("codex", 90, pin="codex/y")]
        }
        status = admit.provider_status(payload, [], NOW)
        self.assertEqual(status["codex"]["headroom"], 90.0)
        self.assertFalse(status["codex"]["owner"])

    def test_non_subscription_and_stale_windows_are_never_headroom(self):
        balance = account("claude", 100, kind="balance")  # paid overage / credits
        stale = account("claude", 100, pin="claude/stale")
        stale["windows"][0]["notReadSince"] = "2026-12-16T17:50:00+02:00"
        real = account("claude", 20, pin="claude/real")
        payload = {"data": [balance, stale, real]}
        got = admit.provider_status(payload, [], NOW)
        self.assertEqual(got["claude"]["headroom"], 20.0)
        none = admit.provider_status({"data": [balance, stale]}, [], NOW)
        self.assertIsNone(none.get("claude", {}).get("headroom"))

    # --- weekly pace -------------------------------------------------------------------
    def test_pace_line_over_degrades_to_a_clean_paced_tier(self):
        over = pay(80, 80, week_used=60, week_elapsed=10)
        got = self.decisions(over, groups=SPLIT)
        self.assertEqual(got[OPUS][0], "allow")  # every account is over pace: nothing better below
        payload = {
            "data": [
                account("claude", 80, last=True, week_used=60, week_elapsed=10),
                account("codex", 80),
            ]
        }
        mixed = self.decisions(payload, groups=SPLIT)
        self.assertEqual(mixed[OPUS], ("degrade", "T1"))
        self.assertEqual(mixed[MED], ("allow", "T1"))
        self.assertFalse(
            next(r for r in self.records(payload, groups=SPLIT) if r["group"] == OPUS)[
                "weekly_pace_ok"
            ]
        )

    def test_on_pace_and_slack_allow(self):
        under = pay(80, 80, week_used=40, week_elapsed=50)
        slack = pay(80, 80, week_used=54, week_elapsed=50)
        self.assertEqual(self.decisions(under)[OPUS][0], "allow")
        self.assertEqual(self.decisions(slack)[OPUS][0], "allow")
        self.assertEqual(admit.POLICY["pace_slack_pct"], 5)

    def test_pace_slack_is_labelled_tunable_not_d9(self):
        src = (Path(admit.__file__)).read_text(encoding="utf-8")
        line = next(ln for ln in src.splitlines() if '"pace_slack_pct"' in ln)
        self.assertIn("TUNABLE", line)
        self.assertIn("not D9", line)

    # --- swarm cap (MED6) --------------------------------------------------------------
    def test_swarm_cap_uses_owner_account_headroom(self):
        low_owner = self.records(pay(40, 90), swarm=5)
        cap = [r for r in low_owner if r["decision"] == "cap_swarm"]
        self.assertEqual(len(cap), 1)
        self.assertEqual((cap[0]["group"], cap[0]["subject"]), ("swarm", "swarm"))
        self.assertEqual((cap[0]["swarm_cap"], cap[0]["headroom_pct"]), (3, 40.0))
        self.assertTrue(all(r["swarm_cap"] == 3 for r in low_owner))

    def test_swarm_cap_ignores_a_depleted_non_owner_provider(self):
        recs = self.records(pay(80, 10), swarm=5)  # codex low, owner claude fine
        self.assertFalse([r for r in recs if r["decision"] == "cap_swarm"])
        self.assertEqual({r["swarm_cap"] for r in recs}, {admit.POLICY["swarm_max"]})

    def test_no_cap_record_when_swarm_already_small(self):
        small = self.records(pay(40, 90), swarm=3)
        self.assertFalse([r for r in small if r["decision"] == "cap_swarm"])

    # --- night window ------------------------------------------------------------------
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

    def test_zoneinfo_fallback_warns(self):
        try:
            with (
                mock.patch.object(zoneinfo, "ZoneInfo", side_effect=OSError("no tzdata")),
                self.assertLogs("factoryd.admit", "WARNING") as logged,
            ):
                importlib.reload(admit)
            self.assertIn("fixed UTC+2", logged.output[0])
        finally:
            importlib.reload(admit)

    def test_night_records_flag_draft_only(self):
        night = int(datetime(2026, 12, 20, 23, 0, tzinfo=UTC).timestamp())  # 01:00 Cairo
        for rec in self.records(pay(80, 80), now=night):
            self.assertTrue(rec["night_drain"])
            self.assertIn("draft PRs only", rec["reason"])
        for rec in self.records(pay(80, 80)):
            self.assertFalse(rec["night_drain"])

    # --- burn, calibration, entry points -----------------------------------------------
    def test_burn_rate_from_earlier_ticks_and_reset_restarts_baseline(self):
        def row(ts, headroom):
            rec = {"group": OPUS, "subject": f"tick:{OPUS}", "headroom_pct": headroom}
            self.conn.execute(
                "INSERT INTO decisions_shadow (ts, module, record) VALUES (?, 'admit', ?)",
                (ts, json.dumps(rec)),
            )

        row(NOW - 1800, 70.0)
        row(NOW - 900, 60.0)
        self.assertEqual(admit.burn_per_hour(self.conn, OPUS, 50.0, NOW), 40.0)
        self.assertEqual(admit.burn_per_hour(self.conn, MED, 50.0, NOW), 0.0)
        self.assertEqual(admit.burn_per_hour(self.conn, OPUS, 100.0, NOW), 0.0)  # reset

    def test_calibrate_reports_routed_share_and_no_ratio_gate(self):
        usage = {"providers": [{"id": "claude", "cost": 100.0}]}
        out = admit.calibrate(pay(80, 80), usage)
        claude = next(row for row in out if row["provider"] == "claude")
        self.assertEqual(claude["routed_share"], 0.25)
        self.assertEqual(claude["usd_per_window_pct"], 20.0)
        self.assertEqual(claude["usage_cost_reference_only"], 100.0)
        self.assertNotIn("ratio_holds_to_usage", claude)
        self.assertIn("not a gate", claude["note"])
        self.assertNotIn("@", json.dumps(out))

    def test_main_calibrate_unreachable_exits_zero(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(admit.main(argparse.Namespace(rest=["calibrate"])), 0)
        self.assertIn("unreachable", out.getvalue())

    def test_shadow_only_no_enforcement_surface(self):
        self.assertFalse(hasattr(admit, "enforce"))
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
            admit.main(argparse.Namespace(rest=["--enforce"]))


class CliWiringTest(Hermetic):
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
