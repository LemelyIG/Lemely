"""M-ALL smoke harness: scoring, the fake reader, and a free end-to-end run (no network, no spend).

The end-to-end tests run ``run_smoke.main`` on a three-page PDF against a real corpus mark
scheme, with the fake reader answering from synthetic truth rows. The fake reader makes a
known, countable set of mistakes, so the scorer is shown to see them.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pymupdf
import pytest

from scripts.mall_smoke import run_smoke, score
from scripts.mall_smoke.fake_reader import Noise
from scripts.mall_smoke.report import write_report

STEM = "0625_s23_22"
LEDGER_START = 2.80517607


# --------------------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (None, frozenset()),
        ("", frozenset()),
        ("B", frozenset("B")),
        ("b", frozenset("B")),
        ("A, D", frozenset("AD")),
        ("A;D", frozenset("AD")),
        ("a and c", frozenset("AC")),
        ("A/B", frozenset("AB")),
        ("B)", None),
        ("E", None),
        ("none", None),
        ("AB", None),
        ("A, E", None),
    ],
)
def test_option_letters(answer: str | None, expected: frozenset[str] | None) -> None:
    assert score.option_letters(answer) == expected


def _row(chosen: list[str], key: str = "C", status: str = "single", q: str = "1") -> dict[str, Any]:
    return {
        "paper_id": STEM,
        "question_id": q,
        "key": key,
        "chosen": chosen,
        "status": status,
        "style": "circle",
        "pen": "black",
        "profile": "phone-mild",
        "rotation_deg": 0.0,
        "blur_px": 0.0,
        "noise_sigma": 0.0,
        "page": 2,
    }


@pytest.mark.parametrize(
    ("chosen", "status", "answer", "state", "outcome"),
    [
        (["B"], "single", "B", "answered", "correct"),
        (["B"], "changed", "B", "answered", "correct"),
        (["B"], "single", "C", "answered", "wrong_option"),
        (["B"], "single", None, "absent", "missed_mark"),
        (["B"], "single", "", "answered", "missed_mark"),
        ([], "blank", None, "absent", "correct"),
        ([], "blank", "", "answered", "correct"),
        ([], "blank", "C", "answered", "phantom_mark"),
        (["A", "D"], "double", "A, D", "answered", "correct"),
        (["A", "D"], "double", "D;A", "answered", "correct"),
        (["A", "D"], "double", "A", "answered", "wrong_double"),
        (["A", "D"], "double", None, "absent", "wrong_double"),
        (["B"], "single", "B, C", "answered", "extra_mark"),
        (["B"], "single", "B)", "answered", "invalid_option"),
        # The label reader's explicit marker for two or more options still standing.
        (["A", "D"], "double", "multiple", "answered", "correct"),
        (["B"], "single", "multiple", "answered", "extra_mark"),
        ([], "blank", "multiple", "answered", "phantom_mark"),
        (["B"], "single", None, "unbound", "held"),
        ([], "blank", None, "unbound", "held"),
        (["B"], "single", None, "failed", "paper_failed"),
    ],
)
def test_classify(
    chosen: list[str], status: str, answer: str | None, state: str, outcome: str
) -> None:
    assert score.classify(_row(chosen, status=status), score.Read(answer, state)) == outcome


def test_marks_follow_the_production_rule() -> None:
    assert score.production_mark("C", "C") == 1
    assert score.production_mark("C", "c") == 1
    assert score.production_mark("C", "B") == 0
    assert score.production_mark("C", None) == 0
    assert score.production_mark("C", "") == 0
    assert score.production_mark("C", "C, D") == 0  # not a single option: invalid, no mark
    assert score.production_mark("C", "multiple") == 0  # the reader's marker: no mark, to review
    assert score.truth_mark(_row(["C"])) == 1
    assert score.truth_mark(_row(["B"])) == 0
    assert score.truth_mark(_row([], status="blank")) == 0
    assert score.truth_mark(_row(["C", "D"], status="double")) == 0


def test_wilson_interval() -> None:
    assert score.wilson(0, 0) == (0.0, 0.0)
    lo, hi = score.wilson(480, 480)
    assert hi == 1.0 and 0.99 < lo < 1.0
    lo, hi = score.wilson(240, 480)
    assert lo < 0.5 < hi and hi - lo < 0.1


def _result(
    answers: dict[str, str], *, unbound: tuple[str, ...] = (), verdict: str | None = None
) -> Any:
    return SimpleNamespace(
        answers=[SimpleNamespace(question_id=q, answer=a) for q, a in answers.items()],
        unbound_question_ids=list(unbound),
        binding=None if verdict is None else SimpleNamespace(verdict=verdict),
    )


def test_score_paper_counts_every_question_whatever_happened() -> None:
    rows = [_row(["C"], q="1"), _row(["B"], q="2"), _row([], status="blank", q="3")]
    ok = score.score_paper(rows, path="legacy", result=_result({"1": "C", "2": "D"}))
    assert [r["outcome"] for r in ok] == ["correct", "wrong_option", "correct"]
    assert [r["reader_mark"] for r in ok] == [1, 0, 0]
    assert [r["truth_mark"] for r in ok] == [1, 0, 0]

    unbound = score.score_paper(
        rows, path="label", result=_result({"1": "C"}, unbound=("2",), verdict="pass")
    )
    assert [r["outcome"] for r in unbound] == ["correct", "held", "correct"]

    held = score.score_paper(
        rows, path="label", result=_result({"1": "C", "2": "B"}, verdict="hold")
    )
    assert [r["outcome"] for r in held] == ["held", "held", "held"]
    assert [r["reader_mark"] for r in held] == [0, 0, 0]  # a held paper is not marked

    failed = score.score_paper(rows, path="legacy", result=None, error="ParseError: x")
    assert [r["outcome"] for r in failed] == ["paper_failed"] * 3
    assert {r["error"] for r in failed} == {"ParseError: x"}


def test_summary_reports_mark_changes_and_direction() -> None:
    rows = [_row(["C"], q="1"), _row(["B"], q="2"), _row(["B"], q="3")]
    # Reader loses Q1's mark and credits Q2, which the student got wrong (key is C).
    got = score.score_paper(rows, path="legacy", result=_result({"1": "D", "2": "C", "3": "B"}))
    summary = score.summarise(got)
    paper = summary["by_paper"][STEM]
    assert (paper["truth_marks"], paper["reader_marks"]) == (1, 1)
    assert (paper["false_credit"], paper["lost_credit"]) == (1, 1)
    assert paper["mark_change"] == 0 and paper["direction"] == "none"
    assert summary["overall"]["outcomes"] == {"correct": 1, "wrong_option": 2}
    assert summary["by_style"]["circle"]["questions"] == 3


# --------------------------------------------------------------------------------------
# The fake reader's mistakes are countable
# --------------------------------------------------------------------------------------


def test_noise_is_deterministic_and_leaves_blanks_and_doubles_alone() -> None:
    noise = Noise(wrong_every=7, drop_every=11)
    assert noise.apply(1, "single", ["B"]) == ["B"]
    assert noise.apply(7, "single", ["B"]) == ["C"]
    assert noise.apply(7, "changed", ["D"]) == ["A"]
    assert noise.apply(11, "single", ["B"]) == []
    assert noise.apply(77, "single", ["B"]) == []  # a drop takes precedence over a misread
    assert noise.apply(14, "double", ["A", "D"]) == ["A", "D"]
    assert noise.apply(7, "blank", []) == []


# --------------------------------------------------------------------------------------
# End to end, free
# --------------------------------------------------------------------------------------


def _paper(tmp_path: Path) -> tuple[Path, list[dict[str, Any]]]:
    """A three-page PDF, and truth rows for every question of the real scheme."""
    scheme = run_smoke.load_scheme(STEM)
    keys = {q.id: q.mcq_answer.value for q in scheme.all_questions_flat() if q.mcq_answer}
    assert len(keys) == 40
    data = tmp_path / "data"
    data.mkdir()
    doc = pymupdf.open()
    for n in range(3):
        doc.new_page(width=595, height=842).insert_text((72, 100), f"page {n + 1}")
    doc.save(str(data / f"{STEM}.pdf"))
    rows = []
    for number in range(1, 41):
        key = keys[str(number)]
        blank = number % 10 == 0
        double = number == 5
        shifted = "ABCD"[("ABCD".index(key) + 1) % 4]
        chosen = [] if blank else ["A", "B"] if double else [key if number % 3 else shifted]
        rows.append(
            {
                **_row(chosen, key=key, q=str(number)),
                "status": "blank" if blank else "double" if double else "single",
                "page": 2 + number // 30,
            }
        )
    (data / "truth.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )
    return data, rows


def _expected(rows: list[dict[str, Any]], *, wrong_every: int, drop_every: int) -> dict[str, int]:
    """Outcome counts the fake's known mistakes must produce (counted here, not by Noise)."""
    out = {"correct": 0, "missed_mark": 0, "wrong_option": 0}
    for row in rows:
        n = int(row["question_id"])
        if row["status"] == "blank":
            out["correct"] += 1
        elif drop_every and n % drop_every == 0:
            out["missed_mark"] += 1
        elif wrong_every and n % wrong_every == 0 and row["status"] != "double":
            out["wrong_option"] += 1
        else:
            out["correct"] += 1
    return out


