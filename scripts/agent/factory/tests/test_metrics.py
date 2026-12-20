"""Fixture tests for factory.metrics. No live gh, network or session stores."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from factory import metrics as m

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def pr(
    n: int,
    title: str,
    created: str,
    merged: str,
    add: int = 10,
    dele: int = 0,
    body: str = "",
    files: list[str] | None = None,
) -> dict:
    return {
        "number": n,
        "title": title,
        "createdAt": created,
        "mergedAt": merged,
        "additions": add,
        "deletions": dele,
        "body": body,
        "files": [{"path": p} for p in (files or ["lemely/x.py"])],
    }


PRS = [
    pr(1, "feat(a): x", "2026-12-01T00:00:00Z", "2026-12-01T01:00:00Z", body="Closes #9"),
    pr(
        2,
        "fix(a): y",
        "2026-12-01T00:00:00Z",
        "2026-12-01T03:00:00Z",
        add=900,
        body="Agent: claude\nLane: p1\nIssue: #3",
    ),
    pr(
        3,
        "fix: z",
        "2026-12-02T00:00:00Z",
        "2026-12-02T02:00:00Z",
        add=5000,
        files=["corpus/a.json"],
    ),
    pr(4, 'Revert "feat(a): x"', "2026-12-03T00:00:00Z", "2026-12-03T01:00:00Z", body="fixes #4"),
]

RUNS = [
    {
        "headSha": "a",
        "createdAt": "2026-12-01T00:00:00Z",
        "updatedAt": "2026-12-01T00:20:00Z",
        "event": "pull_request",
    },
    {
        "headSha": "a",
        "createdAt": "2026-12-01T00:01:00Z",
        "updatedAt": "2026-12-01T00:30:00Z",
        "event": "pull_request",
    },
    {
        "headSha": "b",
        "createdAt": "2026-12-01T01:00:00Z",
        "updatedAt": "2026-12-01T01:10:00Z",
        "event": "pull_request",
    },
    {
        "headSha": "c",
        "createdAt": "2026-12-01T01:00:00Z",
        "updatedAt": "2026-12-01T05:00:00Z",
        "event": "push",
    },
]


class Pure(unittest.TestCase):
    def test_percentile(self) -> None:
        self.assertEqual(m.percentile([1, 2, 3, 4], 50), 2.5)
        self.assertEqual(m.percentile([5], 90), 5)
        self.assertIsNone(m.percentile([], 50))

    def test_lead_time_hours(self) -> None:
        out = m.lead_time(PRS)
        self.assertEqual(out["n"], 4)
        self.assertEqual(out["median_h"], 1.5)

    def test_fix_and_revert_share(self) -> None:
        self.assertEqual(m.title_share(PRS, m.FIX_RE), 0.5)
        self.assertEqual(m.title_share(PRS, m.REVERT_RE), 0.25)

    def test_size_compliance_excludes_data(self) -> None:
        out = m.size_compliance(PRS)
        # #2 oversize code; #3 oversize but corpus-only (data, excluded); #1,#4 small
        self.assertEqual(out["code_prs"], 3)
        self.assertEqual(out["over_limit"], 1)
        self.assertAlmostEqual(out["over_share"], 1 / 3)

    def test_traceability_and_trailers(self) -> None:
        self.assertEqual(m.traceability(PRS)["closes_share"], 0.5)
        t = m.traceability(PRS)
        self.assertEqual(t["trailer_share"], 0.25)
        blank = [
            pr(
                9,
                "x",
                "2026-12-01T00:00:00Z",
                "2026-12-01T01:00:00Z",
                body="Agent:\nLane:\nIssue:\n",
            )
        ]
        self.assertEqual(m.traceability(blank)["trailer_share"], 0.0)

    def test_ci_wall_clock_groups_by_sha_pr_runs_only(self) -> None:
        out = m.ci_wall_clock(RUNS)
        self.assertEqual(out["n"], 2)
        self.assertEqual(out["median_min"], 20.0)  # sha a 30 min, sha b 10 min

    def test_nudges(self) -> None:
        prompts = [
            "continue",
            "Try again",
            "resume",
            "status?",
            "please refactor the whole thing now",
            "ok",
        ]
        self.assertEqual(m.count_nudges(prompts), 4)

    def test_owner_turns_per_pr(self) -> None:
        self.assertEqual(m.owner_turns_per_pr(8, 4), 2.0)
        self.assertIsNone(m.owner_turns_per_pr(8, 0))

    def test_empty_inputs_do_not_crash(self) -> None:
        self.assertIsNone(m.lead_time([])["median_h"])
        self.assertIsNone(m.title_share([], m.FIX_RE))
        self.assertIsNone(m.size_compliance([])["over_share"])
        self.assertIsNone(m.ci_wall_clock([])["median_min"])


class Report(unittest.TestCase):
    def build(self) -> dict:
        return m.build_report(PRS, RUNS, {"claude": ["continue", "do the thing please"]}, T0, T0)

    def test_groups_present_and_no_text_leak(self) -> None:
        r = self.build()
        self.assertEqual(set(r["groups"]), {"speed", "quality", "owner_burden"})
        self.assertNotIn("do the thing", json.dumps(r))

    def test_markdown_has_all_three_groups(self) -> None:
        md = m.render_md(self.build())
        for h in ("Speed", "Quality", "Owner burden"):
            self.assertIn(h, md)


class Sessions(unittest.TestCase):
    def test_load_prompts_imports_session_mining_on_empty_home(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            out = m.load_prompts(T0, Path(d))
        self.assertEqual(set(out), {"claude", "codex", "opencode", "antigravity"})
        self.assertTrue(all(v == [] for v in out.values()))


class Cli(unittest.TestCase):
    def test_run_writes_files_and_row_only_if_table_exists(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "prs.json").write_text(json.dumps(PRS))
            (d / "runs.json").write_text(json.dumps(RUNS))
            db = d / "factory.db"
            con = sqlite3.connect(db)
            con.close()
            argv = [
                "--prs-json",
                str(d / "prs.json"),
                "--runs-json",
                str(d / "runs.json"),
                "--no-sessions",
                "--days",
                "3650",
                "--out-dir",
                str(d / "out"),
                "--db",
                str(db),
            ]
            self.assertEqual(m.main(argv), 0)
            files = sorted(p.suffix for p in (d / "out").iterdir())
            self.assertEqual(files, [".json", ".md"])
            js = next((d / "out").glob("*.json"))
            self.assertEqual(json.loads(js.read_text())["merged_prs"], 4)
            con = sqlite3.connect(db)
            tables = con.execute("select name from sqlite_master").fetchall()
            self.assertEqual(tables, [])  # table absent: must not be created
            con.execute(
                "create table metrics_runs(id integer primary key, ts int, name text,"
                " window_from int, window_to int, out_path text)"
            )
            con.commit()
            con.close()
            self.assertEqual(m.main(argv), 0)
            con = sqlite3.connect(db)
            self.addCleanup(con.close)
            self.assertEqual(con.execute("select count(*) from metrics_runs").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
