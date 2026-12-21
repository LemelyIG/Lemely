"""Tests for factory.alerts. No network: every transport is a fake."""

# ruff: noqa: ANN001, ANN002, ANN201, ANN202

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from calendar import timegm
from pathlib import Path
from time import strptime

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from factory import alerts

SID = "7f3c9a10-aaaa-bbbb-cccc-0123456789ab"


def epoch(iso: str) -> int:
    return timegm(strptime(iso, "%Y-%m-%dT%H:%M:%SZ"))


# Cairo is UTC+2 in December: 12:00Z = 14:00 local (awake), 03:20Z = 05:20 local (quiet).
DAY = epoch("2026-12-21T12:00:00Z")
NIGHT = epoch("2026-12-21T03:20:00Z")


def signal(cause: str = "blocked", **over: object) -> dict:
    base = {
        "cause": cause,
        "agent": "agy",
        "session_id": SID,
        "initiative": "2026-12-19-software-factory",
        "lane": "P1.1",
        "pr": 580,
        "ts": DAY,
    }
    base.update(over)
    return base


class FakeTransport:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.calls: list[tuple[str, str, dict, bytes | None]] = []

    def __call__(self, method, url, headers, body) -> bool:
        self.calls.append((method, url, dict(headers), body))
        return self.ok


class FakeChannel:
    def __init__(self, name: str, ok: bool = True) -> None:
        self.name = name
        self.ok = ok
        self.sent: list[dict] = []

    def send(self, payload) -> bool:
        self.sent.append(dict(payload))
        return self.ok


def new_db(test: unittest.TestCase) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    test.addCleanup(conn.close)
    alerts.ensure_schema(conn)
    return conn


class ClassifyTests(unittest.TestCase):
    def test_page_causes(self) -> None:
        for cause in ("blocked", "needs_human", "capacity", "daemon_dead"):
            a = alerts.classify(signal(cause))
            self.assertIsNotNone(a)
            self.assertEqual(a.klass, "page", cause)

    def test_digest_causes(self) -> None:
        for cause in ("resume_done", "pr_merged", "stall_cleared", "approval_pending"):
            self.assertEqual(alerts.classify(signal(cause)).klass, "digest", cause)

    def test_everything_else_is_silent(self) -> None:
        self.assertEqual(alerts.classify(signal("tool_started")).klass, "silent")

    def test_invalid_signal_returns_none(self) -> None:
        self.assertIsNone(alerts.classify({}))
        self.assertIsNone(alerts.classify({"cause": 5}))
        self.assertIsNone(alerts.classify("blocked"))  # type: ignore[arg-type]


class PayloadTests(unittest.TestCase):
    def test_contract_shape(self) -> None:
        p = alerts.classify(signal("blocked", ts=epoch("2026-12-21T03:20:00Z"))).payload
        self.assertEqual(
            p,
            {
                "v": 1,
                "class": "page",
                "cause": "blocked",
                "agent": "agy",
                "session_id": SID,
                "initiative": "2026-12-19-software-factory",
                "lane": "P1.1",
                "pr": 580,
                "ts": "2026-12-21T03:20:00Z",
                "action": f"factoryd breaker reset {SID}",
            },
        )

    def test_accepts_iso_ts(self) -> None:
        p = alerts.classify(signal(ts="2026-12-21T03:20:00Z")).payload
        self.assertEqual(p["ts"], "2026-12-21T03:20:00Z")

    def test_actions_are_fixed_templates(self) -> None:
        for cause in ("needs_human", "capacity", "daemon_dead", "resume_done", "pr_merged"):
            a = alerts.classify(signal(cause)).payload["action"]
            self.assertNotIn(SID, a)
            self.assertTrue(a)

    def test_free_text_ids_are_dropped(self) -> None:
        sig = signal(lane="please fix the secret prompt text", session_id="a b; rm -rf /")
        p = alerts.classify(sig).payload
        self.assertIsNone(p["lane"])
        self.assertIsNone(p["session_id"])
        self.assertEqual(p["action"], "factoryd status")
        self.assertEqual(
            set(p),
            {
                "v",
                "class",
                "cause",
                "agent",
                "session_id",
                "initiative",
                "lane",
                "pr",
                "ts",
                "action",
            },
        )

    def test_extra_signal_keys_never_copied(self) -> None:
        p = alerts.classify(signal(prompt="secret text", text="more")).payload
        self.assertNotIn("prompt", p)
        self.assertNotIn("text", p)

    def test_pr_must_be_int(self) -> None:
        self.assertIsNone(alerts.classify(signal(pr="580; drop")).payload["pr"])
        self.assertIsNone(alerts.classify(signal(pr=True)).payload["pr"])


class SchemaTests(unittest.TestCase):
    def test_columns_match_contract(self) -> None:
        conn = new_db(self)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(alerts)")]
        self.assertEqual(
            cols, ["id", "ts", "class", "cause", "session_id", "channel", "dedupe_key", "sent"]
        )

    def test_idempotent(self) -> None:
        conn = new_db(self)
        alerts.ensure_schema(conn)


