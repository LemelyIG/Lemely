import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from lemely.app.cli import main

REAL_MARK_SCHEME = Path("Sources/Physics/MarkingSchemes/0625_m20_ms_12.json")


def real_mcq_mark_scheme_text() -> str:
    return REAL_MARK_SCHEME.read_text(encoding="utf-8")


def run_cli(*args):
    stream = StringIO()
    with redirect_stdout(stream):
        exit_code = main(["--json", *args])
    return exit_code, json.loads(stream.getvalue())


class CliTests(unittest.TestCase):
    def test_estimate_cost_reports_cached_and_uncached_mark_schemes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "0625_m20_ms_12.pdf").write_bytes(b"%PDF-1.4")
            (root / "0625_m20_ms_12.json").write_text(real_mcq_mark_scheme_text(), "utf-8")
            (root / "0625_s20_ms_31.pdf").write_bytes(b"%PDF-1.4")

            exit_code, payload = run_cli("estimate-cost", str(root))

        self.assertEqual(exit_code, 0)
        self.assertEqual(payload["mark_scheme_pdfs"], 2)
        self.assertEqual(payload["cached_json"], 1)
        self.assertEqual(payload["needs_parsing"], 1)

    def test_parse_mark_schemes_skips_existing_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "0625_m20_ms_12.pdf").write_bytes(b"%PDF-1.4")
            (root / "0625_m20_ms_12.json").write_text(real_mcq_mark_scheme_text(), "utf-8")

            exit_code, payload = run_cli("parse-mark-schemes", str(root))

        self.assertEqual(exit_code, 0)
        self.assertEqual(payload["skipped"], 1)
        self.assertEqual(payload["items"][0]["status"], "skipped_existing")

    def test_correct_paper_outputs_accuracy_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scheme_path = root / "0625_m20_ms_12.json"
            scheme_path.write_text(real_mcq_mark_scheme_text(), "utf-8")

            exit_code, payload = run_cli(
                "correct-paper",
                "--mark-scheme",
                str(scheme_path),
                "--answers",
                "1 A\n2 B",
            )

        self.assertEqual(exit_code, 0)
        self.assertEqual(payload["correction"]["awarded_marks"], 2)
        self.assertEqual(payload["grade_prediction"]["grade"], "U")
        self.assertGreaterEqual(len(payload["weaknesses"]["weak_areas"]), 1)

    def test_predict_grade_detect_weaknesses_and_generate_quiz_use_json_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scheme_path = root / "0625_m20_ms_12.json"
            scheme_path.write_text(real_mcq_mark_scheme_text(), "utf-8")
            _, report = run_cli(
                "correct-paper",
                "--mark-scheme",
                str(scheme_path),
                "--answers",
                "1 B\n2 B",
            )
            correction_path = root / "correction.json"
            correction_path.write_text(json.dumps(report["correction"]), "utf-8")
            weakness_path = root / "weaknesses.json"
            weakness_exit, weaknesses = run_cli("detect-weaknesses", str(correction_path))
            weakness_path.write_text(json.dumps(weaknesses), "utf-8")

            grade_exit, grade = run_cli("predict-grade", str(correction_path))
            quiz_exit, quiz = run_cli("generate-quiz", str(weakness_path), "--count", "1")

        self.assertEqual(weakness_exit, 0)
        self.assertEqual(grade_exit, 0)
        self.assertEqual(quiz_exit, 0)
        self.assertEqual(grade["grade"], "U")
        self.assertEqual(len(quiz["questions"]), 1)


def test_correct_paper_mcq_only_works_without_api_key():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        scheme_path = root / "0625_m20_ms_12.json"
        scheme_path.write_text(real_mcq_mark_scheme_text(), "utf-8")
        answers = '{"1": "A", "2": "B"}'
        exit_code, payload = run_cli(
            "correct-paper",
            "--mark-scheme",
            str(scheme_path),
            "--answers",
            answers,
            "--mcq-only",
        )
    assert exit_code == 0
    assert "correction" in payload


def test_extract_answers_requires_existing_scan():
    with tempfile.TemporaryDirectory() as tmp:
        scheme = Path(tmp) / "0625_m20_ms_12.json"
        scheme.write_text(real_mcq_mark_scheme_text(), "utf-8")
        exit_code = main(
            [
                "--json",
                "extract-answers",
                "--mark-scheme",
                str(scheme),
                "--scan",
                str(Path(tmp) / "nonexistent.png"),
            ]
        )
    assert exit_code != 0


def test_aggregate_subject_combines_three_papers():
    with tempfile.TemporaryDirectory() as tmp:
        from lemely.core.schemas import (
            ConfidenceBand,
            CorrectedQuestion,
            CorrectionResult,
            ExamMetadata,
        )

        paths = []
        for paper_num in (2, 4, 6):
            meta = ExamMetadata(
                subject_code="0625",
                paper_number=paper_num,
                paper_variant=1,
                session_month="May/June",
                session_year=2020,
            )
            cr = CorrectionResult(
                metadata=meta,
                questions=[
                    CorrectedQuestion(
                        question_id=f"q{paper_num}",
                        awarded_marks=5,
                        maximum_marks=10,
                        confidence=ConfidenceBand.HIGH,
                        confidence_score=1.0,
                        needs_teacher_review=False,
                        topic="kinematics",
                    ),
                ],
            )
            p = Path(tmp) / f"paper{paper_num}.json"
            p.write_text(cr.model_dump_json(indent=2), "utf-8")
            paths.append(str(p))

        exit_code, payload = run_cli("aggregate-subject", *paths)
    assert exit_code == 0
    assert payload["subject_code"] == "0625"
    assert payload["awarded_marks"] == 15
    assert payload["maximum_marks"] == 30