def _run(tmp_path: Path, data: Path, *extra: str) -> tuple[int, Path]:
    out = tmp_path / "out"
    code = run_smoke.main(
        ["run", "--mode", "fake", "--data", str(data), "--out", str(out), "--only", STEM, *extra]
    )
    return code, out


@pytest.fixture
def shared_ledger_untouched() -> Any:
    before = run_smoke.SHARED_LEDGER.read_bytes() if run_smoke.SHARED_LEDGER.exists() else None
    yield
    after = run_smoke.SHARED_LEDGER.read_bytes() if run_smoke.SHARED_LEDGER.exists() else None
    assert after == before


def test_end_to_end_dry_run_scores_the_fakes_known_mistakes(
    tmp_path: Path, shared_ledger_untouched: None
) -> None:
    data, rows = _paper(tmp_path)
    code, out = _run(tmp_path, data, "--noise-wrong", "7", "--noise-drop", "11")
    assert code == 0

    results = [json.loads(x) for x in (out / "results.jsonl").read_text("utf-8").splitlines()]
    runs = [json.loads(x) for x in (out / "runs.jsonl").read_text("utf-8").splitlines()]
    meta = json.loads((out / "meta.json").read_text("utf-8"))
    expected = _expected(rows, wrong_every=7, drop_every=11)
    assert expected["wrong_option"] and expected["missed_mark"]  # the test has errors to find
    for path in ("legacy", "label"):
        got: dict[str, int] = {}
        for r in (r for r in results if r["path"] == path):
            got[r["outcome"]] = got.get(r["outcome"], 0) + 1
        assert got == {k: v for k, v in expected.items() if v}, path

    # Both paths ran, one after the other; the label reader reads twice, the legacy once.
    assert [(r["path"], len(r["calls"])) for r in runs] == [("legacy", 1), ("label", 2)]
    assert all(r["error"] is None and r["verdict"] == "pass" for r in runs)
    # Spend: the ledger copy gained exactly the priced calls, and nothing near the room.
    for r in runs:
        assert r["ledger_delta_usd"] == pytest.approx(r["calls_usd"])
        assert r["ledger_delta_usd"] > 0
    assert meta["ledger_start_usd"] == LEDGER_START
    assert meta["ledger_end_usd"] == pytest.approx(LEDGER_START + sum(r["calls_usd"] for r in runs))
    assert 0 < meta["spent_usd"] < 0.1
    assert meta["guard_attempts"] == 3 and meta["guard_refusals"] == []
    assert (out / "ledger" / "gemini_spend.json").exists()
    # Concurrency 1: papers, paths, re-reads and uploads in turn; the two label reads in turn.
    assert meta["concurrency"] == {"papers": 1, "reread": 1, "upload": 1}
    assert meta["label_reads_in_turn"] is True

    # The report builds from the run and keeps its honesty statement.
    assert run_smoke.main(["report", "--out", str(out)]) == 0
    report = (out / "report.md").read_text("utf-8")
    assert "DRY RUN" in report
    assert "not held-out proof" in report
    assert "legacy reader" in report and "label reader" in report
    assert "Marks: label reader against legacy reader" in report
    assert "Legacy to label, per paper: 0 up, 0 down, 1 none." in report


