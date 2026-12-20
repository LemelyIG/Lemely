"""Tests for factory status (P1.8). No network: gh, magpie, the db and STATE.md are fixtures."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from factory import status

FIXTURE = Path(__file__).parent / "fixtures" / "status_mock.json"
NOW = 1_797_700_000  # 2026-12-19 ~16:26Z
STATE_MD = """# Initiative state: Demo factory (notes)

Last updated: today  |  Phase: Phase 1 (build)  |  Lead: someone

## Lanes

| Lane | Worktree | Branch | PR | CI | Owner | Last progress |
| --- | --- | --- | --- | --- | --- | --- |
| P0.2 guardrails | — | — | #575 merged abc | green | owner | done |
| P1.1 core | .claude/worktrees/p1-1-core | factory/p1-1-core | #580 | green | subagent | 00:12 |
| P1.2 adapters | .claude/worktrees/p1-2 | factory/p1-2 | — | — | subagent | 00:12 started |
| P1.9 admit | — | — | — | — | — | — |

## Next step

- Merge #580 then start adapters
"""


def make_db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.executescript(
        """CREATE TABLE sessions(session_id,agent,root_session_id,cwd,initiative,state,last_cause,
          last_progress_at,progress_sig,due_at,updated_at);
        CREATE TABLE events(id INTEGER PRIMARY KEY,agent,session_id,kind,ts,excerpt,
          hook_version,spool_file);
        CREATE TABLE resumes(id INTEGER PRIMARY KEY,agent,session_id,cause,template,due_at,
          started_at,result,detail);
        CREATE TABLE breaker(agent,session_id,noprogress_turns,tripped_at,reset_at);
        CREATE TABLE decisions_shadow(id INTEGER PRIMARY KEY,ts,module,record);"""
    )
    rows = [
        (
            "aaaa1111",
            "claude",
            None,
            "/h/wt/p1-1-core",
            "demo",
            "live",
            None,
            NOW - 30,
            "x",
            None,
            NOW - 30,
        ),
        (
            "bbbb2222",
            "codex",
            None,
            "/h/wt/p1-2",
            "demo",
            "live",
            None,
            NOW - 3600,
            "x",
            None,
            NOW - 3600,
        ),
        (
            "cccc3333",
            "agy",
            None,
            "/h/wt/none",
            "demo",
            "blocked",
            "quota",
            NOW - 100,
            "x",
            None,
            NOW - 100,
        ),
        (
            "dddd4444",
            "opencode",
            None,
            "/h/wt/none",
            "demo",
            "user_stopped",
            None,
            NOW - 100,
            "x",
            None,
            NOW - 100,
        ),
    ]
    con.executemany("INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.execute(
        "INSERT INTO events(agent,session_id,kind,ts,excerpt) "
        "VALUES('agy','cccc3333','agy.stop_error',?,'secret excerpt me@x.com')",
        (NOW - 90,),
    )
    con.executemany(
        "INSERT INTO resumes(agent,session_id,cause,started_at,result) "
        "VALUES('claude','aaaa1111','quota',?,?)",
        [(NOW - 60, "ok"), (NOW - 50, "dry_run")],
    )
    con.execute("INSERT INTO breaker VALUES('agy','cccc3333',2,?,NULL)", (NOW - 80,))
    con.execute(
        "INSERT INTO decisions_shadow(ts,module,record) VALUES(?, 'resume', '{}')", (NOW - 5,)
    )
    con.commit()
    con.close()


def gh_fixture() -> list[dict]:
    ok = [{"conclusion": "SUCCESS", "status": "COMPLETED"}]
    return [
        {
            "number": 580,
            "headRefName": "factory/p1-1-core",
            "isDraft": True,
            "state": "OPEN",
            "mergedAt": None,
            "url": "https://github.com/o/r/pull/580",
            "statusCheckRollup": ok,
            "files": [{"path": ".github/workflows/ci.yml"}],
        },
        {
            "number": 575,
            "headRefName": "x",
            "isDraft": False,
            "state": "MERGED",
            "mergedAt": "2026-12-19T19:26:09Z",
            "url": "u",
            "statusCheckRollup": ok,
            "files": [],
        },
        {
            "number": 9,
            "headRefName": "gone",
            "isDraft": False,
            "state": "CLOSED",
            "mergedAt": None,
            "url": "u",
            "statusCheckRollup": [],
            "files": [],
        },
    ]


QUOTA = [
    {
        "provider": "claude",
        "user": "someone@example.com",
        "windows": [
            {"name": "5 hours", "remaining": 0, "resetsAt": "2026-12-20T03:10:00+02:00"},
            {"name": "7 days", "remaining": 82},
        ],
    },
    {
        "provider": "claude",
        "user": "other@example.com",
        "windows": [{"name": "5 hours", "remaining": 40}],
    },
    {
        "provider": "codex",
        "windows": [{"name": "5 hours", "remaining": 100, "resetsAt": "2026-12-20T05:09:23+02:00"}],
    },
    {"provider": "anthropic", "kind": "balance", "windows": []},
]


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "repo/.superpowers/sdd/demo").mkdir(parents=True)
        (self.tmp / "repo/.superpowers/sdd/demo/STATE.md").write_text(STATE_MD, encoding="utf-8")
        self.db = self.tmp / "factory.db"
        make_db(self.db)

    def sources(self, **kw: object) -> status.Sources:
        base = {
            "repo": self.tmp / "repo",
            "db": self.db,
            "gh_prs": gh_fixture,
            "quotas": lambda: QUOTA,
            "now": NOW,
        }
        base.update(kw)
        return status.Sources(**base)


class ModelTests(Base):
    def test_state_table_becomes_lanes_and_columns(self) -> None:
        st = status.parse_state(STATE_MD, "demo")
        lanes = [status.lane_from_row(r) for r in st["rows"]]
        self.assertEqual([lane["id"] for lane in lanes], ["P0.2", "P1.1", "P1.2", "P1.9"])
        self.assertEqual(
            [lane["column"] for lane in lanes], ["done", "review", "working", "queued"]
        )
        self.assertEqual(st["next"], "Merge #580 then start adapters")
        self.assertEqual(st["name"], "Demo factory")

    def test_build_model_agents_waiting_and_health(self) -> None:
        m = status.build_model(self.sources())
        by = {a["session_id"]: a for a in m["agents"]}
        self.assertEqual(by["aaaa1111"]["lane"], "P1.1")
        self.assertEqual(by["aaaa1111"]["light"], "ok")
        self.assertEqual(by["bbbb2222"]["light"], "warn")  # live but silent for an hour
        self.assertEqual(by["cccc3333"]["light"], "fail")
        self.assertEqual(by["dddd4444"]["now"], "Stopped by you")
        titles = [w["title"] for w in m["waiting_on_you"]]
        self.assertIn("Merge PR #580 (R3)", titles)  # R3 PR with green CI waits on the owner
        lane = next(
            lane
            for p in m["initiatives"][0]["phases"]
            for lane in p["lanes"]
            if lane["id"] == "P1.1"
        )
        self.assertEqual(
            (lane["column"], lane["ci"], lane["agent_ref"]), ("waiting", "green", "claude:aaaa1111")
        )
        h = m["health"]
        self.assertEqual((h["breakers_tripped"], h["resumes_24h"], h["stalled_lanes"]), (1, 1, 2))
        self.assertTrue(h["daemon"]["dry_run"])
        self.assertEqual(h["daemon"]["last_tick"], status.iso(NOW - 5))
        self.assertEqual(
            {p["number"]: (p["state"], p["risk"]) for p in m["prs"]},
            {580: ("draft", "R3"), 575: ("merged", "R1")},
        )
        self.assertIn("1 of 4 lanes merged", m["initiatives"][0]["headline"])
        self.assertEqual(m["headline"], "1 initiative working, 2 waiting on you")

    def test_no_emails_excerpts_or_account_names_leak(self) -> None:
        blob = json.dumps(status.build_model(self.sources())) + status.render_md(
            status.build_model(self.sources())
        )
        for secret in ("example.com", "secret excerpt", "someone", "@"):
            self.assertNotIn(secret, blob)

    def test_bindings_resolve_children_and_reject_bad_files(self) -> None:
        base = self.tmp / "repo/.superpowers/sdd/.bindings"
        (base / "agy").mkdir(parents=True)
        (base / ".agy-children").mkdir()
        (base / "agy/root1").write_text("demo\n")
        (base / ".agy-children/child1").write_text("root1\n")
        (base / "agy/evil").write_text("../../etc/passwd")
        repo = self.tmp / "repo"
        self.assertEqual(status.bound_initiative(repo, "agy", "root1"), "demo")
        self.assertEqual(status.bound_initiative(repo, "agy", "child1"), "demo")
        self.assertIsNone(status.bound_initiative(repo, "agy", "evil"))
        self.assertIsNone(status.bound_initiative(repo, "claude", "root1"))

    def test_duplicate_lane_names_get_unique_ids(self) -> None:
        text = "| Lane | PR |\n|---|---|\n| wf | - |\n| wf | - |\n"
        (self.tmp / "repo/.superpowers/sdd/demo/STATE.md").write_text(text, encoding="utf-8")
        m = status.build_model(self.sources(db=None))
        ids = [ln["id"] for p in m["initiatives"][0]["phases"] for ln in p["lanes"]]
        self.assertEqual(ids, ["wf", "wf-2"])
        self.assertEqual(m["initiatives"][0]["headline"], "0 of 2 lanes merged")

    def test_quota_groups_only(self) -> None:
        q = status.shape_quota(QUOTA)
        self.assertEqual([g["group"] for g in q], ["claude", "codex"])
        self.assertEqual((q[0]["resting"], q[0]["left_pct"]), (False, 40))
        self.assertEqual(q[1]["resets_at"], "2026-12-20T03:09:23Z")

    def test_agy_summaries_use_ids_and_run_state_only(self) -> None:
        agy = self.tmp / "agy.db"
        con = sqlite3.connect(agy)
        con.execute(
            "CREATE TABLE conversation_summaries(conversation_id,title,preview,status,"
            "killed,not_fully_idle,last_modified_time,workspace_uris)"
        )
        stamp = status.iso(NOW - 60).replace("Z", ".123456789+00:00")
        con.execute(
            "INSERT INTO conversation_summaries VALUES('eeee5555','SECRET TITLE','SECRET PREVIEW',"
            "'CASCADE_RUN_STATUS_RUNNING',0,1,?, '[\"file:///h/wt/p1-2\"]')",
            (stamp,),
        )
        con.execute(
            "INSERT INTO conversation_summaries VALUES('ffff6666','t','p',"
            "'CASCADE_RUN_STATUS_IDLE',1,0,?, '[]')",
            (stamp,),
        )
        con.commit()
        con.close()
        m = status.build_model(self.sources(agy_db=agy, db=None))
        self.assertEqual(
            [(a["ref"], a["lane"], a["light"]) for a in m["agents"]],
            [("agy:eeee5555", "P1.2", "ok")],
        )
        self.assertNotIn("SECRET", json.dumps(m))

    def test_missing_sources_degrade_to_a_valid_empty_model(self) -> None:
        m = status.build_model(status.Sources(repo=self.tmp / "nowhere", now=NOW))
        self.assertEqual(
            (m["v"], m["initiatives"], m["agents"], m["waiting_on_you"], m["prs"]),
            (1, [], [], [], []),
        )
        self.assertEqual(m["headline"], "0 initiatives working, 0 waiting on you")
        self.assertIn("Nothing.", status.render_md(m))

    def test_broken_db_is_ignored(self) -> None:
        bad = self.tmp / "bad.db"
        bad.write_bytes(b"not a database")
        m = status.build_model(self.sources(db=bad))
        self.assertEqual(m["agents"], [])

    def test_clean_strips_emails_controls_and_caps(self) -> None:
        self.assertEqual(status.clean("a\x00b me@x.io c"), "a b c")
        self.assertEqual(len(status.clean("x" * 200)), 80)

    def test_pr_helpers(self) -> None:
        self.assertEqual(status.pr_ci([{"conclusion": "FAILURE"}]), "red")
        self.assertEqual(
            status.pr_ci([{"conclusion": "SUCCESS"}, {"status": "QUEUED", "conclusion": ""}]),
            "running",
        )
        self.assertEqual(status.pr_ci([]), "none")
        self.assertEqual(status.pr_risk([{"path": "docs/a.md"}]), "R0")
        self.assertEqual(status.pr_risk([{"path": "lemely/x.py"}]), "R2")
        self.assertEqual(status.pr_risk([{"path": "AGENTS.md"}]), "R3")


class RenderTests(Base):
    def test_files_are_atomic_0600_in_a_0700_dir(self) -> None:
        out = self.tmp / "out"
        files = status.write_all(json.loads(FIXTURE.read_text()), out)
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o700)
        for path in files.values():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(
            sorted(p.name for p in out.iterdir()), ["status.html", "status.json", "status.md"]
        )

    def test_md_answers_progress(self) -> None:
        md = status.render_md(json.loads(FIXTURE.read_text()))
        for needle in (
            "# Factory status: 2 initiatives working, 2 waiting on you",
            "Merge #575?",
            "| guard | Guardrail files | waiting | #575 |",
            "## Health",
        ):
            self.assertIn(needle, md)

    def test_html_embeds_model_safely(self) -> None:
        m = json.loads(FIXTURE.read_text())
        m["feed"][0]["text"] = "</script><script>alert(1)</script>"
        page = status.render_html(m)
        self.assertNotIn("</script><script>alert", page)
        self.assertEqual(page.count("</script>"), 2)
        start = page.index('id="status-data">') + len('id="status-data">')
        self.assertEqual(
            json.loads(page[start : page.index("</script>", start)])["feed"][0]["text"],
            m["feed"][0]["text"],
        )
        self.assertTrue(all(k not in page for k in ("__CSS__", "__JS__", "__DATA__")))

    def test_harness_menu_is_plain_buttons_and_focus_is_restored(self) -> None:
        js = (status.TEMPLATES / "live_view.js").read_text()
        self.assertNotIn("listbox", js.replace('aria-haspopup="true"', ""))
        self.assertIn("refocus = 'dd'", js)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_script_parses(self) -> None:
        r = subprocess.run(
            ["node", "--check", str(status.TEMPLATES / "live_view.js")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_main_from_json_and_kill_switch(self) -> None:
        out = self.tmp / "o"
        self.assertEqual(
            status.main(["--from-json", str(FIXTURE), "--out", str(out), "--format", "md"]), 0
        )
        self.assertTrue((out / "status.md").exists())
        stop = self.tmp / "state"
        stop.mkdir()
        (stop / "STOP").touch()
        old = status.STATE_HOME
        status.STATE_HOME = stop
        try:
            self.assertEqual(status.main(["--from-json", str(FIXTURE), "--out", str(stop)]), 0)
        finally:
            status.STATE_HOME = old
        self.assertFalse((stop / "status.json").exists())


if __name__ == "__main__":
    os.environ.setdefault("TZ", "UTC")
    unittest.main()