class AccuracyEvalSettingsTests(unittest.TestCase):
    def test_accuracy_eval_settings_defaults(self):
        import os

        from lemely.runtime.config import load_settings

        snap = dict(os.environ)
        for k in list(os.environ):
            if k.startswith("LEMELY_"):
                del os.environ[k]
        try:
            s = load_settings(toml_path=None)
            self.assertAlmostEqual(s.accuracy_eval.mark_accuracy_target, 0.95)
            self.assertAlmostEqual(s.accuracy_eval.id_match_rate_target, 0.99)
            self.assertAlmostEqual(s.accuracy_eval.flag_precision_target, 0.99)
            self.assertAlmostEqual(s.accuracy_eval.flag_recall_target, 0.85)
        finally:
            os.environ.clear()
            os.environ.update(snap)


if __name__ == "__main__":
    unittest.main()


# --- parse-mark-schemes: the LLM fallback is the fin4 parser, behind its own switch ---------------


class _DetRefuses:
    """The deterministic parser, refusing every scheme so the chain reaches its fallback."""

    def __init__(self, *_: object, **__: object) -> None:
        pass

    def __call__(self, path: Path) -> object:
        from lemely.runtime.errors import ParseError

        raise ParseError("not parseable deterministically")


def _stub_fallback(monkeypatch, built: list) -> None:
    """Replace the client and the fin4 parser with recorders; nothing is sent anywhere."""
    from lemely.core.loose_schemas import MarkScheme
    from lemely.io import det, fin4_scheme_parser, gemini

    class FakeClient:
        def __init__(self, settings) -> None:
            self.settings = settings

    class FakeFin4:
        def __init__(self, client, settings, **kwargs) -> None:
            built.append({"client": client, "settings": settings, "kwargs": kwargs})

        def __call__(self, path: Path) -> MarkScheme:
            return MarkScheme.model_validate_json(real_mcq_mark_scheme_text())

    monkeypatch.setattr(det, "DeterministicMarkSchemeParser", _DetRefuses)
    monkeypatch.setattr(gemini, "GeminiClient", FakeClient)
    monkeypatch.setattr(fin4_scheme_parser, "Fin4MarkSchemeParser", FakeFin4)


def _parse_dir(tmp_path: Path) -> Path:
    (tmp_path / "0625_m20_ms_12.pdf").write_bytes(b"%PDF-1.4")
    return tmp_path


def _run_parse(tmp_path: Path, *extra: str) -> tuple[int, str]:
    stream = StringIO()
    with redirect_stdout(stream):
        code = main(["--json", "parse-mark-schemes", str(_parse_dir(tmp_path)), *extra])
    return code, stream.getvalue()


import pytest  # noqa: E402


@pytest.mark.parametrize("flag", ["--use-llm", "--use-gemini"])
def test_the_llm_flag_and_its_old_alias_select_the_fin4_fallback(
    monkeypatch, tmp_path: Path, flag: str
) -> None:
    monkeypatch.delenv("LEMELY_ENVIRONMENT", raising=False)
    built: list = []
    _stub_fallback(monkeypatch, built)
    code, out = _run_parse(tmp_path, flag)
    assert code == 0
    assert json.loads(out)["parsed"] == 1
    assert len(built) == 1


@pytest.mark.parametrize("flag", ["--mark-scheme-model", "--gemini-model"])
def test_the_model_flag_overrides_the_scheme_model_not_the_global_one(
    monkeypatch, tmp_path: Path, flag: str
) -> None:
    monkeypatch.delenv("LEMELY_ENVIRONMENT", raising=False)
    built: list = []
    _stub_fallback(monkeypatch, built)
    code, _ = _run_parse(tmp_path, "--use-llm", flag, "claude-sonnet-5-5")
    assert code == 0
    gemini = built[0]["settings"].gemini
    assert gemini.mark_scheme_model == "claude-sonnet-5-5"
    assert gemini.model == "claude-haiku-5-5"


def test_a_gemini_model_flag_is_refused_before_anything_is_built(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("LEMELY_ENVIRONMENT", raising=False)
    built: list = []
    _stub_fallback(monkeypatch, built)
    code, _ = _run_parse(tmp_path, "--use-llm", "--mark-scheme-model", "gemini-2.5-flash")
    assert code == 2
    assert built == []


def test_without_the_flag_the_cli_never_builds_a_fallback(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("LEMELY_ENVIRONMENT", raising=False)
    built: list = []
    _stub_fallback(monkeypatch, built)
    code, out = _run_parse(tmp_path)
    assert built == []
    assert json.loads(out)["parsed"] == 0


def test_a_deployed_environment_with_the_fallback_off_refuses_the_flag(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LEMELY_ENVIRONMENT", "production")
    monkeypatch.delenv("LEMELY_GEMINI__MARK_SCHEME_FALLBACK_ENABLED", raising=False)
    built: list = []
    _stub_fallback(monkeypatch, built)
    code, _ = _run_parse(tmp_path, "--use-llm")
    assert code == 2
    assert built == []


def test_a_deployed_environment_with_the_fallback_on_honours_the_flag(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LEMELY_ENVIRONMENT", "staging")
    monkeypatch.setenv("LEMELY_GEMINI__MARK_SCHEME_FALLBACK_ENABLED", "true")
    built: list = []
    _stub_fallback(monkeypatch, built)
    code, _ = _run_parse(tmp_path, "--use-llm")
    assert code == 0
    assert len(built) == 1