def test_a_live_run_refuses_when_the_label_reads_would_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, _rows = _paper(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setattr(run_smoke, "reads_are_in_turn", lambda _settings: False)
    out = tmp_path / "out"
    argv = ["run", "--mode", "live", "--confirm-live-spend", "40.0", "--data", str(data)]
    argv += ["--program-ledger", str(tmp_path / "program.jsonl")]
    assert run_smoke.main([*argv, "--out", str(out), "--only", STEM]) == 2
    assert not (out / "runs.jsonl").exists()  # no paper was read


def test_path_change_table_gives_direction_per_paper() -> None:
    from scripts.mall_smoke.report import _path_change_table

    rows = [
        {"paper_id": "p1", "path": "legacy", "reader_mark": 1},
        {"paper_id": "p1", "path": "legacy", "reader_mark": 1},
        {"paper_id": "p1", "path": "label", "reader_mark": 1},
        {"paper_id": "p2", "path": "legacy", "reader_mark": 0},
        {"paper_id": "p2", "path": "label", "reader_mark": 1},
        {"paper_id": "p3", "path": "legacy", "reader_mark": 1},
        {"paper_id": "p3", "path": "label", "reader_mark": 1},
        {"paper_id": "p4", "path": "legacy", "reader_mark": 1},  # one path only: left out
    ]
    text = _path_change_table(rows)
    assert "| p1 | 2 | 1 | -1 | down |" in text
    assert "| p2 | 0 | 1 | +1 | up |" in text
    assert "| p3 | 1 | 1 | +0 | none |" in text
    assert "p4" not in text
    assert "1 up, 1 down, 1 none" in text


def test_the_spend_guard_stops_the_run_before_any_call(
    tmp_path: Path, shared_ledger_untouched: None
) -> None:
    data, _rows = _paper(tmp_path)
    # $0.001 of room is less than any attempt's worst case.
    code, out = _run(tmp_path, data, "--ceiling", str(LEDGER_START + 0.001))
    assert code == 0
    runs = [json.loads(x) for x in (out / "runs.jsonl").read_text("utf-8").splitlines()]
    meta = json.loads((out / "meta.json").read_text("utf-8"))
    assert runs[0]["error"].startswith("CostCeilingError: Smoke guard")
    assert runs[1] == {"path": "label", "paper_id": STEM, "not_run": "spend guard stopped the run"}
    assert meta["spent_usd"] == 0
    assert meta["guard_attempts"] == 0 and len(meta["guard_refusals"]) == 1
    results = [json.loads(x) for x in (out / "results.jsonl").read_text("utf-8").splitlines()]
    assert {r["outcome"] for r in results} == {"paper_failed"}  # failures stay in the denominator
    assert len(results) == 40


@pytest.mark.parametrize(
    "argv",
    [
        # Live without the spend confirmation.
        ["--mode", "live"],
        # Live with the confirmation but no programme ledger.
        ["--mode", "live", "--confirm-live-spend", "40.0"],
        # A ceiling over the approved cumulative cap.
        ["--mode", "fake", "--ceiling", "40.1"],
    ],
)
def test_refuses_to_start_outside_the_approved_envelope(
    argv: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    out = tmp_path / "out"
    code = run_smoke.main(["run", *argv, "--data", str(tmp_path), "--out", str(out)])
    assert code == 2
    assert not (out / "ledger").exists()


def test_a_live_run_never_reuses_an_output_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    out = tmp_path / "out"
    out.mkdir()
    (out / "runs.jsonl").write_text("")
    argv = ["run", "--mode", "live", "--confirm-live-spend", "40.0", "--data", str(tmp_path)]
    argv += ["--program-ledger", str(tmp_path / "program.jsonl")]
    assert run_smoke.main([*argv, "--out", str(out)]) == 2
    assert "is not empty" in capsys.readouterr().err


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text("utf-8").splitlines() if x]


def test_resume_keeps_finished_pairs_and_adds_only_the_rest(
    tmp_path: Path, shared_ledger_untouched: None
) -> None:
    data, _rows = _paper(tmp_path)
    code, out = _run(tmp_path, data, "--paths", "legacy")
    assert code == 0
    first_ledger = json.loads((out / "ledger" / "gemini_spend.json").read_text("utf-8"))
    first_runs = _jsonl(out / "runs.jsonl")
    first_results = _jsonl(out / "results.jsonl")
    assert [r["path"] for r in first_runs] == ["legacy"]

    code, out = _run(tmp_path, data, "--resume")  # both paths; legacy is already done
    assert code == 0
    runs = _jsonl(out / "runs.jsonl")
    results = _jsonl(out / "results.jsonl")
    assert [r["path"] for r in runs] == ["legacy", "label"]
    assert runs[0] == first_runs[0]  # the finished pair is untouched, not re-run
    assert results[: len(first_results)] == first_results
    assert {r["path"] for r in results[len(first_results) :]} == {"label"}
    # The ledger copy continues from where the first part left it (never re-seeded).
    assert runs[1]["ledger_before"] == pytest.approx(first_ledger["cumulative_usd"])
    meta = json.loads((out / "meta.json").read_text("utf-8"))
    assert meta["ledger_start_usd"] == LEDGER_START
    assert meta["spent_usd"] == pytest.approx(meta["ledger_end_usd"] - LEDGER_START)
    assert meta["spent_usd"] > first_ledger["cumulative_usd"] - LEDGER_START
    assert len(meta["resumes"]) == 1
    assert meta["resumes"][0]["already_done"] == [f"{STEM} legacy"]


def test_stop_on_error_stops_after_the_first_failed_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_smoke, "run_one", lambda *_a: (None, "RuntimeError: boom", False))
    data, _rows = _paper(tmp_path)
    code, out = _run(tmp_path, data, "--stop-on-error")
    assert code == 0
    runs = _jsonl(out / "runs.jsonl")
    assert runs[0]["error"] == "RuntimeError: boom"
    assert runs[1] == {
        "path": "label",
        "paper_id": STEM,
        "not_run": "a paper failed (--stop-on-error)",
    }
    # Without the flag a failed pair does not stop the run (three in a row would).
    other = tmp_path / "other"
    argv = ["run", "--mode", "fake", "--data", str(data), "--only", STEM, "--out", str(other)]
    assert run_smoke.main(argv) == 0
    assert [r.get("error") for r in _jsonl(other / "runs.jsonl")] == ["RuntimeError: boom"] * 2