class QuietHoursTests(unittest.TestCase):
    def test_boundaries_cairo(self) -> None:
        # Cairo = UTC+2 in December.
        self.assertTrue(alerts.in_quiet_hours(epoch("2026-12-21T21:00:00Z")))  # 23:00
        self.assertFalse(alerts.in_quiet_hours(epoch("2026-12-21T20:59:59Z")))  # 22:59
        self.assertTrue(alerts.in_quiet_hours(epoch("2026-12-21T05:59:59Z")))  # 07:59
        self.assertFalse(alerts.in_quiet_hours(epoch("2026-12-21T06:00:00Z")))  # 08:00

    def test_digest_due(self) -> None:
        eight = epoch("2026-12-21T06:00:00Z")
        self.assertFalse(alerts.digest_due(eight - 1, None))
        self.assertTrue(alerts.digest_due(eight, None))
        self.assertTrue(alerts.digest_due(eight + 3600, eight - 86400))
        self.assertFalse(alerts.digest_due(eight + 3600, eight + 5))
        # sent late yesterday evening: due again today
        self.assertTrue(alerts.digest_due(eight + 60, epoch("2026-12-20T20:00:00Z")))


class DispatchTests(unittest.TestCase):
    def channels(self, **ok: bool):
        names = ("simplepush", "telegram", "slack", "pwa_push")
        return {n: FakeChannel(n, ok.get(n, True)) for n in names}

    def run_dispatch(self, sigs, conn, chans, live=False, now=DAY):
        return alerts.dispatch(sigs, conn, list(chans.values()), live=live, now=now)

    def test_dry_run_records_and_calls_nothing(self) -> None:
        conn, chans = new_db(self), self.channels()
        out = self.run_dispatch([signal("blocked")], conn, chans)
        self.assertEqual([(c, p["cause"]) for c, p in out], [("simplepush", "blocked")])
        self.assertTrue(all(not c.sent for c in chans.values()))
        rows = conn.execute("SELECT class, cause, session_id, channel, sent FROM alerts").fetchall()
        self.assertEqual(rows, [("page", "blocked", SID, "simplepush", 0)])

    def test_live_page_uses_simplepush_only_on_success(self) -> None:
        conn, chans = new_db(self), self.channels()
        self.run_dispatch([signal("needs_human")], conn, chans, live=True)
        self.assertEqual(len(chans["simplepush"].sent), 1)
        self.assertEqual(chans["telegram"].sent, [])
        self.assertEqual(conn.execute("SELECT sent FROM alerts").fetchall(), [(1,)])

    def test_live_page_falls_back_to_telegram(self) -> None:
        conn, chans = new_db(self), self.channels(simplepush=False)
        self.run_dispatch([signal("daemon_dead")], conn, chans, live=True)
        self.assertEqual(len(chans["telegram"].sent), 1)
        rows = conn.execute("SELECT channel, sent FROM alerts ORDER BY id").fetchall()
        self.assertEqual(rows, [("simplepush", -1), ("telegram", 1)])

    def test_page_telegram_when_simplepush_unconfigured(self) -> None:
        conn = new_db(self)
        tg = FakeChannel("telegram")
        alerts.dispatch([signal("capacity")], conn, [tg], live=True, now=DAY)
        self.assertEqual(len(tg.sent), 1)

    def test_page_with_no_channels_is_recorded_unsent(self) -> None:
        conn = new_db(self)
        out = alerts.dispatch([signal("blocked")], conn, [], live=True, now=DAY)
        self.assertEqual(out, [])
        self.assertEqual(
            conn.execute("SELECT channel, sent FROM alerts").fetchall(), [("none", -1)]
        )

    def test_digest_goes_to_slack_and_pwa(self) -> None:
        conn, chans = new_db(self), self.channels()
        self.run_dispatch([signal("pr_merged")], conn, chans, live=True)
        self.assertEqual(len(chans["slack"].sent), 1)
        self.assertEqual(len(chans["pwa_push"].sent), 1)
        self.assertEqual(chans["simplepush"].sent, [])
        self.assertEqual(chans["telegram"].sent, [])
        self.assertEqual(chans["slack"].sent[0], chans["pwa_push"].sent[0])

    def test_silent_goes_nowhere(self) -> None:
        conn, chans = new_db(self), self.channels()
        out = self.run_dispatch([signal("tool_started")], conn, chans, live=True)
        self.assertEqual(out, [])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM alerts").fetchone(), (0,))
        self.assertTrue(all(not c.sent for c in chans.values()))

    def test_page_dedupe_six_hours(self) -> None:
        conn, chans = new_db(self), self.channels()
        self.run_dispatch([signal("blocked")], conn, chans, live=True, now=DAY)
        self.run_dispatch([signal("blocked")], conn, chans, live=True, now=DAY + 6 * 3600 - 1)
        self.assertEqual(len(chans["simplepush"].sent), 1)
        self.run_dispatch([signal("blocked")], conn, chans, live=True, now=DAY + 6 * 3600)
        self.assertEqual(len(chans["simplepush"].sent), 2)

    def test_dedupe_is_per_cause_and_session(self) -> None:
        conn, chans = new_db(self), self.channels()
        sigs = [
            signal("blocked"),
            signal("blocked", session_id="other"),
            signal("needs_human"),
            signal("blocked"),
        ]
        self.run_dispatch(sigs, conn, chans, live=True)
        self.assertEqual(len(chans["simplepush"].sent), 3)

    def test_dry_run_dedupes_repeated_ticks(self) -> None:
        conn, chans = new_db(self), self.channels()
        a = self.run_dispatch([signal("blocked")], conn, chans)
        b = self.run_dispatch([signal("blocked")], conn, chans, now=DAY + 60)
        self.assertEqual((len(a), len(b)), (1, 0))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM alerts").fetchone(), (1,))

    def test_failed_live_send_is_retried(self) -> None:
        conn = new_db(self)
        sp = FakeChannel("simplepush", ok=False)
        alerts.dispatch([signal("blocked")], conn, [sp], live=True, now=DAY)
        alerts.dispatch([signal("blocked")], conn, [sp], live=True, now=DAY + 299)
        self.assertEqual(len(sp.sent), 1)  # backoff: no resend inside 5 min
        alerts.dispatch([signal("blocked")], conn, [sp], live=True, now=DAY + 300)
        self.assertEqual(len(sp.sent), 2)

    def test_dry_run_rows_do_not_block_live(self) -> None:
        conn, chans = new_db(self), self.channels()
        self.run_dispatch([signal("blocked")], conn, chans)
        self.run_dispatch([signal("blocked")], conn, chans, live=True, now=DAY + 60)
        self.assertEqual(len(chans["simplepush"].sent), 1)

    def test_quiet_hours_hold_digest(self) -> None:
        conn, chans = new_db(self), self.channels()
        out = self.run_dispatch([signal("pr_merged", ts=NIGHT)], conn, chans, live=True, now=NIGHT)
        self.assertEqual(out, [])
        self.assertTrue(all(not c.sent for c in chans.values()))
        self.assertEqual(
            conn.execute("SELECT class, channel, sent FROM alerts").fetchall(),
            [("digest", "held", 0)],
        )
        # held again on the next tick: no duplicate row
        self.run_dispatch([signal("pr_merged", ts=NIGHT)], conn, chans, live=True, now=NIGHT + 60)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM alerts").fetchone(), (1,))

    def test_quiet_hours_never_hold_page(self) -> None:
        conn, chans = new_db(self), self.channels()
        self.run_dispatch([signal("blocked", ts=NIGHT)], conn, chans, live=True, now=NIGHT)
        self.assertEqual(len(chans["simplepush"].sent), 1)

    def test_flush_held(self) -> None:
        conn, chans = new_db(self), self.channels()
        self.run_dispatch([signal("pr_merged")], conn, chans, live=True, now=NIGHT)
        self.assertEqual(alerts.held_count(conn), 1)
        self.assertEqual(alerts.flush_held(conn), 1)
        self.assertEqual(alerts.held_count(conn), 0)
        self.assertEqual(alerts.flush_held(conn), 0)

    def test_channel_exception_counts_as_failure(self) -> None:
        class Boom:
            name = "simplepush"

            def send(self, payload) -> bool:
                raise RuntimeError("secret-url")

        conn = new_db(self)
        tg = FakeChannel("telegram")
        alerts.dispatch([signal("blocked")], conn, [Boom(), tg], live=True, now=DAY)
        self.assertEqual(len(tg.sent), 1)

    def test_digest_payload_dispatch(self) -> None:
        conn, chans = new_db(self), self.channels()
        digest = alerts.build_digest(STATUS, 0)
        out = alerts.dispatch_payload(digest, conn, list(chans.values()), live=False, now=DAY)
        self.assertEqual({c for c, _ in out}, {"slack", "pwa_push"})


