# ruff: noqa: ANN201
"""Installer: renders, validates against the documented sidecar.json schema, idempotent."""

import importlib.machinery
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

SIDECAR_ROOT = Path(__file__).resolve().parents[1]
_loader = importlib.machinery.SourceFileLoader("sidecar_install", str(SIDECAR_ROOT / "install"))
_spec = importlib.util.spec_from_loader("sidecar_install", _loader)
install = importlib.util.module_from_spec(_spec)
_loader.exec_module(install)


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.dest = self.home / ".gemini/config/sidecars/lemely-recovery"

    def run_install(self, *extra: str):
        return install.main(["--home", str(self.home), "--dest", str(self.dest), *extra])

    def test_template_validates_after_render(self):
        config = install.render(self.home, self.dest)
        self.assertEqual(install.validate(config, self.home), [])
        self.assertEqual(config["restart_policy"], "always")
        self.assertEqual(config["sandbox"]["allowed_http_hosts"], ["127.0.0.1:3425"])
        self.assertEqual(config["command"], "python3")
        self.assertEqual(config["args"], [str(self.dest / "sidecar.py")])
        ro = config["sandbox"]["read_only_paths"]
        self.assertIn(str(self.home / ".gemini/antigravity/conversation_summaries.db"), ro)
        self.assertIn(str(self.home / ".gemini/antigravity/presence"), ro)
        self.assertIn(str(self.home / ".local/state/lemely/recovery/spool"), ro)
        self.assertIn(str(self.home / ".gemini/antigravity/bin/agentapi"), ro)
        self.assertIn(str(self.dest), ro)

    def test_repo_template_has_no_user_paths(self):
        text = (SIDECAR_ROOT / "lemely-recovery/sidecar.json").read_text()
        self.assertNotIn("/home/", text)
        self.assertIn("@HOME@", text)

    def test_validate_rejects_schema_errors(self):
        good = install.render(self.home, self.dest)
        cases = {
            "unknown key": {**good, "schedule": "x"},
            "both command and builtin": {**good, "builtin": "schedule"},
            "neither": {k: v for k, v in good.items() if k != "command"},
            "bad policy": {**good, "restart_policy": "SIDECAR_RESTART_POLICY_ALWAYS"},
            "args not strings": {**good, "args": [1]},
            "env not strings": {**good, "env": {"A": 1}},
            "relative path": {**good, "sandbox": {**good["sandbox"], "read_only_paths": ["x"]}},
            "whole home": {
                **good,
                "sandbox": {**good["sandbox"], "read_only_paths": [str(self.home)]},
            },
            "app data dir": {
                **good,
                "sandbox": {
                    **good["sandbox"],
                    "read_only_paths": [str(self.home / ".gemini/antigravity")],
                },
            },
            "extra host": {
                **good,
                "sandbox": {**good["sandbox"], "allowed_http_hosts": ["127.0.0.1:3425", "x"]},
            },
            "sandbox key": {**good, "sandbox": {**good["sandbox"], "net": True}},
            "unrendered": {**good, "args": ["@SIDECAR_DIR@/sidecar.py"]},
        }
        for name, config in cases.items():
            with self.subTest(name):
                self.assertNotEqual(install.validate(config, self.home), [])

    def test_install_copies_and_is_idempotent(self):
        self.assertEqual(self.run_install(), 0)
        files = sorted(p.name for p in self.dest.iterdir())
        self.assertEqual(files, ["sidecar.json", "sidecar.py"])
        self.assertEqual(self.dest.stat().st_mode & 0o777, 0o700)
        first = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.dest.iterdir()}
        self.assertEqual(self.run_install(), 0)
        second = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.dest.iterdir()}
        self.assertEqual(first, second)
        config = json.loads((self.dest / "sidecar.json").read_text())
        self.assertEqual(install.validate(config, self.home), [])
        self.assertFalse((self.dest / "sidecar.py").is_symlink())

    def test_install_updates_changed_copy(self):
        self.run_install()
        (self.dest / "sidecar.py").write_text("stale")
        self.run_install()
        src = (SIDECAR_ROOT / "lemely-recovery/sidecar.py").read_bytes()
        self.assertEqual((self.dest / "sidecar.py").read_bytes(), src)

    def test_install_never_enables(self):
        self.run_install()
        config_json = self.home / ".gemini/config/config.json"
        self.assertFalse(config_json.exists())

    def test_check_mode_writes_nothing(self):
        self.assertEqual(self.run_install("--check"), 0)
        self.assertFalse(self.dest.exists())


if __name__ == "__main__":
    unittest.main()