def test_stop_over_usd_stops_after_a_run_that_costs_too_much(tmp_path: Path) -> None:
    data, _rows = _paper(tmp_path)
    code, out = _run(tmp_path, data, "--stop-over-usd", "0.0000001")
    assert code == 0
    runs = _jsonl(out / "runs.jsonl")
    assert runs[0]["ledger_delta_usd"] > 0.0000001
    assert runs[1]["not_run"].startswith("a run cost $")
    loose = tmp_path / "loose"  # a loose limit stops nothing (a fresh dir: its own ledger copy)
    argv = ["run", "--mode", "fake", "--data", str(data), "--only", STEM]
    assert run_smoke.main([*argv, "--out", str(loose), "--stop-over-usd", "100"]) == 0
    assert ["not_run" in r for r in _jsonl(loose / "runs.jsonl")] == [False, False]


def test_resume_needs_a_previous_run(tmp_path: Path) -> None:
    data, _rows = _paper(tmp_path)
    code, out = _run(tmp_path, data, "--resume")
    assert code == 2
    assert not (out / "runs.jsonl").exists()


def test_a_live_resume_passes_the_reuse_check_but_still_needs_a_previous_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    out = tmp_path / "out"
    out.mkdir()
    (out / "runs.jsonl").write_text("")  # a directory with some files, but no finished first part
    argv = ["run", "--mode", "live", "--confirm-live-spend", "40.0", "--data", str(tmp_path)]
    argv += ["--program-ledger", str(tmp_path / "program.jsonl")]
    assert run_smoke.main([*argv, "--out", str(out), "--resume"]) == 2
    err = capsys.readouterr().err
    assert "--resume needs a previous run" in err and "is not empty" not in err