class ChannelTests(unittest.TestCase):
    payload = alerts.classify(signal("blocked", ts=DAY)).payload

    def test_simplepush_request(self) -> None:
        t = FakeTransport()
        ch = alerts.Simplepush({"key": "KEY123"}, t)
        self.assertTrue(ch.send(self.payload))
        method, url, headers, body = t.calls[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, "https://api.simplepu.sh/v1/notifications/json")
        self.assertEqual(headers, {"API-Token": "KEY123", "Content-Type": "application/json"})
        self.assertEqual(
            json.loads(body),
            {
                "title": "factory blocked",
                "content": alerts.format_text(self.payload),
                "priority": 4,
            },
        )

    def test_slack_request_is_json_with_payload_text(self) -> None:
        t = FakeTransport()
        ch = alerts.SlackWebhook({"webhook_url": "https://hooks.slack.com/services/T/B/x"}, t)
        self.assertTrue(ch.send(self.payload))
        _, url, headers, body = t.calls[0]
        self.assertEqual(url, "https://hooks.slack.com/services/T/B/x")
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertIn("blocked", json.loads(body)["text"])

    def test_telegram_request(self) -> None:
        t = FakeTransport()
        ch = alerts.Telegram({"bot_token": "123:TOKENTOKEN1", "chat_id": "42"}, t)
        self.assertTrue(ch.send(self.payload))
        _, url, _, body = t.calls[0]
        self.assertIn("api.telegram.org/bot123:TOKENTOKEN1/sendMessage", url)
        self.assertIn(b"chat_id=42", body)

    def test_pwa_stub_records(self) -> None:
        ch = alerts.PwaPushStub()
        self.assertTrue(ch.send(self.payload))
        self.assertEqual(ch.sent, [self.payload])

    def test_failure_propagates_false(self) -> None:
        t = FakeTransport(ok=False)
        self.assertFalse(alerts.Simplepush({"key": "K"}, t).send(self.payload))

    def test_transport_exception_swallowed_without_leak(self) -> None:
        def boom(*_a):
            raise OSError("https://hooks.slack.com/services/secret")

        ch = alerts.SlackWebhook({"webhook_url": "https://hooks.slack.com/services/secret"}, boom)
        self.assertFalse(ch.send(self.payload))

    def test_names(self) -> None:
        self.assertEqual(alerts.Simplepush({"key": "k"}, FakeTransport()).name, "simplepush")
        self.assertEqual(alerts.SlackWebhook({}, FakeTransport()).name, "slack")
        self.assertEqual(alerts.Telegram({}, FakeTransport()).name, "telegram")
        self.assertEqual(alerts.PwaPushStub().name, "pwa_push")


