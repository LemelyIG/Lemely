"""Tests for the factory status renderers (P1.8). The model comes from a fixture."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from factory import status

FIXTURE = Path(__file__).parent / "fixtures" / "status_mock.json"


class RenderBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)


class RenderTests(RenderBase):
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

    def test_empty_model_renders(self) -> None:
        m = json.loads(FIXTURE.read_text())
        m.update(initiatives=[], agents=[], waiting_on_you=[], feed=[], prs=[])
        m["health"].update(quota=[], stalled_lanes=0)
        self.assertIn("Nothing.", status.render_md(m))
        self.assertIn('id="status-data"', status.render_html(m))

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