def test_mirror_ledger_adds_each_runs_spend_to_the_shared_ledger_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = tmp_path / "shared" / "gemini_spend.json"
    shared.parent.mkdir()
    shared.write_text(json.dumps({"schema_version": 1, "cumulative_usd": 5.0}), encoding="utf-8")
    monkeypatch.setattr(run_smoke, "SHARED_LEDGER", shared)
    data, _rows = _paper(tmp_path)
    code, out = _run(tmp_path, data, "--mirror-ledger")
    assert code == 0
    meta = json.loads((out / "meta.json").read_text("utf-8"))
    assert meta["spent_usd"] > 0
    assert json.loads(shared.read_text("utf-8"))["cumulative_usd"] == pytest.approx(
        5.0 + meta["spent_usd"]
    )


def test_mirror_ledger_re_reads_the_shared_file_before_each_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = tmp_path / "shared" / "gemini_spend.json"
    shared.parent.mkdir()
    shared.write_text(json.dumps({"schema_version": 1, "cumulative_usd": 5.0}), encoding="utf-8")
    monkeypatch.setattr(run_smoke, "SHARED_LEDGER", shared)
    real_add = run_smoke.CostLedger.add
    bumped: list[float] = []

    def add_with_a_concurrent_writer(self: Any, usd: float, *, thresholds: list[float]) -> Any:
        if self._path == shared and not bumped:
            # Another session adds $1 to the shared file between this run's writes.
            bumped.append(1.0)
            real_add(self, 1.0, thresholds=[])
        return real_add(self, usd, thresholds=thresholds)

    monkeypatch.setattr(run_smoke.CostLedger, "add", add_with_a_concurrent_writer)
    data, _rows = _paper(tmp_path)
    code, out = _run(tmp_path, data, "--mirror-ledger")
    assert code == 0
    meta = json.loads((out / "meta.json").read_text("utf-8"))
    total = json.loads(shared.read_text("utf-8"))["cumulative_usd"]
    assert total == pytest.approx(5.0 + 1.0 + meta["spent_usd"])  # the other writer's $1 survives


