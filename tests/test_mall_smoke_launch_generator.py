"""Synthetic MCQ generator for the launch subjects (0610 P1/P2, 5070 P1): no network, no spend.

Covers the paper selection rule, the answer-key source, option location on the layouts 0610 and
5070 use (columns, table rows, a row of four, a grid, letters around a diagram), the loud
geometry failures, staging the question papers from local directories, and a deterministic
end-to-end run. The real-page tests slice one or two pages out of real question papers; they
need ``LEMELY_LAUNCH_QP_DIR`` (a directory holding ``0610/`` and ``5070/`` question papers) and
are skipped without it. The synthetic-layout tests run everywhere.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pymupdf
import pytest

from scripts.mall_smoke import make_synthetic as ms

#: The 20 papers whose det-parsed keys Opus checked against the mark scheme PDFs (mcq_check.json).
CHECKED = (
    "0610_m25_ms_12",
    "0610_w25_ms_12",
    "0610_w21_ms_11",
    "0610_s24_ms_11",
    "0610_s23_ms_12",
    "0610_s21_ms_22",
    "0610_w24_ms_22",
    "0610_s25_ms_22",
    "0610_s26_ms_21",
    "0610_w23_ms_22",
    "5070_s23_ms_11",
    "5070_s25_ms_11",
    "5070_w24_ms_12",
    "5070_w24_ms_11",
    "5070_s24_ms_12",
    "5070_s24_ms_11",
    "5070_w21_ms_12",
    "5070_s25_ms_12",
    "5070_s20_ms_12",
    "5070_s20_ms_11",
)

QP_DIR = os.environ.get("LEMELY_LAUNCH_QP_DIR")


def _hash(ms_stem: str) -> str:
    return hashlib.sha256(f"launch-acc-v1|{ms_stem}".encode()).hexdigest()


def _strata(checked: Sequence[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"0610-p1": [], "0610-p2": [], "5070-p1": []}
    for ms_stem in checked:
        code, _sess, _ms, variant = ms_stem.split("_")
        out[f"{code}-p{variant[0]}"].append(ms_stem)
    return {k: sorted(v, key=_hash) for k, v in out.items()}


def _paper(ms_stem: str) -> str:
    code, sess, _ms, variant = ms_stem.split("_")
    return f"{code}_{sess}_{variant}"


# --------------------------------------------------------------------------------------
# Which 12 papers
# --------------------------------------------------------------------------------------


def test_selection_follows_the_hash_rule_holdout_quota_first_then_dev() -> None:
    picked = ms.select_launch_papers(CHECKED)
    holdout: list[str] = []
    dev: list[str] = []
    for key, (n_holdout, n_dev) in {
        "0610-p1": (2, 1),
        "0610-p2": (2, 1),
        "5070-p1": (4, 2),
    }.items():
        order = _strata(CHECKED)[key]
        holdout += [_paper(s) for s in order[:n_holdout]]
        dev += [_paper(s) for s in order[n_holdout : n_holdout + n_dev]]
    assert picked == {"holdout": tuple(holdout), "dev": tuple(dev)}
    assert len(holdout) == 8
    assert len(dev) == 4


def test_selection_takes_the_next_stem_when_a_pick_has_no_checked_key() -> None:
    without_first = tuple(s for s in CHECKED if s != "0610_w21_ms_11")
    picked = ms.select_launch_papers(without_first)
    assert "0610_w21_11" not in picked["holdout"] + picked["dev"]
    assert len(picked["holdout"]) == 8
    assert len(picked["dev"]) == 4


def test_selection_refuses_a_stratum_too_small_for_its_quota() -> None:
    with pytest.raises(ValueError, match="5070-p1"):
        ms.select_launch_papers(tuple(s for s in CHECKED if not s.startswith("5070")))


def test_the_authored_plans_are_exactly_the_selected_papers() -> None:
    picked = ms.select_launch_papers(CHECKED)
    assert tuple(p.stem for p in ms.LAUNCH_DEV_PLANS) == picked["dev"]
    assert tuple(p.stem for p in ms.LAUNCH_HOLDOUT_PLANS) == picked["holdout"]
    assert ms.PLAN_SETS["launch-dev"] == ms.LAUNCH_DEV_PLANS
    assert ms.PLAN_SETS["launch-holdout"] == ms.LAUNCH_HOLDOUT_PLANS


def test_the_authored_plans_use_only_known_settings() -> None:
    for plan in (*ms.LAUNCH_DEV_PLANS, *ms.LAUNCH_HOLDOUT_PLANS):
        assert plan.profile in ms.PROFILES
        assert plan.pen in ms.PENS
        assert plan.style in ms.STYLES
        assert 0.55 <= plan.p_correct <= 0.8
        assert 0 <= plan.blanks <= 3
        assert 0 <= plan.doubles <= 1
        assert 0 <= plan.changes <= 4
    assert len({p.stem for p in (*ms.LAUNCH_DEV_PLANS, *ms.LAUNCH_HOLDOUT_PLANS)}) == 12
    # Phone-style and scanner-clean papers are both present in each split.
    for plans in (ms.LAUNCH_DEV_PLANS, ms.LAUNCH_HOLDOUT_PLANS):
        names = {p.profile for p in plans}
        assert "scanner-clean" in names
        assert names - {"scanner-clean"}


def test_the_0625_plans_are_untouched() -> None:
    assert [p.stem for p in ms.PLANS] == [
        "0625_s23_22",
        "0625_w23_12",
        "0625_s22_13",
        "0625_w21_21",
        "0625_s21_11",
        "0625_s24_12",
        "0625_w24_23",
        "0625_s25_22",
        "0625_w20_13",
        "0625_s19_21",
        "0625_w19_11",
        "0625_s20_23",
    ]
    assert ms.PLAN_SETS["0625"] == ms.PLANS


def test_launch_seeds_are_fixed_and_differ_between_the_splits() -> None:
    dev = int(hashlib.sha256(b"launch-acc-v1|mcq-dev").hexdigest()[:8], 16)
    holdout = int(hashlib.sha256(b"launch-acc-v1|mcq-holdout").hexdigest()[:8], 16)
    assert ms.launch_seed("dev") == dev
    assert ms.launch_seed("holdout") == holdout
    assert dev != holdout
    assert ms.DEFAULT_SEEDS["0625"] == 20261204


# --------------------------------------------------------------------------------------
# Answer keys come from a scheme directory
# --------------------------------------------------------------------------------------


def _write_scheme(directory: Path, stem: str, answers: dict[int, str] | None = None) -> None:
    code, sess, variant = stem.split("_")
    answers = answers or {i: "ABCD"[i % 4] for i in range(1, 41)}
    questions = [
        {"id": str(i), "type": "mcq", "marks": 1, "mcq_answer": letter}
        for i, letter in answers.items()
    ]
    (directory / f"{code}_{sess}_ms_{variant}.json").write_text(
        json.dumps({"questions": questions}), encoding="utf-8"
    )


def test_the_key_is_read_from_the_scheme_directory(tmp_path: Path) -> None:
    _write_scheme(tmp_path, "0610_w21_11")
    key = ms.load_key("0610_w21_11", scheme_dir=tmp_path)
    assert len(key) == 40
    assert key["1"] == "B"
    assert key["4"] == "A"


def test_the_key_must_cover_questions_1_to_40(tmp_path: Path) -> None:
    _write_scheme(tmp_path, "5070_s20_11", {i: "A" for i in range(1, 40)})
    with pytest.raises(ValueError, match=r"expected questions 1\.\.40"):
        ms.load_key("5070_s20_11", scheme_dir=tmp_path)


def test_the_default_key_still_comes_from_the_corpus() -> None:
    key = ms.load_key("0625_s23_22")
    assert len(key) == 40
    assert ms.ms_path("0625_s23_22") == ms.MS_DIR / "0625_s23_ms_22.json"


# --------------------------------------------------------------------------------------
# Option location on the layouts the launch subjects use
# --------------------------------------------------------------------------------------

Item = tuple[float, float, str, float]  # x, baseline y, text, font size


def _doc(*pages: Sequence[Item]) -> pymupdf.Document:
    doc = pymupdf.open()
    for items in pages:
        page = doc.new_page(width=595, height=842)
        for x, y, text, size in items:
            font = "hebo" if text in ("A", "B", "C", "D") or text.isdigit() else "helv"
            page.insert_text((x, y), text, fontsize=size, fontname=font)
    return doc


def _column(number: int, y: float, *, step: float = 20.0, size: float = 10.0) -> list[Item]:
    items: list[Item] = [(50, y, str(number), 10), (92, y, "Which statement is correct?", 10)]
    # The first letter's box must start below the question number's top, and the option text must
    # start clear of the letter, or PyMuPDF would drop the letter or read both as one word.
    lead = max(30.0, size * 1.1)
    text_x = 92 + max(28.0, size * 0.9 + 8.0)
    for i, letter in enumerate("ABCD"):
        items += [
            (92, y + lead + step * i, letter, size),
            (text_x, y + lead + step * i, "text", 10),
        ]
    return items


def _table_rows(number: int, y: float) -> list[Item]:
    items: list[Item] = [(50, y, str(number), 10), (92, y, "What happens?", 10)]
    items += [(160, y + 30, "chlorophyll", 10), (262, y + 30, "colour of leaves", 10)]
    for i, letter in enumerate("ABCD"):
        row = y + 56 + 18 * i
        items += [(100, row, letter, 10), (160, row, "decreases", 10), (270, row, "green", 10)]
    return items


def _row_of_four(number: int, y: float) -> list[Item]:
    items: list[Item] = [(50, y, str(number), 10), (92, y, "What is the formula?", 10)]
    for i, letter in enumerate("ABCD"):
        items += [(92 + 130 * i, y + 30, letter, 10), (120 + 130 * i, y + 30, "Zn", 10)]
    return items


def _grid(number: int, y: float) -> list[Item]:
    items: list[Item] = [(50, y, str(number), 10), (92, y, "Which two?", 10)]
    for i, letter in enumerate("ABCD"):
        x, row = 92 + 200 * (i % 2), y + 30 + 20 * (i // 2)
        items += [(x, row, letter, 10), (x + 28, row, "pair", 10)]
    return items


def _around_a_diagram(number: int, y: float) -> list[Item]:
    items: list[Item] = [(50, y, str(number), 10), (92, y, "Which part is the heart?", 10)]
    positions = {"A": (250, y + 40), "B": (330, y + 80), "C": (250, y + 120), "D": (170, y + 80)}
    items += [(x, yy, letter, 10) for letter, (x, yy) in positions.items()]
    return items


def _letters_at(doc: pymupdf.Document, ob: ms.OptionBoxes) -> dict[str, str]:
    page = doc[ob.page]
    return {
        c: str(page.get_text("text", clip=pymupdf.Rect(*b)).strip()) for c, b in ob.boxes.items()
    }


def test_locates_every_layout_and_names_the_layout() -> None:
    doc = _doc(
        [
            *_column(1, 80),
            *_table_rows(2, 220),
            *_row_of_four(3, 360),
            *_grid(4, 440),
            *_around_a_diagram(5, 520),
        ]
    )
    found = ms.locate_options(doc, first=1, last=5)
    assert {q: ob.layout for q, ob in found.items()} == {
        "1": "column",
        "2": "column",
        "3": "row",
        "4": "grid",
        "5": "scatter",
    }
    for ob in found.values():
        assert _letters_at(doc, ob) == {c: c for c in "ABCD"}


def test_table_row_letters_are_found_between_the_table_cells() -> None:
    doc = _doc(_table_rows(1, 80))
    ob = ms.locate_options(doc, first=1, last=1)["1"]
    xs = {round(b[0]) for b in ob.boxes.values()}
    assert len(xs) == 1
    ys = [ob.boxes[c][1] for c in "ABCD"]
    assert ys == sorted(ys)
    assert all(b[2] < 120 for b in ob.boxes.values())  # the letter column, left of the cells


def test_default_call_still_wants_forty_questions() -> None:
    doc = _doc(_column(1, 80))
    with pytest.raises(ValueError, match="found 1 of 40 question numbers"):
        ms.locate_options(doc)


def test_a_question_with_a_missing_option_letter_fails_loudly() -> None:
    items = [i for i in _column(1, 80) if i[2] != "C"]
    doc = _doc(items)
    with pytest.raises(ms.OptionGeometryError, match=r"option letters not found for questions 1\b"):
        ms.locate_options(doc, first=1, last=1)


def test_options_too_close_for_a_mark_to_stay_on_one_letter_fail_loudly() -> None:
    doc = _doc(_column(1, 80, step=10.0, size=7.0))
    with pytest.raises(ms.OptionGeometryError, match=r"question 1.*mark"):
        ms.locate_options(doc, first=1, last=1)


def test_overlapping_option_boxes_fail_loudly() -> None:
    doc = _doc(_column(1, 80, step=9.0, size=10.0))
    with pytest.raises(ms.OptionGeometryError, match=r"question 1.*overlap"):
        ms.locate_options(doc, first=1, last=1)


def test_a_located_box_that_is_not_letter_sized_fails_loudly() -> None:
    doc = _doc(_column(1, 80, step=60.0, size=40.0))
    with pytest.raises(ms.OptionGeometryError, match=r"question 1.*letter"):
        ms.locate_options(doc, first=1, last=1)


def test_the_error_lists_every_bad_question_not_just_the_first() -> None:
    items = [
        *[i for i in _column(1, 80) if i[2] != "B"],
        *[i for i in _column(2, 300) if i[2] != "D"],
    ]
    doc = _doc(items)
    with pytest.raises(ms.OptionGeometryError, match=r"questions 1, 2"):
        ms.locate_options(doc, first=1, last=2)


# -- real pages (shortened copies of real question papers) ----------------------------


def _slice(name: str, page_index: int) -> pymupdf.Document:
    if not QP_DIR:
        pytest.skip("LEMELY_LAUNCH_QP_DIR is not set")
    path = Path(QP_DIR) / name.split("_")[0] / f"{name}.pdf"
    if not path.exists():
        pytest.skip(f"{path} not found")
    with pymupdf.open(path) as src:
        out = pymupdf.open()
        out.insert_pdf(src, from_page=page_index, to_page=page_index)
    return out


def test_real_0610_page_with_text_and_table_row_options() -> None:
    doc = _slice("0610_s25_qp_12", 3)  # questions 8, 9 and 10 (10 is a table)
    found = ms.locate_options(doc, first=8, last=10)
    assert {q: ob.layout for q, ob in found.items()} == {
        "8": "column",
        "9": "column",
        "10": "column",
    }
    for ob in found.values():
        assert _letters_at(doc, ob) == {c: c for c in "ABCD"}
    table = found["10"]
    # The letter sits inside the table's first cell, with no other word to its left: a tick or
    # cross written beside it has room.
    assert table.gutter["A"] >= 14.0
    assert table.boxes["A"][0] > found["9"].boxes["A"][0]  # indented against the text questions


def test_real_5070_page_with_two_tables_and_a_row_of_four() -> None:
    doc = _slice("5070_s24_qp_12", 2)  # questions 6, 7 and 8
    found = ms.locate_options(doc, first=6, last=8)
    assert {q: ob.layout for q, ob in found.items()} == {
        "6": "column",
        "7": "row",
        "8": "column",
    }
    for ob in found.values():
        assert _letters_at(doc, ob) == {c: c for c in "ABCD"}


def test_real_0610_page_with_options_around_a_diagram() -> None:
    doc = _slice("0610_w21_qp_11", 7)  # questions 18, 19 and 20
    found = ms.locate_options(doc, first=18, last=20)
    assert found["19"].layout == "scatter"
    for ob in found.values():
        assert _letters_at(doc, ob) == {c: c for c in "ABCD"}


# --------------------------------------------------------------------------------------
# Staging question papers from local directories
# --------------------------------------------------------------------------------------


def _blank_pdf(path: Path, pages: int = 8) -> None:
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page(width=595, height=842)
    doc.save(str(path))


def _tiny_plan(stem: str) -> ms.PaperPlan:
    return ms.PaperPlan(stem, "scanner-clean", "black", "circle", 0.7, 1, 0, 1)


def test_stage_copies_the_plans_papers_from_the_first_directory_that_has_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        ms.PLAN_SETS, "tiny", (_tiny_plan("0610_m25_12"), _tiny_plan("5070_s20_11"))
    )
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    _blank_pdf(one / "5070_s20_qp_11.pdf")
    _blank_pdf(two / "0610_m25_qp_12.pdf")
    _blank_pdf(two / "5070_s20_qp_11.pdf", pages=9)  # later directory: ignored
    dest = tmp_path / "staged"
    assert ms.cmd_stage("tiny", [one, two], dest) == 0
    assert sorted(p.name for p in dest.glob("*.pdf")) == [
        "0610_m25_qp_12.pdf",
        "5070_s20_qp_11.pdf",
    ]
    with pymupdf.open(dest / "5070_s20_qp_11.pdf") as copied:
        assert copied.page_count == 8
    manifest = (dest / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines()
    assert len(manifest) == 2
    for line in manifest:
        digest, name = line.split("  ")
        assert hashlib.sha256((dest / name).read_bytes()).hexdigest() == digest


def test_stage_refuses_a_missing_paper_and_a_dirty_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(ms.PLAN_SETS, "tiny", (_tiny_plan("0610_m25_12"),))
    src = tmp_path / "src"
    src.mkdir()
    assert ms.cmd_stage("tiny", [src], tmp_path / "staged") == 2
    assert not (tmp_path / "staged").exists() or not any((tmp_path / "staged").iterdir())
    _blank_pdf(src / "0610_m25_qp_12.pdf")
    used = tmp_path / "used"
    used.mkdir()
    (used / "x").write_text("x")
    assert ms.cmd_stage("tiny", [src], used) == 2


def test_stage_refuses_a_file_that_is_not_a_plausible_paper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(ms.PLAN_SETS, "tiny", (_tiny_plan("0610_m25_12"),))
    src = tmp_path / "src"
    src.mkdir()
    (src / "0610_m25_qp_12.pdf").write_bytes(b"<html>not a pdf</html>")
    assert ms.cmd_stage("tiny", [src], tmp_path / "staged") == 2


def test_the_launch_plan_sets_have_no_web_fetch(tmp_path: Path) -> None:
    assert ms.main(["fetch", "--plan-set", "launch-dev", "--dest", str(tmp_path / "x")]) == 2


# --------------------------------------------------------------------------------------
# End to end on a synthetic forty-question paper
# --------------------------------------------------------------------------------------


def _forty_question_pdf(path: Path, drop: tuple[int, str] | None = None) -> None:
    """Ten pages, four questions each, options in a column; ``drop`` removes one option letter."""
    pages: list[list[Item]] = []
    for p in range(10):
        items: list[Item] = [(290, 40, str(p + 1), 10)]
        for slot in range(4):
            n = p * 4 + slot + 1
            column = _column(n, 80 + slot * 180)
            if drop is not None and drop[0] == n:
                column = [i for i in column if i[2] != drop[1]]
            items += column
        pages.append(items)
    doc = _doc(*pages)
    doc.save(str(path))


@pytest.fixture
def forty(tmp_path: Path) -> tuple[Path, Path]:
    pdfs, schemes = tmp_path / "pdfs", tmp_path / "schemes"
    pdfs.mkdir()
    schemes.mkdir()
    _forty_question_pdf(pdfs / "0610_w21_qp_11.pdf")
    _write_scheme(schemes, "0610_w21_11")
    return pdfs, schemes


def _run(
    forty: tuple[Path, Path],
    out: Path,
    monkeypatch: pytest.MonkeyPatch,
    *extra: str,
    profile: str = "scanner-clean",
) -> int:
    plan = ms.PaperPlan("0610_w21_11", profile, "blue", "tick", 0.7, 2, 1, 3)
    monkeypatch.setitem(ms.PLAN_SETS, "tiny", (plan,))
    pdfs, schemes = forty
    return ms.main(
        [
            "generate",
            "--plan-set",
            "tiny",
            "--pdfs",
            str(pdfs),
            "--scheme-dir",
            str(schemes),
            "--out",
            str(out),
            "--seed",
            "7",
            *extra,
        ]
    )


def _rows(out: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in (out / "truth.jsonl").read_text(encoding="utf-8").splitlines()]


def test_generate_records_truth_against_the_scheme_key(
    forty: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "out"
    assert _run(forty, out, monkeypatch) == 0
    rows = _rows(out)
    assert [int(r["question_id"]) for r in rows] == list(range(1, 41))
    assert {r["key"] for r in rows} <= set("ABCD")
    assert all(r["key"] == "ABCD"[int(r["question_id"]) % 4] for r in rows)
    assert sum(r["status"] == "blank" for r in rows) == 2
    assert sum(r["status"] == "double" for r in rows) == 1
    assert sum(r["status"] == "changed" for r in rows) == 3
    assert (out / "0610_w21_11.pdf").exists()
    assert "geometry.json" not in {p.name for p in out.iterdir()}


def _stable(path: Path) -> bytes:
    """A file's bytes; a PDF's random trailer ``/ID`` (MuPDF draws a new one per save) blanked."""
    data = path.read_bytes()
    if path.suffix == ".pdf":
        data = re.sub(rb"/ID\s*\[[^\]]*\]", b"/ID[]", data)
    return data


def test_generate_is_deterministic_for_a_fixed_seed(
    forty: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a", "b"):
        assert _run(forty, tmp_path / name, monkeypatch, profile="phone-mild") == 0
    first = sorted(
        p.relative_to(tmp_path / "a") for p in (tmp_path / "a").rglob("*") if p.is_file()
    )
    second = sorted(
        p.relative_to(tmp_path / "b") for p in (tmp_path / "b").rglob("*") if p.is_file()
    )
    assert first == second
    for rel in first:
        assert _stable(tmp_path / "a" / rel) == _stable(tmp_path / "b" / rel), rel


def test_generate_can_write_a_geometry_report(
    forty: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, report = tmp_path / "out", tmp_path / "geometry.json"
    assert _run(forty, out, monkeypatch, "--geometry-report", str(report)) == 0
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["0610_w21_11"]["layouts"] == {"column": 40}
    assert data["0610_w21_11"]["scatter_questions"] == []


def test_generate_stops_loudly_when_a_question_cannot_be_located(
    forty: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdfs, _schemes = forty
    _forty_question_pdf(pdfs / "0610_w21_qp_11.pdf", drop=(17, "C"))
    with pytest.raises(
        ms.OptionGeometryError, match=r"option letters not found for questions 17\b"
    ):
        _run(forty, tmp_path / "out", monkeypatch)
    assert not (tmp_path / "out" / "0610_w21_11.pdf").exists()


def test_the_generator_picks_defaults_for_each_plan_set(
    forty: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, int] = {}

    def fake_generate(
        pdfs: Path,
        out: Path,
        seed: int,
        only: list[str] | None,
        **kwargs: Any,
    ) -> int:
        seen["seed"] = seed
        return 0

    monkeypatch.setattr(ms, "cmd_generate", fake_generate)
    pdfs, schemes = forty
    base = [
        "generate",
        "--pdfs",
        str(pdfs),
        "--out",
        str(tmp_path / "o"),
        "--scheme-dir",
        str(schemes),
    ]
    assert ms.main([*base, "--plan-set", "launch-dev"]) == 0
    assert seen["seed"] == ms.launch_seed("dev")
    assert ms.main([*base, "--plan-set", "launch-holdout"]) == 0
    assert seen["seed"] == ms.launch_seed("holdout")
    assert ms.main(["generate", "--pdfs", str(pdfs), "--out", str(tmp_path / "o")]) == 0
    assert seen["seed"] == 20261204


def test_random_is_not_used_for_the_selection() -> None:
    # The selection is a pure function of the stems: shuffling the input changes nothing.
    shuffled = list(CHECKED)
    random.Random(1).shuffle(shuffled)
    assert ms.select_launch_papers(shuffled) == ms.select_launch_papers(CHECKED)
