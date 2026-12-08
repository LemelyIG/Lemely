"""Spec 2026-10-19 §2: each script's cost is compared with paper_cost_target_usd."""

from __future__ import annotations

import ast
import contextvars
import inspect
import tempfile
import textwrap
import threading
import unittest
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

from pydantic import BaseModel
from structlog.testing import capture_logs

from lemely.io import gemini
from lemely.io.gemini import GeminiClient, _reset_process_counters, script_cost_scope
from lemely.web.routers import student, teacher
from tests.gemini_fakes import fake_genai_client, make_settings, mock_response


class _Reply(BaseModel):
    value: str


class ScopeTests(unittest.TestCase):
    def setUp(self) -> None:
        _reset_process_counters()
        today = patch("lemely.io.gemini._today", lambda: date(2026, 10, 19))
        today.start()
        self.addCleanup(today.stop)
        settings = make_settings(tempfile.mkdtemp())
        self.settings = settings.model_copy(
            update={"gemini": settings.gemini.model_copy(update={"paper_cost_target_usd": 0.001})}
        )
        genai = fake_genai_client()
        genai.models.generate_content.side_effect = [
            mock_response('{"value": "a"}', prompt=10_000, candidates=1_000),
            mock_response('{"value": "b"}', prompt=10_000, candidates=1_000),
        ]
        self.genai = genai
        self.client = GeminiClient(self.settings, _genai_client=genai, ledger=None)

    def _call(self, tag: str, extra: str) -> None:
        self.client.generate_structured(
            system_prompt="s",
            user_prompt=extra,
            response_schema=_Reply,
            prompt_version="v1",
            model="gemini-3.8-flash",
            task_tag=tag,
        )

    def test_over_target_logs_the_split_by_tag(self) -> None:
        with (
            capture_logs() as logs,
            script_cost_scope(self.settings, script_key="upload:7") as costs,
        ):
            self._call("extraction", "x")
            self._call("correction", "y")
        self.assertEqual(sorted(costs), ["correction", "extraction"])
        (line,) = [e for e in logs if e["event"] == "script_over_cost_target"]
        self.assertEqual(line["script_key"], "upload:7")
        self.assertEqual(sorted(line["by_tag"]), ["correction", "extraction"])
        self.assertAlmostEqual(line["total_usd"], round(sum(costs.values()), 6), places=6)
        self.assertEqual(line["log_level"], "warning")

    def test_under_target_logs_nothing(self) -> None:
        settings = self.settings.model_copy(
            update={
                "gemini": self.settings.gemini.model_copy(update={"paper_cost_target_usd": 100.0})
            }
        )
        with capture_logs() as logs, script_cost_scope(settings, script_key="k"):
            self._call("correction", "y")
        self.assertNotIn("script_over_cost_target", [e["event"] for e in logs])

    def test_calls_in_copied_context_threads_count(self) -> None:
        with script_cost_scope(self.settings, script_key="k") as costs:
            ctx = contextvars.copy_context()
            worker = threading.Thread(target=ctx.run, args=(self._call, "binding_second_read", "z"))
            worker.start()
            worker.join()
        self.assertIn("binding_second_read", costs)

    def test_no_scope_no_accumulation(self) -> None:
        with capture_logs() as logs:
            self._call("correction", "y")
        self.assertNotIn("script_over_cost_target", [e["event"] for e in logs])
        self.assertIsNone(gemini._script_cost.get())

    def test_bare_thread_without_copied_context_does_not_count(self) -> None:
        with script_cost_scope(self.settings, script_key="k") as costs:
            worker = threading.Thread(target=self._call, args=("binding_second_read", "z"))
            worker.start()
            worker.join()
        self.assertEqual(costs, {})

    def _gemini_lines(self, logs: Sequence[Mapping[str, object]]) -> list[Mapping[str, object]]:
        return [e for e in logs if e["event"] == "gemini_call"]

    def test_gemini_call_line_carries_the_script_key(self) -> None:
        with capture_logs() as logs, script_cost_scope(self.settings, script_key="upload:7"):
            self._call("extraction", "x")
        (line,) = self._gemini_lines(logs)
        self.assertEqual(line["script_key"], "upload:7")

    def test_gemini_call_line_outside_a_scope_has_no_key(self) -> None:
        with capture_logs() as logs:
            self._call("extraction", "x")
        (line,) = self._gemini_lines(logs)
        self.assertIsNone(line["script_key"])

    def test_script_key_is_restored_after_a_nested_scope_and_cleared_after_exit(self) -> None:
        self.genai.models.generate_content.side_effect = [
            mock_response(f'{{"value": "{n}"}}', prompt=10_000, candidates=1_000) for n in "abc"
        ]
        with capture_logs() as logs:
            with script_cost_scope(self.settings, script_key="outer"):
                self._call("extraction", "a")
                with script_cost_scope(self.settings, script_key="inner"):
                    self._call("extraction", "b")
                self._call("extraction", "c")
            self.assertIsNone(gemini._script_key.get())
        keys = [e["script_key"] for e in self._gemini_lines(logs)]
        self.assertEqual(keys, ["outer", "inner", "outer"])

    def test_script_key_is_cleared_when_the_scope_body_raises(self) -> None:
        with self.assertRaises(RuntimeError), script_cost_scope(self.settings, script_key="k"):
            raise RuntimeError("boom")
        self.assertIsNone(gemini._script_key.get())

    def test_script_key_reaches_copied_context_threads(self) -> None:
        with capture_logs() as logs, script_cost_scope(self.settings, script_key="k"):
            ctx = contextvars.copy_context()
            worker = threading.Thread(target=ctx.run, args=(self._call, "binding_second_read", "z"))
            worker.start()
            worker.join()
        (line,) = self._gemini_lines(logs)
        self.assertEqual(line["script_key"], "k")


