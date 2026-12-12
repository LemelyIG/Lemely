"""Smoke tests for scripts/scheme_pipeline (the ported l8r assemble/place/verify tooling).

Offline: no model call, no network, no database. The det run is stood in for by corpus schemes
copied into a throwaway workspace, so assemble must give back byte-identical files; overlays then
exercise the replace/create paths, validate_leaf, the doubt hold, the base-sha check and the S-f
hold.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PIPE = REPO / "scripts" / "scheme_pipeline"
STEM = "0610_s24_ms_41"
STEM2 = "0620_s24_ms_41"


def _load(name: str, rel: str):
    if str(PIPE) not in sys.path:
        sys.path.insert(0, str(PIPE))
    spec = importlib.util.spec_from_file_location(name, PIPE / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _walk(qs):
    for q in qs:
        yield q
        yield from _walk(q.get("parts") or [])


def _leaf(scheme: dict, qid: str) -> dict:
    return next(q for q in _walk(scheme["questions"]) if q["id"] == qid and not q.get("parts"))


def _canon_sha(obj) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _workspace(tmp_path: Path, stems: list[str]) -> Path:
    ws = tmp_path / "ws"
    (ws / "det-run").mkdir(parents=True)
    (ws / "overlays").mkdir()
    rows = []
    for stem in stems:
        (ws / "det-run" / f"{stem}.json").write_bytes(
            (REPO / "corpus" / "mark-schemes" / f"{stem}.json").read_bytes()
        )
        rows.append(json.dumps({"stem": stem, "status": "parsed", "refusals": []}))
    (ws / "det-run" / "results.jsonl").write_text("\n".join(rows) + "\n")
    return ws


def _overlay(ws: Path, stem: str, entries: list[dict]) -> None:
    doc = {"format": "l8r-overlay-1", "stem": stem, "entries": entries}
    (ws / "overlays" / f"{stem}.json").write_text(json.dumps(doc))


def _assemble(ws: Path, *extra: str) -> tuple[dict, Path]:
    out = ws / "run"
    env = dict(os.environ, PYTHONPATH=str(REPO))
    # Fixed argv: this interpreter running the repo's own assemble.py.
    proc = subprocess.run(  # noqa: S603
        [
            sys.executable,
            str(PIPE / "assemble.py"),
            "--workspace",
            str(ws),
            "--out",
            str(out),
            *extra,
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    report = json.loads((out / "assemble-report.json").read_text())
    return {r["stem"]: r for r in report["stems"]}, out / "schemes"


def _kinds(rep: dict) -> set[str]:
    return {b["kind"] for b in rep["blocked"]}


def test_no_machine_paths_left() -> None:
    hits = [
        str(p.relative_to(REPO))
        for p in PIPE.rglob("*")
        if p.is_file() and ("/home/sico" in p.read_text(encoding="utf-8", errors="replace"))
    ]
    assert hits == []


def test_det_only_round_trip_is_byte_identical(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, [STEM, STEM2])
    reps, schemes = _assemble(ws, "--stems", "all")
    for stem in (STEM, STEM2):
        assert reps[stem]["status"] == "complete"
        assert reps[stem]["method"] == "det"
        assert (schemes / f"{stem}.json").read_bytes() == (
            REPO / "corpus" / "mark-schemes" / f"{stem}.json"
        ).read_bytes()


def test_overlays_validate_hold_and_fail_loudly(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, [STEM, STEM2])
    base = json.loads((ws / "det-run" / f"{STEM}.json").read_text())
    leaf_1b = _leaf(base, "1b")
    good = {
        "question_id": "1b",
        "class": "C1",
        "mode": "replace_leaf",
        "status": "ok",
        "base_source": None,
        "base_leaf_sha256": _canon_sha(leaf_1b),
        "replace": {"notes": "smoke overlay"},
        "tests": [],
    }
    _overlay(ws, STEM, [good])
    reps, schemes = _assemble(ws, "--stems", STEM)
    assert reps[STEM]["status"] == "complete"
    assert reps[STEM]["method"] == "ai_read"
    assert [a["question_id"] for a in reps[STEM]["overlay_applied"]] == ["1b"]
    assert _leaf(json.loads((schemes / f"{STEM}.json").read_text()), "1b")["notes"] == (
        "smoke overlay"
    )

    # a base leaf that changed since the overlay was written fails loudly and blocks the stem
    stale = dict(good, base_leaf_sha256="0" * 64)
    _overlay(ws, STEM, [stale])
    reps, schemes = _assemble(ws, "--stems", STEM)
    assert reps[STEM]["overlay_failed"][0]["why"] == "base_changed"
    assert _kinds(reps[STEM]) == {"overlay_failed"}
    assert not (schemes / f"{STEM}.json").exists()

    # doubt entries are held unless --doubt apply
    doubt = dict(good, status="doubt")
    _overlay(ws, STEM, [doubt])
    reps, _ = _assemble(ws, "--stems", STEM)
    assert _kinds(reps[STEM]) == {"overlay_doubt_held"}
    reps, _ = _assemble(ws, "--stems", STEM, "--doubt", "apply")
    assert reps[STEM]["status"] == "complete"

    # S-f: an overlay leaf whose notes carry a mark rule is held back until --release-held
    sf = dict(good, replace={"notes": "R each additional wrong answer"})
    _overlay(ws, STEM, [sf])
    reps, _ = _assemble(ws, "--stems", STEM)
    assert _kinds(reps[STEM]) == {"held_back_S-f"}
    assert reps[STEM]["held_back"][0]["question_id"] == "1b"
    reps, _ = _assemble(ws, "--stems", STEM, "--release-held")
    assert reps[STEM]["status"] == "complete"
    assert reps[STEM]["released_held"] is True

    # validate_leaf: a rule that can award more than the leaf marks is refused (the Question
    # model itself only refuses a rule that cannot reach them)
    leaf_1a = _leaf(base, "1a")
    bad = dict(
        good,
        question_id="1a",
        base_leaf_sha256=_canon_sha(leaf_1a),
        replace={
            "scoring_rule": {
                "version": 1,
                "root": {
                    "kind": "sum",
                    "children": [{"kind": "point", "point_id": f"p{i}"} for i in range(1, 5)],
                    "cap": 3,
                },
            }
        },
    )
    _overlay(ws, STEM, [bad])
    reps, _ = _assemble(ws, "--stems", STEM)
    failed = reps[STEM]["overlay_failed"][0]
    assert failed["why"] == "invalid"
    assert "attainable 3 != marks 2" in failed["detail"]


def test_refused_cell_is_filled_by_a_create_overlay(tmp_path: Path) -> None:
    """A refused det cell (cached partial tree) is recreated by an overlay.

    The result is the original file byte for byte, recorded as method ai_read.
    """
    sl = _load("splicelib", "splicelib.py")
    ws = _workspace(tmp_path, [STEM2])
    full = json.loads((REPO / "corpus" / "mark-schemes" / f"{STEM}.json").read_text())
    partial = copy.deepcopy(full)
    parent = next(q for q in _walk(partial["questions"]) if q["id"] == "1")
    removed = next(p for p in parent["parts"] if p["id"] == "1b")
    parent["parts"].remove(removed)
    pdf = ws / "ms-in" / f"{STEM}.pdf"
    pdf.parent.mkdir()
    pdf.write_bytes(b"%PDF-1.4 stand-in for the smoke test\n")
    cache = ws / "cache" / "partial"
    cache.mkdir(parents=True)
    (cache / f"{STEM}.json").write_text(
        json.dumps(
            {
                "stem": STEM,
                "pdf_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
                "full": False,
                "parser_head": sl.parser_head(),
                "metadata": partial["metadata"],
                "questions": partial["questions"],
                "refusals": [
                    {
                        "question_id": "1b",
                        "parent_id": "1",
                        "marks": removed["marks"],
                        "reason": "smoke",
                        "pages": [3],
                    }
                ],
            }
        )
    )
    # a stem with refusals is not listed as parsed
    with (ws / "det-run" / "results.jsonl").open("a") as fh:
        fh.write(json.dumps({"stem": STEM, "status": "failed", "refusals": []}) + "\n")

    reps, _ = _assemble(ws, "--stems", STEM)
    assert reps[STEM]["refused_cells"] == 1
    assert _kinds(reps[STEM]) == {"refused_not_accepted"}

    create = {
        "question_id": "1b",
        "class": "C1",
        "mode": "replace_leaf",
        "status": "ok",
        "base_source": None,
        "base_leaf_sha256": None,
        "parent_id": "1",
        "leaf_marks": removed["marks"],
        "replace": {k: v for k, v in removed.items() if k not in ("id", "parent_id", "marks")},
        "tests": [],
    }
    _overlay(ws, STEM, [create])
    reps, schemes = _assemble(ws, "--stems", STEM)
    assert reps[STEM]["status"] == "complete", reps[STEM]["blocked"]
    assert reps[STEM]["method"] == "ai_read"
    assert (schemes / f"{STEM}.json").read_bytes() == (
        REPO / "corpus" / "mark-schemes" / f"{STEM}.json"
    ).read_bytes()


def test_leafdiff_multi_mark_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    leafdiff = _load("leafdiff", "leafdiff.py")
    scheme = json.loads((REPO / "corpus" / "mark-schemes" / f"{STEM}.json").read_text())
    clean = tmp_path / f"{STEM}.json"
    clean.write_text(json.dumps(scheme))
    assert leafdiff.main(["--multi-mark", str(clean)]) == 0

    merged = copy.deepcopy(scheme)
    leaf = _leaf(merged, "1a")  # 2 marks, 4 points -> one 2-mark point, the `;;` defect
    leaf["answer_points"] = [dict(leaf["answer_points"][0], marks=2)]
    bad = tmp_path / "bad" / f"{STEM}.json"
    bad.parent.mkdir()
    bad.write_text(json.dumps(merged))
    assert leafdiff.main(["--multi-mark", str(bad)]) == 1
    assert f"MULTI-MARK {STEM} 1a marks=2" in capsys.readouterr().out

    assert leafdiff.main([str(clean), str(bad)]) == 0
    out = capsys.readouterr().out
    assert "ids same True changed ['1a']" in out
    assert "meta same True" in out


def test_place_coverage_filter_and_gates_line() -> None:
    place = _load("place", "place.py")
    lines = [
        "RED 5070_m24_*_22: no scheme",
        "RED 0610_s24_*_41: no scheme",
        "RED 5070_s24_*_23: no scheme",
        "120 components, 117 covered, 0 excepted, 3 red",
    ]
    cov = place.parse_coverage("\n".join(lines), expect_impossible=2)
    assert cov["impossible_red"] == 2
    assert cov["impossible_ok"] is True
    assert cov["real_red_stems"] == ["0610_s24_*_41"]
    assert (cov["components"], cov["covered"]) == (120, 117)
    assert place.parse_coverage("\n".join(lines), expect_impossible=33)["impossible_ok"] is False

    # The default expectation must match what this checkout's corpus_coverage.py reports
    # for the default grid, or every default place.py run ends GATES: RED.
    real = subprocess.run(  # noqa: S603 - fixed argv, repo script
        [sys.executable, "scripts/corpus_coverage.py", *place.COV_ARGS],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "components," in real.stdout
    assert place.parse_coverage(real.stdout)["impossible_ok"] is True

    out = {
        "newly_red": [],
        "provenance": {"exit": 0},
        "coverage_after": cov,
        "scan": {"scan_ran": True},
    }
    assert place.gates_ok(out, 0) is True
    assert place.gates_ok(out, 1) is False
    assert place.gates_ok(dict(out, newly_red=["x"]), 0) is False
    assert place.gates_line(True, 0) == "GATES: OK"
    assert place.gates_line(True, 3) == (
        "GATES: OK (scan: 3 hits need an Opus disposition before merge)"
    )
    assert place.gates_line(False, 0) == "GATES: RED (see place-report.json)"


def test_run_det_scope_and_workspace_defaults() -> None:
    run_det = _load("run_det", "run_det.py")
    sl = _load("splicelib", "splicelib.py")
    assert run_det.parse_scope(["0620:2,4,6", "0610:3"]) == {
        "0620": {"2", "4", "6"},
        "0610": {"3"},
    }
    assert run_det.in_scope("0610_s24_ms_41") is True  # the L8 default scope
    assert run_det.in_scope("0620_s24_ms_41") is False
    ws = sl.Workspace("/x")
    assert (ws.det_run, ws.ms_in, ws.overlays) == (
        Path("/x/det-run"),
        Path("/x/ms-in"),
        Path("/x/overlays"),
    )
    if not os.environ.get("SCHEME_PIPELINE_WORKSPACE"):
        assert REPO / "Sources" / "scheme_pipeline" == sl.WORKSPACE


def test_written_answer_leaf_without_points_is_blocked(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, [STEM])
    base = json.loads((ws / "det-run" / f"{STEM}.json").read_text())
    leaf_1b = _leaf(base, "1b")
    assert leaf_1b["answer_points"]
    assert leaf_1b["type"] not in {
        "mcq",
        "levels_based",
        "indicative_content",
        "diagram",
        "graph_draw",
    }

    # an overlay that empties the points and only describes the answer in notes fails
    drawn = {
        "question_id": "1b",
        "class": "C1",
        "mode": "replace_leaf",
        "status": "ok",
        "base_source": None,
        "base_leaf_sha256": _canon_sha(leaf_1b),
        "replace": {"answer_points": [], "notes": "displayed formula drawn as printed"},
        "tests": [],
    }
    _overlay(ws, STEM, [drawn])
    reps, schemes = _assemble(ws, "--stems", STEM)
    failed = reps[STEM]["overlay_failed"]
    assert [(f["question_id"], f["why"]) for f in failed] == [("1b", "invalid")]
    assert "has no answer points" in failed[0]["detail"]
    assert _kinds(reps[STEM]) == {"overlay_failed"}
    assert not (schemes / f"{STEM}.json").exists()

    # the same leaf straight from the det run blocks the stem too
    (ws / "overlays" / f"{STEM}.json").unlink()
    leaf_1b["answer_points"] = []
    (ws / "det-run" / f"{STEM}.json").write_text(json.dumps(base))
    reps, schemes = _assemble(ws, "--stems", STEM)
    assert _kinds(reps[STEM]) == {"no_marking_points"}
    assert [n["question_id"] for n in reps[STEM]["no_points"]] == ["1b"]
    assert reps[STEM]["no_points"][0]["origin"] == ["det"]
    assert not (schemes / f"{STEM}.json").exists()


def test_no_points_reason_exempts_types_that_need_no_points() -> None:
    asm = _load("assemble", "assemble.py")
    leaf = {"id": "1", "marks": 2, "type": "recall", "answer_points": [], "parts": []}
    assert asm.no_points_reason(leaf) == "recall leaf with 2 marks has no answer points"
    for kind in ("mcq", "levels_based", "indicative_content", "diagram", "graph_draw"):
        assert asm.no_points_reason(dict(leaf, type=kind)) is None
    assert asm.no_points_reason(dict(leaf, marks=0)) is None
    assert asm.no_points_reason(dict(leaf, discounted=True)) is None
    assert asm.no_points_reason(dict(leaf, parts=[{"id": "1a"}])) is None
    assert asm.no_points_reason(dict(leaf, answer_points=[{"id": "p1"}])) is None
    banded = dict(leaf, type="fieldwork", level_descriptors=[{"level": 1}])
    assert asm.no_points_reason(banded) is None
    assert asm.no_points_reason(dict(leaf, notes="formula drawn as printed")) is not None