class ConfigTests(unittest.TestCase):
    def write(self, text: str, mode: int = 0o600) -> Path:
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        p = Path(d) / "factory.toml"
        p.write_text(text)
        os.chmod(p, mode)
        return p

    def test_loads_0600(self) -> None:
        p = self.write('heartbeat_url = "https://hc-ping.com/abc"\n[simplepush]\nkey = "K"\n')
        cfg = alerts.load_config(p)
        self.assertEqual(cfg.reason, None)
        self.assertEqual(cfg.data["simplepush"]["key"], "K")

    def test_refuses_wrong_mode(self) -> None:
        p = self.write('[simplepush]\nkey = "K"\n', mode=0o644)
        cfg = alerts.load_config(p)
        self.assertEqual(cfg.data, {})
        self.assertEqual(cfg.reason, "unconfigured")

    def test_missing_file_unconfigured(self) -> None:
        cfg = alerts.load_config(Path("/nonexistent/factory.toml"))
        self.assertEqual((cfg.data, cfg.reason), ({}, "unconfigured"))

    def test_bad_toml_unconfigured(self) -> None:
        cfg = alerts.load_config(self.write("not = [valid"))
        self.assertEqual((cfg.data, cfg.reason), ({}, "unconfigured"))

    def test_build_channels_skips_missing_keys(self) -> None:
        p = self.write('[simplepush]\nkey = "K"\n[slack]\n')
        names = [c.name for c in alerts.build_channels(alerts.load_config(p), FakeTransport())]
        self.assertEqual(names, ["simplepush", "pwa_push"])

    def test_build_channels_all(self) -> None:
        p = self.write(
            '[simplepush]\nkey="K"\n[slack]\nwebhook_url="https://hooks.slack.com/services/T/B/x"\n'
            '[telegram]\nbot_token="123456:ABCdefGHIjkl"\nchat_id="1"\n'
        )
        names = sorted(
            c.name for c in alerts.build_channels(alerts.load_config(p), FakeTransport())
        )
        self.assertEqual(names, ["pwa_push", "simplepush", "slack", "telegram"])

    def test_build_channels_unconfigured_file_gives_only_stub(self) -> None:
        cfg = alerts.load_config(Path("/nonexistent/factory.toml"))
        names = [c.name for c in alerts.build_channels(cfg, FakeTransport())]
        self.assertEqual(names, ["pwa_push"])

    def test_default_transport_has_no_network_at_import(self) -> None:
        # Constructing channels with the default transport must not call out.
        alerts.build_channels(alerts.Config({"simplepush": {"key": "K"}}, None))


class HeartbeatTests(unittest.TestCase):
    def test_rate_limited_to_once_per_60s(self) -> None:
        now = [1000.0]
        t = FakeTransport()
        hb = alerts.Heartbeat(lambda: "https://hc-ping.com/abc", t, lambda: now[0])
        self.assertTrue(hb.beat())
        now[0] += 59
        self.assertFalse(hb.beat())
        now[0] += 1
        self.assertTrue(hb.beat())
        self.assertEqual([c[0] for c in t.calls], ["GET", "GET"])

    def test_no_url_no_call(self) -> None:
        t = FakeTransport()
        hb = alerts.Heartbeat(lambda: None, t, lambda: 0.0)
        self.assertFalse(hb.beat())
        self.assertEqual(t.calls, [])

    def test_failure_fails_open(self) -> None:
        def boom(*_a):
            raise OSError("down")

        hb = alerts.Heartbeat(lambda: "https://hc-ping.com/abc", boom, lambda: 0.0)
        self.assertFalse(hb.beat())

    def test_failed_attempt_still_rate_limited(self) -> None:
        t = FakeTransport(ok=False)
        hb = alerts.Heartbeat(lambda: "https://hc-ping.com/abc", t, lambda: 5.0)
        self.assertFalse(hb.beat())
        self.assertFalse(hb.beat())
        self.assertEqual(len(t.calls), 1)

    def test_url_getter_error_swallowed(self) -> None:
        def bad():
            raise RuntimeError("x")

        hb = alerts.Heartbeat(bad, FakeTransport(), lambda: 0.0)
        self.assertFalse(hb.beat())

    def test_getter_from_config(self) -> None:
        cfg = alerts.Config({"heartbeat_url": "https://hc-ping.com/abc"}, None)
        self.assertEqual(alerts.heartbeat_url_getter(lambda: cfg)(), "https://hc-ping.com/abc")
        self.assertIsNone(alerts.heartbeat_url_getter(lambda: alerts.Config({}, "unconfigured"))())