def test_report_text_is_buildable_for_one_path_only(tmp_path: Path) -> None:
    rows = score.score_paper([_row(["C"])], path="legacy", result=_result({"1": "C"}))
    summary = run_smoke.summary_of(rows)
    meta = {
        "mode": "live",
        "started_at": "t0",
        "finished_at": "t1",
        "papers": [STEM],
        "paths": ["legacy"],
        "models": {"extraction": "m", "binder_read": "m", "binder_retry": "m"},
        "ledger_start_usd": 1.0,
        "ceiling_usd": 2.0,
    }
    text = write_report(meta, rows, [], summary, mode="live")
    assert "DRY RUN" not in text
    assert "Only one path was run." in text


def test_a_result_row_keeps_what_the_reader_described_as_evidence() -> None:
    """The label reader's description rides in ``working_out``; the row keeps it, unmarked."""
    result = SimpleNamespace(
        answers=[
            SimpleNamespace(question_id="1", answer="D", working_out="Ringed option D."),
            SimpleNamespace(question_id="2", answer="B"),  # a reader that gives no description
        ],
        unbound_question_ids=[],
        binding=SimpleNamespace(verdict="pass"),
    )
    rows = score.score_paper([_row(["D"], q="1"), _row(["B"], q="2")], path="label", result=result)
    assert [r["evidence"] for r in rows] == ["Ringed option D.", None]
    assert [r["outcome"] for r in rows] == ["correct", "correct"]


def test_a_held_paper_says_which_checks_failed() -> None:
    failed = SimpleNamespace(id="G5", passed=False, scope="paper", question_ids=[], detail="d1")
    passed = SimpleNamespace(id="G1", passed=True, scope="paper", question_ids=[], detail="d2")
    binding = SimpleNamespace(verdict="hold", checks=[passed, failed])
    assert run_smoke.failed_checks(SimpleNamespace(binding=binding)) == [
        {"id": "G5", "scope": "paper", "question_ids": [], "detail": "d1"}
    ]
    assert run_smoke.failed_checks(SimpleNamespace(binding=SimpleNamespace(verdict="pass"))) == []
    assert run_smoke.failed_checks(SimpleNamespace(binding=None)) == []
    assert run_smoke.failed_checks(None) == []


def test_the_fake_label_reader_gives_a_description_and_a_final_choice(tmp_path: Path) -> None:
    """The dry run sends the label path what the live reader will: ``answer`` is a description."""
    from scripts.mall_smoke.fake_reader import FakeReader

    data, rows = _paper(tmp_path)
    reader = FakeReader(score.load_truth(data / "truth.jsonl"))
    reader.current_paper = STEM
    items = json.loads(reader._stream())["items"]
    answers = [i for i in items if i["type"] == "answer"]
    assert answers and all(i["answer"].startswith("Ringed option") for i in answers)
    doubles = {r["question_id"] for r in rows if r["status"] == "double"}
    by_label = {}
    label = None
    for item in items:
        if item["type"] == "label":
            label = item["text"]
        else:
            by_label[label] = item["mcq_choice"]
    assert all(by_label[q] == "multiple" for q in doubles & set(by_label))
    assert all(len(v) == 1 for q, v in by_label.items() if q not in doubles)