def _call_lines(source: str, name: str) -> list[int]:
    tree = ast.parse(textwrap.dedent(source))
    return sorted(
        n.lineno
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and (getattr(n.func, "id", None) == name or getattr(n.func, "attr", None) == name)
    )


def _scope_with(source: str) -> ast.With:
    tree = ast.parse(textwrap.dedent(source))
    (node,) = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.With)
        and any(
            isinstance(i.context_expr, ast.Call)
            and getattr(i.context_expr.func, "id", None) == "script_cost_scope"
            for i in n.items
        )
    ]
    return node


class WiringTests(unittest.TestCase):
    def test_scope_precedes_every_paid_call_and_wraps_grading(self) -> None:
        routes = (student.student_correct, teacher._run_grading_job)
        for route in routes:
            with self.subTest(route=route.__name__):
                scope = _scope_with(inspect.getsource(route))
                end = scope.end_lineno
                assert end is not None
                for name in ("ScanMetadataExtractor", "resolve_mark_scheme", "grade_paper"):
                    (line,) = _call_lines(inspect.getsource(route), name)
                    self.assertTrue(scope.lineno < line <= end, f"{name} outside the scope")


def _function(path: str, name: str) -> ast.AST:
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    (node,) = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name]
    return node


def _inside_scope(node: ast.AST, call: str) -> list[bool]:
    """For every call to *call* under *node*: whether a `with script_cost_scope(...)` holds it."""
    scopes = [
        w
        for w in ast.walk(node)
        if isinstance(w, ast.With)
        and any(
            isinstance(i.context_expr, ast.Call)
            and getattr(i.context_expr.func, "id", None) == "script_cost_scope"
            for i in w.items
        )
    ]
    calls = [
        n
        for n in ast.walk(node)
        if isinstance(n, ast.Call)
        and (getattr(n.func, "id", None) == call or getattr(n.func, "attr", None) == call)
    ]
    return [any(s.lineno < c.lineno <= (s.end_lineno or 0) for s in scopes) for c in calls]


class CliAndBatchWiringTests(unittest.TestCase):
    def test_cli_and_gradio_paid_calls_are_inside_a_scope(self) -> None:
        cases = [
            ("lemely/app/cli.py", "correct_paper_cmd", "hybrid_correct_paper"),
            ("lemely/app/cli.py", "extract_answers_cmd", "extractor"),
            ("lemely/app/cli.py", "extract_answers_cmd", "ScanMetadataExtractor"),
        ]
        for path, fn, call in cases:
            with self.subTest(fn=fn, call=call):
                inside = _inside_scope(_function(path, fn), call)
                self.assertTrue(inside, f"{call} not found in {fn}")
                self.assertTrue(all(inside), f"{call} outside script_cost_scope in {fn}")
        tree = ast.parse(Path("lemely/app/gradio_app.py").read_text(encoding="utf-8"))
        inside = _inside_scope(tree, "extractor")
        self.assertTrue(inside and all(inside), "gradio extraction outside script_cost_scope")
        inside = _inside_scope(tree, "hybrid_correct_paper")
        self.assertTrue(inside and all(inside), "gradio correction outside script_cost_scope")


class ScopeNeverRaisesTests(unittest.TestCase):
    def test_mock_settings_do_not_raise(self) -> None:
        with script_cost_scope(MagicMock(), script_key="t") as costs:
            costs["x"] = 1.0

    def test_exception_inside_scope_propagates_unchanged(self) -> None:
        with (
            self.assertRaises(ValueError),
            script_cost_scope(MagicMock(), script_key="t") as costs,
        ):
            costs["x"] = 1.0
            raise ValueError("the real error")