STATUS = {
    "v": 1,
    "generated_at": "2026-12-21T06:00:00Z",
    "headline": "2 initiatives working, 1 waiting on you",
    "initiatives": [],
    "agents": [],
    "waiting_on_you": [
        {
            "id": "w-12",
            "kind": "merge",
            "title": "Merge PR #580 (R3)",
            "options": ["A"],
            "link": "x",
        }
    ],
    "feed": [
        {"ts": "2026-12-21T01:00:00Z", "agent_ref": "agy:7f3c", "text": "old event"},
        {"ts": "2026-12-21T05:59:30Z", "agent_ref": "agy:7f3c", "text": "CI green on #580"},
    ],
    "health": {
        "stalled_lanes": 1,
        "breakers_tripped": 2,
        "resumes_24h": 3,
        "quota": [{"group": "plan-first-opus", "resting": True, "resets_at": None}],
        "daemon": {"last_tick": "2026-12-21T05:59:58Z", "dry_run": True},
    },
    "prs": [
        {"number": 580, "lane": "P1.1", "state": "open", "ci": "green", "risk": "R3"},
        {"number": 581, "lane": "P1.2", "state": "merged", "ci": "none", "risk": "R1"},
    ],
}


class DigestTests(unittest.TestCase):
    def test_digest_shape(self) -> None:
        d = alerts.build_digest(STATUS, epoch("2026-12-21T05:00:00Z"))
        self.assertEqual(d["v"], 1)
        self.assertEqual(d["class"], "digest")
        self.assertEqual(d["cause"], "morning_digest")
        self.assertEqual(d["ts"], "2026-12-21T06:00:00Z")
        self.assertEqual(d["waiting_on_you"], ["w-12"])
        self.assertEqual(
            d["prs"],
            [
                {"number": 580, "lane": "P1.1", "state": "open", "ci": "green"},
                {"number": 581, "lane": "P1.2", "state": "merged", "ci": "none"},
            ],
        )
        self.assertEqual(d["health"]["stalled_lanes"], 1)
        self.assertEqual(d["health"]["breakers_tripped"], 2)
        self.assertEqual(d["health"]["resumes_24h"], 3)
        self.assertEqual(d["health"]["quota_resting"], ["plan-first-opus"])
        self.assertEqual(d["feed_events"], 1)  # only the item after since
        self.assertEqual(d["held"], [])
        self.assertEqual(
            d["headline"], "1 waiting on you, 2 PRs, 1 stalled, 2 breakers, 0 overnight events"
        )

    def test_digest_drops_free_text(self) -> None:
        blob = json.dumps(alerts.build_digest(STATUS, 0))
        self.assertNotIn("CI green", blob)
        self.assertNotIn("Merge PR", blob)

    def test_digest_tolerates_empty_status(self) -> None:
        d = alerts.build_digest({}, 0)
        self.assertEqual(d["class"], "digest")
        self.assertEqual(d["waiting_on_you"], [])
        self.assertEqual(d["prs"], [])
        self.assertEqual(d["feed_events"], 0)

    def test_headline_is_never_copied_from_status(self) -> None:
        d = alerts.build_digest({"headline": "secret repo text " * 20}, 0)
        self.assertNotIn("secret", json.dumps(d))
        self.assertEqual(
            d["headline"], "0 waiting on you, 0 PRs, 0 stalled, 0 breakers, 0 overnight events"
        )

    def test_slack_text_for_digest_has_no_status_text(self) -> None:
        text = alerts.format_text(alerts.build_digest(STATUS, 0))
        self.assertNotIn("initiatives working", text)


class UrlValidationTests(unittest.TestCase):
    def test_valid_url(self) -> None:
        ok = alerts.valid_url("https://hooks.slack.com/services/T/B/x", alerts.SLACK_HOSTS)
        self.assertTrue(ok)
        for bad in (
            "http://hooks.slack.com/services/x",
            "file:///etc/passwd",
            "ftp://hooks.slack.com/x",
            "https://hooks.slack.com.evil.test/x",
            "https://evilhooks.slack.com/x",
            "https://user:pw@hooks.slack.com/x",
            "https://hooks.slack.com:8443/x",
            "hooks.slack.com/x",
            "",
            None,
            42,
        ):
            self.assertFalse(alerts.valid_url(bad, alerts.SLACK_HOSTS), bad)

    def test_suffix_allowlist(self) -> None:
        sfx = alerts.HEARTBEAT_SUFFIXES
        self.assertTrue(alerts.valid_url("https://x.acct.workers.dev/p", (), sfx))
        self.assertFalse(alerts.valid_url("https://workers.dev.evil.test/p", (), sfx))
        self.assertFalse(alerts.valid_url("https://evilworkers.dev/p", (), sfx))

    def test_slack_bad_url_is_unconfigured(self) -> None:
        for url in ("http://hooks.slack.com/x", "file:///etc/passwd", "https://evil.test/x"):
            t = FakeTransport()
            self.assertFalse(alerts.SlackWebhook({"webhook_url": url}, t).send({"cause": "x"}))
            self.assertEqual(t.calls, [])
            cfg = alerts.Config({"slack": {"webhook_url": url}}, None)
            names = [c.name for c in alerts.build_channels(cfg, t)]
            self.assertNotIn("slack", names)

    def test_heartbeat_rejects_bad_hosts(self) -> None:
        for url in ("http://hc-ping.com/x", "file:///etc/passwd", "https://evil.test/x"):
            t = FakeTransport()
            self.assertFalse(alerts.Heartbeat(lambda u=url: u, t, lambda: 0.0).beat())
            self.assertEqual(t.calls, [])
            cfg = alerts.Config({"heartbeat_url": url}, None)
            self.assertIsNone(alerts.heartbeat_url_getter(lambda c=cfg: c)())

    def test_heartbeat_accepts_worker_host(self) -> None:
        t = FakeTransport()
        hb = alerts.Heartbeat(lambda: "https://beat.acct.workers.dev/x", t, lambda: 0.0)
        self.assertTrue(hb.beat())

    def test_telegram_rejects_injected_token_or_chat(self) -> None:
        t = FakeTransport()
        for creds in (
            {"bot_token": "x/../../evil?", "chat_id": "42"},
            {"bot_token": "123:TOKENTOKEN1", "chat_id": "42&x=1"},
        ):
            self.assertFalse(alerts.Telegram(creds, t).send({"cause": "x"}))
        self.assertEqual(t.calls, [])

    def test_default_transport_refuses_non_https(self) -> None:
        for url in ("http://127.0.0.1:9/x", "file:///etc/passwd", "ftp://x.test/y"):
            self.assertFalse(alerts.urllib_transport("GET", url, {}, None))

    def test_timeout_is_short(self) -> None:
        self.assertLessEqual(alerts.TRANSPORT_TIMEOUT, 3)


class FailureBackoffTests(unittest.TestCase):
    def failing(self):
        return FakeChannel("simplepush", ok=False)

    def test_backoff_5_15_60_min_then_cap(self) -> None:
        conn, sp = new_db(self), self.failing()
        # attempts at +0 (1st), +5m (2nd), +20m (3rd), +80m (4th); then capped within 6 h
        for offset, expected in ((0, 1), (299, 1), (300, 2), (300 + 899, 2), (300 + 900, 3)):
            alerts.dispatch([signal("blocked")], conn, [sp], live=True, now=DAY + offset)
            self.assertEqual(len(sp.sent), expected, offset)
        t3 = DAY + 1200
        alerts.dispatch([signal("blocked")], conn, [sp], live=True, now=t3 + 3599)
        self.assertEqual(len(sp.sent), 3)
        alerts.dispatch([signal("blocked")], conn, [sp], live=True, now=t3 + 3600)
        self.assertEqual(len(sp.sent), 4)
        alerts.dispatch([signal("blocked")], conn, [sp], live=True, now=t3 + 3600 + 3600 * 3)
        self.assertEqual(len(sp.sent), 4)  # capped at 4 attempts per 6 h

    def test_cap_expires_after_six_hours(self) -> None:
        conn, sp = new_db(self), self.failing()
        for offset in (0, 300, 1200, 4800):
            alerts.dispatch([signal("blocked")], conn, [sp], live=True, now=DAY + offset)
        self.assertEqual(len(sp.sent), 4)
        alerts.dispatch([signal("blocked")], conn, [sp], live=True, now=DAY + 4800 + 3600)
        self.assertEqual(len(sp.sent), 4)
        alerts.dispatch([signal("blocked")], conn, [sp], live=True, now=DAY + 4800 + 6 * 3600)
        self.assertEqual(len(sp.sent), 5)

    def test_both_channels_down_counts_one_attempt(self) -> None:
        conn = new_db(self)
        sp, tg = FakeChannel("simplepush", ok=False), FakeChannel("telegram", ok=False)
        alerts.dispatch([signal("blocked")], conn, [sp, tg], live=True, now=DAY)
        alerts.dispatch([signal("blocked")], conn, [sp, tg], live=True, now=DAY + 60)
        self.assertEqual((len(sp.sent), len(tg.sent)), (1, 1))

    def test_failed_rows_are_minus_one(self) -> None:
        conn, sp = new_db(self), self.failing()
        alerts.dispatch([signal("blocked")], conn, [sp], live=True, now=DAY)
        self.assertEqual(conn.execute("SELECT sent FROM alerts").fetchall(), [(-1,)])


class BudgetTests(unittest.TestCase):
    def test_send_budget_skips_remaining_without_recording(self) -> None:
        conn = new_db(self)
        clock = [0.0]

        class Slow(FakeChannel):
            def send(self, payload) -> bool:
                clock[0] += 5.0
                return super().send(payload)

        sp = Slow("simplepush")
        sigs = [signal("blocked", session_id=f"s{i}") for i in range(4)]
        out = alerts.dispatch(
            sigs, conn, [sp], live=True, now=DAY, send_budget=8.0, monotonic=lambda: clock[0]
        )
        self.assertEqual(len(sp.sent), 2)  # 5 s, 10 s: budget gone after the second
        self.assertEqual(len(out), 2)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM alerts").fetchone(), (2,))
        # next tick picks up the skipped ones
        alerts.dispatch(sigs, conn, [sp], live=True, now=DAY + 60, monotonic=lambda: 0.0)
        self.assertEqual(len(sp.sent), 4)

    def test_dry_run_ignores_budget(self) -> None:
        conn = new_db(self)
        out = alerts.dispatch(
            [signal("blocked", session_id=f"s{i}") for i in range(3)],
            conn,
            [FakeChannel("simplepush")],
            send_budget=0.0,
        )
        self.assertEqual(len(out), 3)

    def test_heartbeat_independent_of_channel_sends(self) -> None:
        t = FakeTransport()
        hb = alerts.Heartbeat(lambda: "https://hc-ping.com/abc", t, lambda: 0.0)
        conn = new_db(self)
        alerts.dispatch([signal("blocked")], conn, [FakeChannel("simplepush", ok=False)], live=True)
        self.assertTrue(hb.beat())


class MorningDigestTests(unittest.TestCase):
    def test_held_events_folded_into_digest_then_flushed(self) -> None:
        conn = new_db(self)
        chans = [FakeChannel("slack"), FakeChannel("pwa_push")]
        alerts.dispatch([signal("pr_merged"), signal("resume_done")], conn, chans, True, NIGHT)
        self.assertEqual(alerts.held_count(conn), 2)
        morning = epoch("2026-12-21T06:30:00Z")
        out = alerts.send_morning_digest(STATUS, 0, conn, chans, live=True, now=morning)
        self.assertEqual({c for c, _ in out}, {"slack", "pwa_push"})
        sent = chans[0].sent[0]
        self.assertEqual(
            sent["held"],
            [
                {"cause": "pr_merged", "session_id": SID},
                {"cause": "resume_done", "session_id": SID},
            ],
        )
        self.assertIn("2 overnight events", sent["headline"])
        self.assertEqual(alerts.held_count(conn), 0)

    def test_held_not_flushed_when_delivery_fails(self) -> None:
        conn = new_db(self)
        slack = FakeChannel("slack", ok=False)
        alerts.dispatch([signal("pr_merged")], conn, [slack], True, NIGHT)
        alerts.send_morning_digest(STATUS, 0, conn, [slack], True, epoch("2026-12-21T06:30:00Z"))
        self.assertEqual(alerts.held_count(conn), 1)

    def test_dry_run_does_not_flush(self) -> None:
        conn = new_db(self)
        chans = [FakeChannel("slack")]
        alerts.dispatch([signal("pr_merged")], conn, chans, True, NIGHT)
        alerts.send_morning_digest(STATUS, 0, conn, chans, False, epoch("2026-12-21T06:30:00Z"))
        self.assertEqual(alerts.held_count(conn), 1)

    def test_held_events_ids_only_and_capped(self) -> None:
        conn = new_db(self)
        for i in range(60):
            alerts.dispatch([signal("pr_merged", session_id=f"s{i}")], conn, [], True, NIGHT)
        self.assertEqual(len(alerts.held_events(conn)), alerts.MAX_HELD_IN_DIGEST)

    def test_held_beyond_cap_stay_held_for_next_digest(self) -> None:
        conn = new_db(self)
        slack = FakeChannel("slack")
        for i in range(60):
            alerts.dispatch([signal("pr_merged", session_id=f"s{i}")], conn, [], True, NIGHT)
        self.assertEqual(alerts.held_count(conn), 60)
        alerts.send_morning_digest(STATUS, 0, conn, [slack], True, epoch("2026-12-21T06:30:00Z"))
        sent = slack.sent[0]
        self.assertEqual(len(sent["held"]), alerts.MAX_HELD_IN_DIGEST)
        self.assertEqual(sent["held"][0], {"cause": "pr_merged", "session_id": "s0"})
        self.assertEqual(sent["held_more"], 10)
        self.assertIn("60 overnight events", sent["headline"])
        self.assertNotIn("id", sent["held"][0])
        self.assertEqual(alerts.held_count(conn), 10)  # only the 50 listed were flushed
        alerts.send_morning_digest(STATUS, 0, conn, [slack], True, epoch("2026-12-22T06:30:00Z"))
        nxt = slack.sent[1]
        self.assertEqual(nxt["held"][0], {"cause": "pr_merged", "session_id": "s50"})
        self.assertEqual((len(nxt["held"]), nxt["held_more"]), (10, 0))
        self.assertEqual(alerts.held_count(conn), 0)

    def test_flush_held_by_ids_only(self) -> None:
        conn = new_db(self)
        for i in range(3):
            alerts.dispatch([signal("pr_merged", session_id=f"s{i}")], conn, [], True, NIGHT)
        ids = [h["id"] for h in alerts.held_events(conn)]
        self.assertEqual(alerts.flush_held(conn, ids[:2]), 2)
        self.assertEqual(alerts.flush_held(conn, ids[:2]), 0)
        self.assertEqual(alerts.held_count(conn), 1)

    def test_dedupe_on_cairo_date_not_generated_at(self) -> None:
        conn = new_db(self)
        slack = FakeChannel("slack")
        for minute in (0, 1, 2):
            status = dict(STATUS, generated_at=f"2026-12-21T06:0{minute}:00Z")
            now = epoch("2026-12-21T06:00:00Z") + minute * 60
            alerts.send_morning_digest(status, 0, conn, [slack], True, now)
        self.assertEqual(len(slack.sent), 1)
        next_day = epoch("2026-12-22T06:00:00Z")
        alerts.send_morning_digest(STATUS, 0, conn, [slack], True, next_day)
        self.assertEqual(len(slack.sent), 2)

    def test_cairo_date_uses_local_day(self) -> None:
        # 22:30Z on the 21st is already the 22nd in Cairo (UTC+2).
        self.assertEqual(alerts.cairo_date(epoch("2026-12-21T22:30:00Z")), "2026-12-22")


class StubAndOwnerTests(unittest.TestCase):
    def test_pwa_stub_row_is_not_sent(self) -> None:
        conn = new_db(self)
        slack, pwa = FakeChannel("slack"), alerts.PwaPushStub()
        alerts.dispatch([signal("pr_merged")], conn, [slack, pwa], live=True, now=DAY)
        rows = dict(conn.execute("SELECT channel, sent FROM alerts").fetchall())
        self.assertEqual(rows, {"slack": 1, "pwa_push_stub": 0})
        self.assertEqual(len(pwa.sent), 1)

    def test_stub_only_digest_counts_as_failed_attempt(self) -> None:
        conn = new_db(self)
        pwa = alerts.PwaPushStub()
        out = alerts.dispatch([signal("pr_merged")], conn, [pwa], live=True, now=DAY)
        self.assertEqual(out, [])
        rows = dict(conn.execute("SELECT channel, sent FROM alerts").fetchall())
        self.assertEqual(rows, {"pwa_push_stub": 0, "none": -1})

    def test_dry_run_lists_stub_would_send(self) -> None:
        conn = new_db(self)
        out = alerts.dispatch([signal("pr_merged")], conn, [alerts.PwaPushStub()], now=DAY)
        self.assertEqual([c for c, _ in out], ["pwa_push"])

    def test_config_not_owned_by_user_refused(self) -> None:
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        p = Path(d) / "factory.toml"
        p.write_text('[simplepush]\nkey = "K"\n')
        os.chmod(p, 0o600)
        self.assertIsNone(alerts.load_config(p).reason)
        real = os.getuid
        os.getuid = lambda: real() + 1  # type: ignore[assignment]
        self.addCleanup(lambda: setattr(os, "getuid", real))
        self.assertEqual(alerts.load_config(p).reason, "unconfigured")

    def test_transport_errors_are_not_exposed(self) -> None:
        def boom(*_a):
            raise OSError("https://api.telegram.org/bot123:SECRETSECRET/sendMessage")

        ch = alerts.Telegram({"bot_token": "123:SECRETSECRET", "chat_id": "1"}, boom)
        self.assertFalse(ch.send({"cause": "x"}))


class DstTests(unittest.TestCase):
    # Egypt DST 2026: UTC+3 from Fri 24 Apr 00:00 to Thu 29 Oct 24:00; UTC+2 otherwise.
    def test_digest_due_summer_is_0500_utc(self) -> None:
        self.assertFalse(alerts.digest_due(epoch("2026-06-10T04:59:59Z"), None))
        self.assertTrue(alerts.digest_due(epoch("2026-06-10T05:00:00Z"), None))

    def test_digest_due_winter_is_0600_utc(self) -> None:
        self.assertFalse(alerts.digest_due(epoch("2026-01-10T05:59:59Z"), None))
        self.assertTrue(alerts.digest_due(epoch("2026-01-10T06:00:00Z"), None))

    def test_spring_forward_day(self) -> None:
        # 24 Apr: 08:00 local = 05:00Z (already UTC+3).
        self.assertFalse(
            alerts.digest_due(epoch("2026-04-24T04:59:59Z"), epoch("2026-04-23T06:00:00Z"))
        )
        self.assertTrue(
            alerts.digest_due(epoch("2026-04-24T05:00:00Z"), epoch("2026-04-23T06:00:00Z"))
        )
        # 23 Apr evening is still UTC+2: 21:59:59Z = 23:59:59 local.
        self.assertTrue(alerts.in_quiet_hours(epoch("2026-04-23T21:59:59Z")))
        self.assertFalse(alerts.in_quiet_hours(epoch("2026-04-24T05:00:00Z")))
        self.assertTrue(alerts.in_quiet_hours(epoch("2026-04-24T04:59:59Z")))

    def test_fall_back_day(self) -> None:
        # 30 Oct is UTC+2 again: 08:00 local = 06:00Z; the 29th was UTC+3 (05:00Z).
        last = epoch("2026-10-29T05:00:00Z")
        self.assertFalse(alerts.digest_due(epoch("2026-10-30T05:30:00Z"), last))
        self.assertTrue(alerts.digest_due(epoch("2026-10-30T06:00:00Z"), last))
        # 29 Oct 23:00 local (UTC+3) = 20:00Z starts quiet hours.
        self.assertFalse(alerts.in_quiet_hours(epoch("2026-10-29T19:59:59Z")))
        self.assertTrue(alerts.in_quiet_hours(epoch("2026-10-29T20:00:00Z")))


if __name__ == "__main__":
    unittest.main()
