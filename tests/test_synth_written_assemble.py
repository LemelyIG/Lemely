"""Assembling a paper's scan from response specs (plan task T7; sections 3.5, 5.4, 7, 11.3).

The question paper is a small fake built in the test with PyMuPDF (a text layer, dotted answer
rules, a printed unit and a leaf that continues on the next page); its leaves come from the real
geometry stage. Ink is found by differencing the scan against a plain render of the same page, so
a block can neither leave its region nor land on a page it was not given.
"""

from __future__ import annotations

import dataclasses
import io
import json
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import fitz
import numpy as np
import pytest
from PIL import Image

from scripts.mall_smoke import make_synthetic as m
from scripts.synth_written import assemble, award, capture
from scripts.synth_written.geometry import LeafGeometry, Region, locate_leaves
from scripts.synth_written.hw.persona import make_persona

if TYPE_CHECKING:
    from collections.abc import Callable

STEM = "0625_s23_42"
TARIFFS = {"1": 3, "2": 2, "3": 4}
PERSONA = make_persona("w01", 7)
DOTS = "." * 90


def _make_qp(path: Path, art: Callable[[fitz.Page], None] | None = None) -> None:
    doc = fitz.open()
    one = doc.new_page(width=600, height=800)
    if art is not None:
        art(one)
    one.insert_text((40, 60), "1")
    one.insert_text((90, 60), "A trolley of mass 0.16 kg is pushed.")
    one.insert_text((90, 80), "Calculate the force on it.")
    one.insert_text((95, 240), "F =")
    one.insert_text((125, 240), "." * 60)
    one.insert_text((400, 240), "N")
    one.insert_text((530, 240), "[3]")
    one.insert_text((40, 300), "2")
    one.insert_text((90, 300), "Explain why the ball stops.")
    for y in (360, 385, 410):
        one.insert_text((90, y), DOTS)
    one.insert_text((530, 410), "[2]")
    one.insert_text((40, 560), "3")
    one.insert_text((90, 560), "Describe the energy changes.")
    for y in (640, 665, 690):
        one.insert_text((90, y), DOTS)
    two = doc.new_page(width=600, height=800)
    for y in (100, 125, 150):
        two.insert_text((90, y), DOTS)
    two.insert_text((530, 150), "[4]")
    doc.save(path)
    doc.close()


@pytest.fixture(scope="module")
def qp(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[LeafGeometry]]:
    path = tmp_path_factory.mktemp("qp") / "paper.pdf"
    _make_qp(path)
    return path, locate_leaves(path, TARIFFS)


def _specs() -> dict[str, dict[str, Any]]:
    return {
        "1": {
            "leaf_id": "1",
            "class": "full",
            "blocks": [
                {"region": "working", "lines": ["F = m v / t", "= 0.16 x 18 / 0.12"]},
                {"region": "unit_line", "text": "24"},
            ],
        },
        "2": {
            "leaf_id": "2",
            "class": "full",
            "blocks": [{"region": "answer", "text": "the ball loses energy to friction"}],
        },
        "3": {"leaf_id": "3", "class": "blank", "blocks": []},
    }


def _paper(
    qp_pdf: Path,
    leaves: list[LeafGeometry],
    specs: dict[str, dict[str, Any]] | None = None,
    *,
    profile: str = "scanner-clean",
    seed: int = 11,
    stem: str = STEM,
) -> assemble.PaperInput:
    return assemble.PaperInput(
        stem=stem,
        qp_pdf=qp_pdf,
        leaves=leaves,
        specs=_specs() if specs is None else specs,
        persona=PERSONA,
        profile=profile,
        seed=seed,
    )


def _scan_pages(path: Path) -> list[np.ndarray]:
    pages = []
    with fitz.open(path) as doc:
        for page in doc:
            (xref,) = (image[0] for image in page.get_images())
            jpeg = doc.extract_image(xref)["image"]
            pages.append(np.asarray(Image.open(io.BytesIO(jpeg)).convert("RGB"), dtype=int))
    return pages


def _plain_pages(qp_pdf: Path, dpi: int) -> list[np.ndarray]:
    with fitz.open(qp_pdf) as doc:
        return [np.asarray(m.render_page(page, dpi), dtype=int) for page in doc]


def _diff(scan: np.ndarray, plain: np.ndarray) -> np.ndarray:
    return np.abs(scan - plain).sum(axis=2) > 200


def _box_px(box, dpi: int, pad: float = 0.0) -> tuple[int, int, int, int]:
    k = dpi / 72.0
    return (
        int((box[0] - pad) * k),
        int((box[1] - pad) * k),
        int((box[2] + pad) * k) + 1,
        int((box[3] + pad) * k) + 1,
    )


def _ink_in(mask: np.ndarray, box, dpi: int, pad: float = 0.0) -> int:
    x0, y0, x1, y1 = _box_px(box, dpi, pad)
    return int(mask[max(y0, 0) : y1, max(x0, 0) : x1].sum())


def _leaf(leaves: list[LeafGeometry], leaf_id: str) -> LeafGeometry:
    return next(leaf for leaf in leaves if leaf.leaf_id == leaf_id)


# ----------------------------------------------------------------------------- compositing


def test_ink_lands_in_the_leaf_regions_and_nowhere_else(qp, tmp_path: Path):
    path, leaves = qp
    result = assemble.assemble_paper(_paper(path, leaves), tmp_path)
    dpi = capture.render_dpi("scanner-clean")
    scan = _scan_pages(result.path)
    plain = _plain_pages(path, dpi)
    masks = [_diff(s, p) for s, p in zip(scan, plain, strict=True)]
    assert not masks[1].any(), "page 2 carries no answer, so it must be untouched"
    used = [r for leaf_id in ("1", "2") for r in _leaf(leaves, leaf_id).regions if r.page == 1]
    for region in used:
        if region.kind in ("working", "unit_line", "answer"):
            assert _ink_in(masks[0], region.bbox, dpi, pad=8.0) > 50, region.kind
    covered = np.zeros_like(masks[0])
    for region in used:
        x0, y0, x1, y1 = _box_px(region.bbox, dpi, pad=10.0)
        covered[max(y0, 0) : y1, max(x0, 0) : x1] = True
    assert not (masks[0] & ~covered).any(), "ink outside every region of the leaves answered"
    blank_leaf = _leaf(leaves, "3")
    for region in blank_leaf.regions:
        if region.page == 1:
            assert _ink_in(masks[0], region.bbox, dpi, pad=0.0) == 0


def test_the_scan_keeps_every_question_page_and_its_size(qp, tmp_path: Path):
    path, leaves = qp
    result = assemble.assemble_paper(_paper(path, leaves), tmp_path)
    assert result.pages == 2
    with fitz.open(path) as src, fitz.open(result.path) as scan:
        assert scan.page_count == src.page_count
        for n in range(src.page_count):
            a, b = src[n], scan[n]
            assert (a.rect.width, a.rect.height) == (b.rect.width, b.rect.height)


def test_leaf_records_name_the_pages_inked(qp, tmp_path: Path):
    path, leaves = qp
    result = assemble.assemble_paper(_paper(path, leaves), tmp_path)
    by_leaf = {record.leaf_id: record for record in result.leaves}
    assert set(by_leaf) == {"1", "2", "3"}
    assert by_leaf["1"].pages == (1,)
    assert by_leaf["1"].continued_to is None
    assert by_leaf["3"].pages == ()
    assert by_leaf["3"].blocks == 0


def test_a_leaf_without_a_spec_or_a_spec_without_a_leaf_is_refused(qp, tmp_path: Path):
    path, leaves = qp
    missing = {k: v for k, v in _specs().items() if k != "2"}
    with pytest.raises(assemble.AssemblyError, match=r"no response spec.*'2'"):
        assemble.assemble_paper(_paper(path, leaves, missing), tmp_path)
    extra = {**_specs(), "9": {"leaf_id": "9", "class": "blank", "blocks": []}}
    with pytest.raises(assemble.AssemblyError, match=r"no leaf.*'9'"):
        assemble.assemble_paper(_paper(path, leaves, extra), tmp_path)


def test_text_that_would_land_on_printed_text_is_refused(qp, tmp_path: Path):
    path, leaves = qp
    # the unit line's printed prefix "F =" sits just left of the rule; a long answer cannot start
    # there, but a working line forced over the stem text can: shrink the working band onto it
    leaf = _leaf(leaves, "1")
    work = next(r for r in leaf.regions if r.kind == "working")
    crowded = LeafGeometry(
        "1",
        leaf.page,
        leaf.tariff,
        tuple(
            r if r is not work else type(r)("working", 1, (90.0, 55.0, 526.0, 120.0))
            for r in leaf.regions
        ),
    )
    others = [crowded if lf.leaf_id == "1" else lf for lf in leaves]
    with pytest.raises(assemble.AssemblyError, match="printed text"):
        assemble.assemble_paper(_paper(path, others), tmp_path)


# ----------------------------------------------------------------------------- degradation


def test_the_build_is_deterministic_in_the_seed(qp, tmp_path: Path):
    path, leaves = qp
    first = assemble.assemble_paper(_paper(path, leaves, profile="phone-mild"), tmp_path / "a")
    again = assemble.assemble_paper(_paper(path, leaves, profile="phone-mild"), tmp_path / "b")
    other = assemble.assemble_paper(
        _paper(path, leaves, profile="phone-mild", seed=12), tmp_path / "c"
    )
    assert first.path.read_bytes() == again.path.read_bytes()
    assert first.path.read_bytes() != other.path.read_bytes()
    assert first.sha256 == again.sha256 != other.sha256


@pytest.mark.parametrize("profile", ["phone-mild", "phone-moderate"])
def test_phone_profiles_distort_each_page_and_record_it(qp, tmp_path: Path, profile: str):
    path, leaves = qp
    result = assemble.assemble_paper(_paper(path, leaves, profile=profile), tmp_path)
    records = result.page_records
    assert [r["page"] for r in records] == [1, 2]
    assert all(r["dpi"] == capture.render_dpi(profile) for r in records)
    assert all(abs(r["rotation_deg"]) > 0 for r in records)
    assert records[0]["rotation_deg"] != records[1]["rotation_deg"]
    clean = assemble.assemble_paper(_paper(path, leaves), tmp_path / "clean")
    assert all(r["rotation_deg"] == 0 for r in clean.page_records)


def test_phone_rough_and_unknown_profiles_are_refused(qp, tmp_path: Path):
    path, leaves = qp
    for bad in ("phone-rough", "bogus"):
        with pytest.raises(ValueError, match="profile"):
            assemble.assemble_paper(_paper(path, leaves, profile=bad), tmp_path)


# ----------------------------------------------------------------------------- image-only


def _poppler(tool: str) -> str:
    found = shutil.which(tool)
    assert found, f"{tool} (poppler-utils) is needed to check the scan like a reader would"
    return found


def _pdftotext_chars(path: Path) -> int:
    out = subprocess.run(  # noqa: S603 - fixed tool, a path we made
        [_poppler("pdftotext"), str(path), "-"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    return len("".join(out.split()))


def test_the_scan_is_image_only_by_pymupdf_and_pdftotext(qp, tmp_path: Path):
    path, leaves = qp
    assert capture.text_characters(path) > 0, "the fake question paper has a text layer"
    result = assemble.assemble_paper(_paper(path, leaves, profile="phone-mild"), tmp_path)
    assert capture.text_characters(result.path) == 0
    assert _pdftotext_chars(result.path) == 0
    assemble.verify_scan(result.path)


def test_the_scan_pdf_has_empty_metadata(qp, tmp_path: Path):
    path, leaves = qp
    result = assemble.assemble_paper(_paper(path, leaves), tmp_path)
    with fitz.open(result.path) as doc:
        meta = {k: v for k, v in (doc.metadata or {}).items() if k not in ("format", "encryption")}
        assert all(not v for v in meta.values()), meta
        assert not doc.xref_xml_metadata()
    info = subprocess.run(  # noqa: S603 - fixed tool, a path we made
        [_poppler("pdfinfo"), str(result.path)],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    for key in ("Title", "Author", "Subject", "Keywords", "Creator", "Producer", "CreationDate"):
        assert not any(line.startswith(f"{key}:") for line in info.splitlines()), key
    assert "Metadata Stream: no" in info


def test_verify_scan_refuses_text_layers_and_metadata(tmp_path: Path):
    texty = tmp_path / "texty.pdf"
    with fitz.open() as doc:
        doc.new_page().insert_text((50, 50), "mark scheme")
        doc.save(texty)
    with pytest.raises(assemble.AssemblyError, match="extractable text"):
        assemble.verify_scan(texty)
    titled = tmp_path / "titled.pdf"
    with fitz.open() as doc:
        doc.new_page()
        doc.set_metadata({"title": "response class full, 80/80"})
        doc.save(titled)
    with pytest.raises(assemble.AssemblyError, match="metadata"):
        assemble.verify_scan(titled)


def test_scan_names_are_the_bare_paper_stem(qp, tmp_path: Path):
    path, leaves = qp
    result = assemble.assemble_paper(_paper(path, leaves), tmp_path)
    assert result.path == tmp_path / f"{STEM}.pdf"
    assert sorted(p.name for p in tmp_path.iterdir()) == [f"{STEM}.pdf"]
    for bad in (f"{STEM}_full", f"{STEM}_80of80", "scan_blue", "0625_s23_42.pdf"):
        with pytest.raises(ValueError, match="stem"):
            assemble.assemble_paper(_paper(path, leaves, stem=bad), tmp_path / "x")


def test_a_refused_build_leaves_no_scan_behind(qp, tmp_path: Path):
    path, leaves = qp
    bad = _specs()
    bad["2"]["blocks"] = [{"region": "answer", "text": _text(18)}]  # 4 rows, 3 rules, no spill
    assemble.spec_sha256(bad["2"])
    with pytest.raises(assemble.AssemblyError, match="does not fit"):
        assemble.assemble_paper(_paper(path, leaves, bad), tmp_path)
    assert list(tmp_path.iterdir()) == []


# ----------------------------------------------------------------------------- overflow


def _regions_cover(mask: np.ndarray, leaf: LeafGeometry, page: int, dpi: int) -> bool:
    """True when every inked pixel of ``mask`` lies in a region of ``leaf`` on ``page``."""
    covered = np.zeros_like(mask)
    for region in leaf.regions:
        if region.page == page:
            x0, y0, x1, y1 = _box_px(region.bbox, dpi, pad=10.0)
            covered[max(y0, 0) : y1, max(x0, 0) : x1] = True
    return not (mask & ~covered).any()


def _overflow_specs(*blocks: dict[str, Any], strikes: tuple[dict[str, Any], ...] = ()):
    specs = _specs()
    specs["3"] = {"leaf_id": "3", "class": "overflow", "blocks": list(blocks), "strikes": strikes}
    assemble.spec_sha256(specs["3"])  # the award engine must accept the shape that is inked
    return specs


_ANSWER = (
    "the ball slows down because friction does work on it "
    "and energy is transferred to the surroundings as heat"
)


def _text(words: int) -> str:
    """An answer of ``words`` words; at this width 14 fit the 3 rules of leaf 3 and 18 do not."""
    return " ".join((_ANSWER.split() * 4)[:words])


def _flat(record: assemble.LeafRecord) -> list[str]:
    return [line for block in record.placed for line in block.lines]


def test_a_working_block_too_tall_for_its_band_continues_on_the_next_page(qp, tmp_path: Path):
    path, leaves = qp
    lines = [f"step {n}: m v / t = {n}" for n in range(1, 8)]
    specs = _overflow_specs({"region": "working", "lines": lines})
    result = assemble.assemble_paper(_paper(path, leaves, specs), tmp_path)
    record = next(r for r in result.leaves if r.leaf_id == "3")
    assert record.pages == (1, 2)
    assert record.continued_to == 2
    assert _flat(record) == lines  # nothing lost, nothing reordered
    first, second = record.placed
    assert (first.page, second.page) == (1, 2)
    assert 1 <= len(first.lines) < len(lines) and len(second.lines) >= 1
    dpi = capture.render_dpi("scanner-clean")
    scan, plain = _scan_pages(result.path), _plain_pages(path, dpi)
    masks = [_diff(s, p) for s, p in zip(scan, plain, strict=True)]
    leaf = _leaf(leaves, "3")
    band1 = next(r for r in leaf.regions if r.kind == "working" and r.page == 1)
    band2 = next(r for r in leaf.regions if r.kind == "working" and r.page == 2)
    assert _ink_in(masks[0], band1.bbox, dpi, pad=4.0) > 50
    assert _ink_in(masks[1], band2.bbox, dpi, pad=4.0) > 50
    assert _regions_cover(masks[1], leaf, 2, dpi)


def test_an_answer_with_more_rows_than_rules_continues_on_the_next_pages_rules(qp, tmp_path: Path):
    path, leaves = qp
    text = _text(18)
    specs = _overflow_specs({"region": "answer", "text": text})
    result = assemble.assemble_paper(_paper(path, leaves, specs), tmp_path)
    record = next(r for r in result.leaves if r.leaf_id == "3")
    first, second = record.placed
    assert (first.page, second.page) == (1, 2)
    assert (first.rows, second.rows) == (3, 1)  # the head fills the 3 rules, the rest carries on
    assert " ".join(_flat(record)).split() == text.split()  # every word, once, in order
    assert record.continued_to == 2 and record.spilled
    dpi = capture.render_dpi("scanner-clean")
    scan, plain = _scan_pages(result.path), _plain_pages(path, dpi)
    masks = [_diff(s, p) for s, p in zip(scan, plain, strict=True)]
    leaf = _leaf(leaves, "3")
    second_rules = next(r for r in leaf.regions if r.kind == "answer" and r.page == 2)
    assert _ink_in(masks[1], second_rules.bbox, dpi, pad=4.0) > 50
    assert _regions_cover(masks[1], leaf, 2, dpi)


def test_an_answer_beside_a_printed_unit_that_runs_over_stops_the_build(qp, tmp_path: Path):  # A3
    # The geometry makes a region ``unit_line`` only when it has a printed unit, so this is the
    # shape of a real unit line. The end of the answer belongs next to its unit, never a page on.
    path, leaves = qp
    as_unit = tuple(
        dataclasses.replace(r, kind="unit_line", printed_unit="J" if r.page == 1 else None)
        if r.kind == "answer"
        else r
        for r in _leaf(leaves, "3").regions
    )
    specs = _overflow_specs({"region": "unit_line", "text": _text(18)})
    with pytest.raises(assemble.AssemblyError, match=r"leaf 3.*does not fit"):
        assemble.assemble_paper(_paper(path, _leaf3_with(leaves, regions=as_unit), specs), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_a_struck_answer_is_struck_on_both_halves_of_the_split(qp, tmp_path: Path):
    path, leaves = qp
    strikes = ({"block": 0, "line": 0, "kind": "single"},)
    specs = _overflow_specs({"region": "answer", "text": _text(18)}, strikes=strikes)
    result = assemble.assemble_paper(_paper(path, leaves, specs), tmp_path)
    first, second = next(r for r in result.leaves if r.leaf_id == "3").placed
    assert first.strikes == ((0, "single"),)
    assert second.strikes == ((0, "single"),)


@pytest.mark.parametrize("seed", range(1, 9))
def test_a_struck_answer_with_no_kind_is_struck_alike_on_both_halves(
    qp, tmp_path: Path, seed: int
):  # A6
    path, leaves = qp
    kindless = ({"block": 0, "line": 0},)
    specs = _overflow_specs({"region": "answer", "text": _text(18)}, strikes=kindless)
    result = assemble.assemble_paper(_paper(path, leaves, specs, seed=seed), tmp_path)
    first, second = next(r for r in result.leaves if r.leaf_id == "3").placed
    ((_, kind),) = first.strikes
    assert kind in ("single", "double", "scribble")
    assert second.strikes == ((0, kind),)  # one answer, one way of crossing it out


def test_a_strike_follows_its_line_across_a_working_split(qp, tmp_path: Path):
    path, leaves = qp
    steps = [f"step {n}: m v / t = {n}" for n in range(1, 8)]
    strikes = (
        {"block": 0, "line": 6, "kind": "single"},
        {"block": 0, "line": 0, "kind": "double"},
        {"block": 1, "line": 0, "kind": "single"},  # the answer block after the one that splits
    )
    specs = _overflow_specs(
        {"region": "working", "lines": steps},
        {"region": "answer", "text": "heat"},
        strikes=strikes,
    )
    result = assemble.assemble_paper(_paper(path, leaves, specs), tmp_path)
    first, second, answer = next(r for r in result.leaves if r.leaf_id == "3").placed
    assert [first.page, second.page, answer.page] == [1, 2, 1]
    assert first.strikes == ((0, "double"),)
    assert second.strikes == ((len(second.lines) - 1, "single"),)
    assert answer.strikes == ((0, "single"),)


def test_a_split_never_changes_the_spec_it_was_given(qp, tmp_path: Path):
    path, leaves = qp
    specs = _overflow_specs(
        {"region": "working", "lines": [f"step {n}: m v / t = {n}" for n in range(1, 8)]},
        {"region": "answer", "text": _text(18)},
        strikes=({"block": 1, "line": 0, "kind": "single"},),
    )
    before = json.dumps(specs, sort_keys=True)
    assemble.assemble_paper(_paper(path, leaves, specs), tmp_path)
    assert json.dumps(specs, sort_keys=True) == before


def test_a_block_that_fits_is_not_split(qp, tmp_path: Path):
    path, leaves = qp
    result = assemble.assemble_paper(_paper(path, leaves), tmp_path)
    record = next(r for r in result.leaves if r.leaf_id == "2")
    assert len(record.placed) == 1
    assert record.continued_to is None


def test_overflow_with_nowhere_to_continue_stops_the_build(qp, tmp_path: Path):
    path, leaves = qp
    specs = _specs()
    specs["1"]["blocks"][0] = {"region": "working", "lines": [f"line {n}" for n in range(30)]}
    with pytest.raises(assemble.AssemblyError, match=r"leaf 1.*does not fit"):
        assemble.assemble_paper(_paper(path, leaves, specs), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_overflow_that_the_continuation_cannot_hold_either_stops_the_build(qp, tmp_path: Path):
    path, leaves = qp
    specs = _overflow_specs({"region": "answer", "text": _text(40)})  # 8 rows, 6 rules in all
    with pytest.raises(assemble.AssemblyError, match=r"leaf 3.*does not fit"):
        assemble.assemble_paper(_paper(path, leaves, specs), tmp_path)


def test_a_spill_leaves_no_half_inked_first_attempt_behind(qp, tmp_path: Path):
    path, leaves = qp
    spilled = assemble.assemble_paper(
        _paper(path, leaves, _overflow_specs({"region": "answer", "text": _text(18)})),
        tmp_path / "a",
    )
    (head, _tail) = (b.lines[0] for b in next(r for r in spilled.leaves if r.leaf_id == "3").placed)
    head_only = assemble.assemble_paper(
        _paper(path, leaves, _overflow_specs({"region": "answer", "text": head})), tmp_path / "b"
    )
    # page 1 of the spilled build is exactly the head that fits, inked once
    assert np.array_equal(_scan_pages(spilled.path)[0], _scan_pages(head_only.path)[0])
    assert not np.array_equal(_scan_pages(spilled.path)[1], _scan_pages(head_only.path)[1])


# ----------------------------------------------------------------------------- drawn blocks


def _with_grid(leaves: list[LeafGeometry]) -> list[LeafGeometry]:
    grid = type(leaves[0].regions[0])("grid", 2, (60.0, 300.0, 400.0, 600.0))
    return [
        LeafGeometry(lf.leaf_id, lf.page, lf.tariff, (*lf.regions, grid), lf.continued_to)
        if lf.leaf_id == "3"
        else lf
        for lf in leaves
    ]


GRID_BLOCK = {"region": "grid", "measures": {"max_offset_squares": 0.2}, "lines": []}


def test_a_drawn_block_without_a_painter_is_refused(qp, tmp_path: Path):
    path, leaves = qp
    specs = _overflow_specs(GRID_BLOCK)
    with pytest.raises(assemble.AssemblyError, match=r"no painter.*grid.*leaf 3"):
        assemble.assemble_paper(_paper(path, _with_grid(leaves), specs), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_a_painter_gets_the_leafs_region_a_seeded_context_and_its_measures_are_recorded(
    qp, tmp_path: Path
):
    path, leaves = qp
    calls: list[tuple[Any, Any, Any]] = []

    def painter(ctx, region, block):
        calls.append((ctx, region, block))
        x0, y0, x1, y1 = _box_px(region.bbox, ctx.dpi)
        ctx.canvas.paste((0, 0, 0), (x0 + 20, y0 + 20, x1 - 20, y0 + 40))
        return assemble.Drawn((), {"max_offset_squares": 0.2})

    specs = _overflow_specs(GRID_BLOCK, {"region": "working", "lines": ["y = m x + c"]})
    result = assemble.assemble_paper(
        _paper(path, _with_grid(leaves), specs), tmp_path, painters={"grid": painter}
    )
    ((ctx, region, block),) = calls
    assert region.kind == "grid" and region.page == 2
    assert ctx.dpi == capture.render_dpi("scanner-clean") and ctx.persona is PERSONA
    assert block["measures"] == {"max_offset_squares": 0.2}
    record = next(r for r in result.leaves if r.leaf_id == "3")
    assert record.drawn == ({"max_offset_squares": 0.2},)
    dpi = ctx.dpi
    mask2 = _diff(_scan_pages(result.path)[1], _plain_pages(path, dpi)[1])
    assert _ink_in(mask2, region.bbox, dpi) > 500
    again = assemble.assemble_paper(
        _paper(path, _with_grid(leaves), specs), tmp_path / "again", painters={"grid": painter}
    )
    assert again.sha256 == result.sha256
    assert calls[0][0].seed == calls[1][0].seed


def test_a_painter_that_fails_leaves_no_scan_and_names_the_leaf(qp, tmp_path: Path):
    path, leaves = qp

    def broken(ctx, region, block):
        raise ValueError("cannot draw")

    specs = _overflow_specs(GRID_BLOCK)
    with pytest.raises(assemble.AssemblyError, match=r"leaf 3.*cannot draw"):
        assemble.assemble_paper(
            _paper(path, _with_grid(leaves), specs), tmp_path, painters={"grid": broken}
        )
    assert list(tmp_path.iterdir()) == []


def _never(ctx, region, block):
    raise AssertionError("a refused leaf must not reach its painter")


def test_a_strike_on_a_drawn_block_cannot_be_drawn_and_is_refused(qp, tmp_path: Path):
    path, leaves = qp
    specs = _overflow_specs(GRID_BLOCK, strikes=({"block": 0, "line": 0, "kind": "single"},))
    with pytest.raises(assemble.AssemblyError, match=r"strike.*grid"):
        assemble.assemble_paper(
            _paper(path, _with_grid(leaves), specs), tmp_path, painters={"grid": _never}
        )


def test_the_real_table_writer_works_as_a_painter(qp, tmp_path: Path):
    from scripts.synth_written import tables

    path, leaves = qp
    cell = type(leaves[0].regions[0])("table", 2, (100.0, 300.0, 220.0, 340.0))
    with_table = [
        LeafGeometry(lf.leaf_id, lf.page, lf.tariff, (*lf.regions, cell), lf.continued_to)
        if lf.leaf_id == "3"
        else lf
        for lf in leaves
    ]

    seen: list[dict[str, float]] = []

    def painter(ctx, region, block):
        drawn = tables.write_cell(ctx, region.bbox, block["lines"][0])
        seen.append(dict(drawn.measures))
        return drawn

    bare = _overflow_specs({"region": "table", "lines": ["12.5"]})
    with pytest.raises(assemble.AssemblyError, match=r"leaf 3.*'inside'.*spec"):  # A2
        assemble.assemble_paper(
            _paper(path, with_table, bare), tmp_path / "bare", painters={"table": painter}
        )
    # a spec that carries what the writer measures is built, and the writer reproduces it exactly
    specs = _overflow_specs({"region": "table", "lines": ["12.5"], "measures": seen[0]})
    result = assemble.assemble_paper(
        _paper(path, with_table, specs), tmp_path, painters={"table": painter}
    )
    record = next(r for r in result.leaves if r.leaf_id == "3")
    assert record.drawn == (seen[0],) == (seen[1],)
    assert record.drawn[0]["inside"] == 1.0
    dpi = capture.render_dpi("scanner-clean")
    mask2 = _diff(_scan_pages(result.path)[1], _plain_pages(path, dpi)[1])
    assert _ink_in(mask2, cell.bbox, dpi) > 50


# ----------------------------------------------------------------------------- coverage


def _row(n: int, **over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "paper_id": STEM,
        "leaf_id": f"q{n}",
        "tariff": 1,
        "official_marks": 1,
        "points": [{"point_id": "p1", "kind": "B", "awarded": True}],
        "class": "full",
        "source": "scripted",
        "answer_type": "short_text",
        "ft_from": None,
        "crossed_out": False,
        "blank": False,
    }
    row.update(over)
    return row


_CATEGORY_ROW: dict[str, dict[str, Any]] = {
    "ecf": {"ft_from": "2a"},
    "method_accuracy": {
        "points": [{"point_id": "p1", "kind": "M"}, {"point_id": "p2", "kind": "A"}]
    },
    "drawing": {"answer_type": "drawing"},
    "graph": {"answer_type": "graph"},
    "table": {"answer_type": "table"},
    "chart": {"answer_type": "chart"},
    "blank": {"blank": True, "class": "blank"},
    "crossed_out": {"crossed_out": True},
    "paraphrase": {"class": "full_paraphrase"},
}


def _rows_at(minimums: dict[str, int], *, short: str | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for category, floor in minimums.items():
        for _ in range(floor - (1 if category == short else 0)):
            rows.append(_row(len(rows), **_CATEGORY_ROW[category]))
    return rows


def test_the_minimums_are_the_plan_figures():
    assert assemble.MINIMUMS == {
        "ecf": 30,
        "method_accuracy": 40,
        "drawing": 25,
        "graph": 12,
        "table": 15,
        "chart": 6,
        "blank": 40,
        "crossed_out": 40,
        "paraphrase": 60,
    }
    assert set(_CATEGORY_ROW) == set(assemble.MINIMUMS)


def test_rows_at_every_minimum_pass_and_the_table_names_each_one():
    report = assemble.require_coverage(_rows_at(assemble.MINIMUMS))
    assert dict(report.counts) == assemble.MINIMUMS
    assert not report.shortfalls
    table = report.table()
    for category, floor in assemble.MINIMUMS.items():
        line = next(ln for ln in table.splitlines() if category in ln)
        assert str(floor) in line and "ok" in line


@pytest.mark.parametrize("category", sorted(assemble.MINIMUMS))
def test_one_row_short_of_any_minimum_fails_the_build(category: str):
    rows = _rows_at(assemble.MINIMUMS, short=category)
    report = assemble.check_coverage(rows)
    floor = assemble.MINIMUMS[category]
    assert report.shortfalls == {category: (floor - 1, floor)}
    with pytest.raises(assemble.CoverageError, match=rf"{category}.*{floor - 1}.*{floor}"):
        assemble.require_coverage(rows)


def test_each_category_counts_the_rows_the_plan_means():
    rows = [
        _row(0, ft_from="1a"),  # ECF counts the chain the award engine actually followed
        _row(1, points=[{"kind": "A"}]),  # an A alone is not an M/A pair
        _row(2, points=[{"kind": "M"}]),  # nor an M alone
        _row(3, points=[{"kind": "M"}, {"kind": "A"}, {"kind": "B"}]),
        _row(4, answer_type="mixed"),  # mixed leaves are counted under no drawn kind
        _row(5, **{"class": "full_paraphrase"}),
        _row(6, source="llm"),  # an LLM answer is in its own words
        _row(7, source="llm", blank=True, **{"class": "blank"}),  # a blank is not a paraphrase
        _row(8, crossed_out=True),
        _row(9, crossed_out=True, blank=True, **{"class": "blank"}),
        _row(10, blank=True, **{"class": "blank"}),
    ]
    got = assemble.check_coverage(rows).counts
    assert got["ecf"] == 1
    assert got["method_accuracy"] == 1
    assert got["drawing"] == got["graph"] == got["table"] == got["chart"] == 0
    assert got["paraphrase"] == 2
    assert got["crossed_out"] == 1
    assert got["blank"] == 3


def test_a_coverage_shortfall_fails_before_any_scan_is_written(qp, tmp_path: Path):
    path, leaves = qp
    out = tmp_path / "out"
    rows = [_row(0)]
    with pytest.raises(assemble.CoverageError, match="ecf"):
        assemble.build_set(out, [_paper(path, leaves)], rows)
    assert not out.exists() or not any(out.rglob("*.pdf"))
    assert not (out / "papers.json").exists()


# ----------------------------------------------------------------------------- the set


def _award_sha(spec: dict[str, Any]) -> str:
    """The ``spec_sha256`` the award engine writes into a truth row for ``spec``."""
    return award._sha256(
        award.ResponseSpec.model_validate(spec).model_dump(mode="json", by_alias=True)
    )


def _truth_rows(specs: dict[str, dict[str, Any]], paper_id: str = STEM) -> list[dict[str, Any]]:
    marks = {"1": (3, 3), "2": (2, 1), "3": (4, 0)}
    return [
        _row(
            0,
            paper_id=paper_id,
            leaf_id=leaf_id,
            tariff=marks[leaf_id][0],
            official_marks=marks[leaf_id][1],
            spec_sha256=_award_sha(spec),
            **{"class": spec["class"]},
        )
        for leaf_id, spec in specs.items()
    ]


LOW = {"ecf": 0, "method_accuracy": 0, "drawing": 0, "graph": 0, "table": 0, "chart": 0,
       "blank": 1, "crossed_out": 0, "paraphrase": 0}  # fmt: skip


def _blank_row(rows: list[dict[str, Any]]) -> None:
    rows[2].update(blank=True)


def _build_low(out: Path, papers: list[assemble.PaperInput], rows, **kwargs: Any):
    """``build_set`` for a fixture far smaller than the plan: its floors are lowered on purpose."""
    return assemble.build_set(out, papers, rows, minimums=LOW, allow_below_plan=True, **kwargs)


def test_a_built_set_has_scans_beside_a_papers_json_and_no_truth_in_the_scans(qp, tmp_path: Path):
    path, leaves = qp
    steps = [f"step {n}: m v / t = {n}" for n in range(1, 8)]
    specs = _overflow_specs({"region": "working", "lines": steps})
    rows = _truth_rows(specs)
    _blank_row(rows)
    shown: list[str] = []
    records = _build_low(tmp_path / "out", [_paper(path, leaves, specs)], rows, echo=shown.append)
    out = tmp_path / "out"
    assert sorted(p.name for p in out.iterdir()) == ["papers.json", "scans"]
    assert sorted(p.name for p in (out / "scans").iterdir()) == [f"{STEM}.pdf"]
    assemble.check_scans_dir(out / "scans", [STEM])
    assert shown and "blank" in shown[0]
    on_disk = json.loads((out / "papers.json").read_text())
    assert on_disk == json.loads(json.dumps(records))
    (record,) = on_disk
    scan = out / "scans" / f"{STEM}.pdf"
    assert record["paper_id"] == STEM
    assert record["source_pdf"] == "0625_s23_qp_42.pdf"
    assert record["pdf"] == f"{STEM}.pdf"
    assert record["pages"] == 2
    assert record["profile"] == "scanner-clean"
    assert record["writer"] == "w01" and record["pen"] == PERSONA.pen
    assert record["seed"] == 11
    assert record["leaves"] == 3
    assert [p["page"] for p in record["page_records"]] == [1, 2]
    assert record["classes"] == {"full": 2, "overflow": 1}
    assert record["marks"] == {"tariff": 9, "official": 4}
    assert record["continued"] == [{"leaf_id": "3", "page": 1, "continued_to": 2}]
    assert record["sha256"] == assemble.sha256_of(scan)


def test_the_papers_json_bytes_are_reproducible(qp, tmp_path: Path):
    path, leaves = qp
    specs = _specs()
    rows = _truth_rows(specs)
    _blank_row(rows)
    for name in ("a", "b"):
        _build_low(tmp_path / name, [_paper(path, leaves, specs)], rows)
    assert (tmp_path / "a/papers.json").read_bytes() == (tmp_path / "b/papers.json").read_bytes()
    assert (tmp_path / f"a/scans/{STEM}.pdf").read_bytes() == (
        tmp_path / f"b/scans/{STEM}.pdf"
    ).read_bytes()


def test_truth_rows_must_match_the_leaves_built(qp, tmp_path: Path):
    path, leaves = qp
    specs = _specs()
    rows = _truth_rows(specs)
    _blank_row(rows)
    with pytest.raises(assemble.AssemblyError, match=r"no truth row.*'2'"):
        _build_low(tmp_path / "a", [_paper(path, leaves, specs)], rows[:1] + rows[2:])
    with pytest.raises(assemble.AssemblyError, match=r"truth row.*'9'.*no leaf"):
        _build_low(tmp_path / "b", [_paper(path, leaves, specs)], [*rows, _row(9, leaf_id="9")])


def test_check_scans_dir_refuses_anything_but_the_neutral_scans(tmp_path: Path):
    scans = tmp_path / "scans"
    scans.mkdir()
    with fitz.open() as doc:
        doc.new_page()
        doc.save(scans / f"{STEM}.pdf")
    assemble.check_scans_dir(scans, [STEM])
    for name in ("truth.jsonl", f"{STEM}.jsonl", "papers.json", f"{STEM}_full_80.pdf", "notes.txt"):
        (scans / name).write_text("x")
        with pytest.raises(assemble.AssemblyError, match="scans"):
            assemble.check_scans_dir(scans, [STEM])
        (scans / name).unlink()
    (scans / "truth").mkdir()
    with pytest.raises(assemble.AssemblyError, match="scans"):
        assemble.check_scans_dir(scans, [STEM])
    (scans / "truth").rmdir()
    with pytest.raises(assemble.AssemblyError, match="missing"):
        assemble.check_scans_dir(scans, [STEM, "0625_w24_42"])


def test_the_render_record_carries_what_the_truth_row_asks_for():
    info = assemble.render_info(PERSONA, "phone-mild", 4101)
    assert info == {
        "writer": "w01",
        "fonts": [PERSONA.primary_font, PERSONA.secondary_font],
        "pen": PERSONA.pen,
        "profile": "phone-mild",
        "seed": 4101,
    }


# ----------------------------------------------------------------------------- review of T7
# Each test below failed against the first assembly; the finding it pins is named in its comment.


def _chart_rows(n: int) -> list[dict[str, Any]]:
    return [_row(i, answer_type="chart") for i in range(n)]


def test_a_partial_floor_override_keeps_every_other_floor():  # I1
    report = assemble.check_coverage(_chart_rows(7), {"chart": 7})
    assert report.counts["chart"] == 7
    assert set(report.shortfalls) == set(assemble.MINIMUMS) - {"chart"}


def test_a_floor_below_the_plan_is_refused_unless_allowed_and_is_then_printed():  # I1
    rows = _chart_rows(3)
    with pytest.raises(ValueError, match=r"below the plan.*chart"):
        assemble.check_coverage(rows, {"chart": 3})
    with pytest.raises(ValueError, match="below the plan"):
        assemble.require_coverage(rows, {"chart": 3})
    report = assemble.check_coverage(rows, {"chart": 3}, allow_below_plan=True)
    assert report.minimums["chart"] == 3
    assert "ecf" in report.shortfalls  # the other floors stand
    lines = report.table().splitlines()
    assert "plan 6" in next(ln for ln in lines if ln.startswith("chart"))
    assert "plan" not in next(ln for ln in lines if ln.startswith("ecf"))


def test_a_blank_leaf_counts_only_as_blank():  # I2
    rows = [
        _row(
            n,
            blank=True,
            answer_type=kind,
            points=[{"kind": "M"}, {"kind": "A"}],
            ft_from="1a",
            crossed_out=True,
            source="llm",
            **{"class": "blank"},
        )
        for n, kind in enumerate(("drawing", "graph", "table", "chart"))
    ]
    counts = assemble.check_coverage(rows).counts
    assert counts["blank"] == 4
    assert {k: v for k, v in counts.items() if k != "blank"} == dict.fromkeys(
        set(assemble.MINIMUMS) - {"blank"}, 0
    )


def _out_is_empty(out: Path) -> bool:
    return not out.exists() or not any(out.rglob("*"))


def test_duplicate_truth_rows_are_refused_before_anything_is_built(qp, tmp_path: Path):  # I3
    path, leaves = qp
    specs = _specs()
    rows = _truth_rows(specs)
    _blank_row(rows)
    with pytest.raises(assemble.AssemblyError, match=r"leaf '2'.*twice"):
        _build_low(tmp_path / "out", [_paper(path, leaves, specs)], [*rows, dict(rows[1])])
    assert _out_is_empty(tmp_path / "out")


def test_a_truth_row_scored_on_another_spec_is_refused(qp, tmp_path: Path):  # I4
    path, leaves = qp
    specs = _specs()
    rows = _truth_rows(specs)
    _blank_row(rows)
    other = {**specs["2"], "blocks": [{"region": "answer", "text": "heat"}]}
    rows[1]["spec_sha256"] = _award_sha(other)
    with pytest.raises(assemble.AssemblyError, match=r"leaf '2'.*spec_sha256"):
        _build_low(tmp_path / "a", [_paper(path, leaves, specs)], rows)
    del rows[1]["spec_sha256"]
    with pytest.raises(assemble.AssemblyError, match=r"leaf '2'.*spec_sha256"):
        _build_low(tmp_path / "b", [_paper(path, leaves, specs)], rows)
    assert _out_is_empty(tmp_path / "a") and _out_is_empty(tmp_path / "b")


def test_spec_sha256_is_the_award_engines_hash_and_ignores_a_render_only_strike_kind():  # I4
    plain = {**_specs()["1"], "strikes": [{"block": 0, "line": 0}]}
    styled = {**plain, "strikes": [{"block": 0, "line": 0, "kind": "double"}]}
    assert assemble.spec_sha256(plain) == _award_sha(plain) == assemble.spec_sha256(styled)
    assert assemble.spec_sha256(plain) != assemble.spec_sha256(_specs()["2"])


def test_painter_ink_outside_its_region_is_refused(qp, tmp_path: Path):  # I5
    path, leaves = qp

    def sprawling(ctx, region, block):
        x0, y0, x1, y1 = _box_px(region.bbox, ctx.dpi)
        ctx.canvas.paste((0, 0, 0), (x0 + 20, y0 + 20, x1 + 100, y0 + 40))  # runs off the right
        return assemble.Drawn((), {"max_offset_squares": 0.2})

    specs = _overflow_specs(GRID_BLOCK)
    with pytest.raises(assemble.AssemblyError, match=r"leaf 3.*outside"):
        assemble.assemble_paper(
            _paper(path, _with_grid(leaves), specs), tmp_path, painters={"grid": sprawling}
        )
    assert list(tmp_path.iterdir()) == []


def test_painter_ink_a_hair_beyond_its_box_is_allowed(qp, tmp_path: Path):  # guards I5
    path, leaves = qp

    def snug(ctx, region, block):
        x0, y0, x1, y1 = _box_px(region.bbox, ctx.dpi)
        ctx.canvas.paste((0, 0, 0), (x0 + 20, y0 + 20, x1 + 2, y0 + 40))
        return assemble.Drawn((), {"max_offset_squares": 0.2})

    specs = _overflow_specs(GRID_BLOCK)
    assemble.assemble_paper(
        _paper(path, _with_grid(leaves), specs), tmp_path, painters={"grid": snug}
    )


def _rect_art(page: fitz.Page) -> None:
    page.draw_rect(fitz.Rect(95, 95, 350, 200), color=(0, 0, 0), width=1)


def _image_art(page: fitz.Page) -> None:
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 40, 40), False)
    pix.clear_with(120)
    page.insert_image(fitz.Rect(95, 95, 350, 200), pixmap=pix)


def _both_art(page: fitz.Page) -> None:
    _rect_art(page)
    _image_art(page)


@pytest.mark.parametrize("art", [_rect_art, _image_art], ids=["vector", "image"])
def test_a_printed_figure_in_the_working_band_is_an_obstacle(qp, tmp_path: Path, art):  # I6
    path, leaves = qp  # the leaves come from the plain paper; only the printed page differs
    figure_qp = tmp_path / "figure.pdf"
    _make_qp(figure_qp, art)
    with pytest.raises(assemble.AssemblyError, match="printed text"):
        assemble.assemble_paper(_paper(figure_qp, leaves), tmp_path / "scans")
    assert not (tmp_path / "scans").exists() or list((tmp_path / "scans").iterdir()) == []


def test_figure_boxes_find_vector_art_and_images_but_not_dotted_rules(qp, tmp_path: Path):  # I6
    path, _ = qp
    assert assemble.figure_boxes(path) == {1: [], 2: []}
    both = tmp_path / "both.pdf"
    _make_qp(both, _both_art)
    found = assemble.figure_boxes(both)
    assert found[2] == []
    assert len(found[1]) == 2
    assert all(abs(box[0] - 95) < 1 and abs(box[3] - 200) < 1 for box in found[1])


def test_obstacles_leave_out_thin_rules_the_leafs_own_drawn_regions_and_frames():  # I6
    work = Region("working", 1, (100.0, 100.0, 300.0, 200.0))
    grid = Region("grid", 1, (100.0, 300.0, 300.0, 500.0))
    leaf = LeafGeometry("x", 1, 1, (work, grid))
    word = (1.0, 1.0, 2.0, 2.0)
    figures = {
        1: [
            (50.0, 205.0, 550.0, 206.0),  # an answer rule drawn as a line
            (120.0, 320.0, 140.0, 480.0),  # a gridline inside the leaf's own grid
            (90.0, 90.0, 310.0, 210.0),  # the printed frame round the working band
            (400.0, 100.0, 500.0, 190.0),  # a figure
        ],
        2: [(0.0, 0.0, 10.0, 10.0)],
    }
    got = assemble.leaf_obstacles(leaf, {1: [word]}, figures)
    assert got == {1: [word, (400.0, 100.0, 500.0, 190.0)], 2: [(0.0, 0.0, 10.0, 10.0)]}


def test_only_a_does_not_fit_error_is_ever_spilled(qp, tmp_path: Path, monkeypatch):  # M1
    path, leaves = qp
    real = assemble.compose.compose_leaf
    calls: list[int] = []

    def crowded(canvases, dpi, persona, seed, leaf, spec, *, printed=None):
        if leaf.leaf_id == "3":
            calls.append(1)
        if leaf.leaf_id == "3" and sum(len(b["text"].split()) for b in spec["blocks"]) > 2:
            raise ValueError("'x' would land on printed text")
        return real(canvases, dpi, persona, seed, leaf, spec, printed=printed)

    monkeypatch.setattr(assemble.compose, "compose_leaf", crowded)
    specs = _overflow_specs({"region": "answer", "text": "a b c d"})
    with pytest.raises(assemble.AssemblyError, match="printed text"):
        assemble.assemble_paper(_paper(path, leaves, specs), tmp_path)
    assert len(calls) == 1, "a geometry error was retried as if it were a spill"
    assert list(tmp_path.iterdir()) == []


def _leaf3_with(leaves: list[LeafGeometry], **change: Any) -> list[LeafGeometry]:
    return [dataclasses.replace(lf, **change) if lf.leaf_id == "3" else lf for lf in leaves]


def test_a_spill_needs_the_geometry_to_name_a_continuation(qp, tmp_path: Path):  # M2
    path, leaves = qp
    assert _leaf(leaves, "3").continued_to == 2
    specs = _overflow_specs({"region": "answer", "text": _text(18)})
    assemble.assemble_paper(_paper(path, leaves, specs), tmp_path / "ok")  # control: it spills
    with pytest.raises(assemble.AssemblyError, match="does not fit"):
        assemble.assemble_paper(
            _paper(path, _leaf3_with(leaves, continued_to=None), specs), tmp_path / "none"
        )


def test_a_spill_never_lands_on_the_next_labelled_prompt(qp, tmp_path: Path):  # M2
    path, leaves = qp
    leaf = _leaf(leaves, "3")
    second = next(r for r in leaf.regions if r.kind == "answer" and r.page == 2)
    labelled = tuple(
        dataclasses.replace(r, prefix="b =") if r is second else r for r in leaf.regions
    )
    specs = _overflow_specs({"region": "answer", "text": _text(18)})
    with pytest.raises(assemble.AssemblyError, match="does not fit"):
        assemble.assemble_paper(
            _paper(path, _leaf3_with(leaves, regions=labelled), specs), tmp_path
        )


def test_a_leaf_that_spans_pages_by_design_is_not_recorded_as_a_spill(qp, tmp_path: Path):  # M3
    path, leaves = qp
    by_design = _overflow_specs(
        {"region": "answer", "text": "first prompt"}, {"region": "answer", "text": "second prompt"}
    )
    result = assemble.assemble_paper(_paper(path, leaves, by_design), tmp_path / "a")
    record = next(r for r in result.leaves if r.leaf_id == "3")
    assert (record.pages, record.continued_to, record.spilled) == ((1, 2), 2, False)
    spilled = _overflow_specs({"region": "answer", "text": _text(18)})
    again = assemble.assemble_paper(_paper(path, leaves, spilled), tmp_path / "b")
    assert next(r for r in again.leaves if r.leaf_id == "3").spilled is True
    rows = _truth_rows(by_design)
    _blank_row(rows)
    (entry,) = _build_low(tmp_path / "out", [_paper(path, leaves, by_design)], rows)
    assert entry["continued"] == []


def test_a_scan_that_fails_verification_is_not_left_on_disk(qp, tmp_path: Path, monkeypatch):  # M4
    path, leaves = qp

    def refuse(scan: Path) -> None:
        raise assemble.AssemblyError("carries text")

    monkeypatch.setattr(assemble, "verify_scan", refuse)
    with pytest.raises(assemble.AssemblyError, match="carries text"):
        assemble.assemble_paper(_paper(path, leaves), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_a_set_whose_later_paper_fails_leaves_nothing_behind(qp, tmp_path: Path):  # M4
    path, leaves = qp
    good, bad = _specs(), _specs()
    bad["1"]["blocks"][0] = {"region": "working", "lines": [f"line {n}" for n in range(30)]}
    rows = [*_truth_rows(good), *_truth_rows(bad, "0625_w24_42")]
    rows[2].update(blank=True)
    rows[5].update(blank=True)
    papers = [_paper(path, leaves, good), _paper(path, leaves, bad, stem="0625_w24_42")]
    out = tmp_path / "out"
    with pytest.raises(assemble.AssemblyError, match="does not fit"):
        _build_low(out, papers, rows)
    assert _out_is_empty(out)


def test_a_share_of_llm_answers_over_a_quarter_fails_coverage():  # M6
    rows = [*_rows_at(assemble.MINIMUMS), *(_row(1000 + n, source="llm") for n in range(100))]
    with pytest.raises(assemble.CoverageError, match="llm"):
        assemble.require_coverage(rows)
    report = assemble.check_coverage(rows)
    assert not report.shortfalls
    assert set(report.share_breaches) == {"llm"}
    assert "llm" in next(ln for ln in report.table().splitlines() if "share" in ln)


def test_an_overflow_share_over_three_percent_fails_coverage():  # M6
    over = (_row(2000 + n, **{"class": "overflow"}) for n in range(20))
    rows = [*_rows_at(assemble.MINIMUMS), *over]
    with pytest.raises(assemble.CoverageError, match="overflow"):
        assemble.require_coverage(rows)
    assert set(assemble.check_coverage(rows).share_breaches) == {"overflow"}


def test_the_shares_are_waived_only_with_the_floors():  # M6
    rows = [*_rows_at(assemble.MINIMUMS), *(_row(1000 + n, source="llm") for n in range(100))]
    report = assemble.check_coverage(rows, allow_below_plan=True)
    assert not report.share_breaches


def test_continuations_over_three_percent_of_leaves_fail():  # M6
    assemble.check_spill_share(2, 100)
    assemble.check_spill_share(0, 0)
    with pytest.raises(assemble.CoverageError, match="spill"):
        assemble.check_spill_share(4, 100)


def test_a_strike_naming_a_block_that_does_not_exist_is_refused_at_once(qp, tmp_path: Path):  # M7
    path, leaves = qp
    strikes = ({"block": 5, "line": 0, "kind": "single"},)
    specs = _overflow_specs({"region": "answer", "text": _text(18)}, strikes=strikes)
    with pytest.raises(assemble.AssemblyError, match=r"strike.*block 5"):
        assemble.assemble_paper(_paper(path, leaves, specs), tmp_path)
    assert list(tmp_path.iterdir()) == []


# ----------------------------------------------------------------------------- second review of T7
# Each test below failed against the first fixes; the finding it pins is named in its comment.


def _measuring(**measured: float):
    def painter(ctx, region, block):
        x0, y0, x1, y1 = _box_px(region.bbox, ctx.dpi)
        ctx.canvas.paste((0, 0, 0), (x0 + 20, y0 + 20, x1 - 20, y0 + 40))
        return assemble.Drawn((), dict(measured))

    return painter


def _build_with_painter(qp, tmp_path: Path, painter) -> assemble.Assembled:
    path, leaves = qp
    return assemble.assemble_paper(
        _paper(path, _with_grid(leaves), _overflow_specs(GRID_BLOCK)),
        tmp_path,
        painters={"grid": painter},
    )


def test_a_painter_whose_measure_differs_from_the_spec_stops_the_build(qp, tmp_path: Path):  # N1
    painter = _measuring(max_offset_squares=1.9)  # the spec, and so the truth, says 0.2
    with pytest.raises(assemble.AssemblyError, match=r"leaf 3.*max_offset_squares.*1\.9.*0\.2"):
        _build_with_painter(qp, tmp_path, painter)
    assert list(tmp_path.iterdir()) == []


def test_a_painter_that_leaves_out_a_measure_the_spec_carries_stops_the_build(
    qp, tmp_path: Path
):  # N1
    painter = _measuring(inside=1.0)
    with pytest.raises(
        assemble.AssemblyError, match=r"leaf 3.*did not report 'max_offset_squares'"
    ):
        _build_with_painter(qp, tmp_path, painter)


def test_a_failed_final_check_leaves_neither_a_new_papers_json_nor_a_changed_scans_dir(
    qp, tmp_path: Path
):  # N3
    path, leaves = qp
    specs = _specs()
    rows = _truth_rows(specs)
    _blank_row(rows)
    out = tmp_path / "out"
    (out / "scans").mkdir(parents=True)
    stale = out / "scans" / "0625_w24_42.pdf"
    stale.write_bytes(b"stale")
    (out / "papers.json").write_text("OLD\n")
    with pytest.raises(assemble.AssemblyError, match="not neutral scans"):
        _build_low(out, [_paper(path, leaves, specs)], rows)
    assert (out / "papers.json").read_text() == "OLD\n"
    assert [p.name for p in (out / "scans").iterdir()] == [stale.name]
    assert stale.read_bytes() == b"stale"
    assert sorted(p.name for p in out.iterdir()) == ["papers.json", "scans"]


def test_a_set_may_be_rebuilt_over_its_own_earlier_scans(qp, tmp_path: Path):  # guards N3
    path, leaves = qp
    specs = _specs()
    rows = _truth_rows(specs)
    _blank_row(rows)
    out = tmp_path / "out"
    first = _build_low(out, [_paper(path, leaves, specs)], rows)
    again = _build_low(out, [_paper(path, leaves, specs, seed=12)], rows)
    assert first[0]["sha256"] != again[0]["sha256"]
    assert json.loads((out / "papers.json").read_text()) == again
    assemble.check_scans_dir(out / "scans", [STEM])


def test_a_row_with_no_source_cannot_hide_from_the_llm_share(qp):  # N4
    rows = [*_rows_at(assemble.MINIMUMS), *(_row(1000 + n, source=None) for n in range(100))]
    with pytest.raises(assemble.CoverageError, match=r"leaf 'q1000'.*source"):
        assemble.check_coverage(rows)
    with pytest.raises(assemble.CoverageError, match="source"):
        assemble.require_coverage([_row(0, source="made up")])


def test_exactly_three_percent_of_leaves_spilled_is_not_under_three_percent():  # N5
    # plan section 1.3: leaves on a continuation are "under 3% of leaves"
    assemble.check_spill_share(2, 100)
    with pytest.raises(assemble.CoverageError, match="spill"):
        assemble.check_spill_share(3, 100)


def test_exactly_a_quarter_llm_answers_still_passes():  # N5: the plan says "LLM share <= 25%"
    scripted = [*_rows_at(assemble.MINIMUMS), *(_row(5000 + n) for n in range(32))]  # 300 leaves
    llm = [_row(1000 + n, source="llm") for n in range(100)]  # 100 of 400 is 25.0%
    assert not assemble.check_coverage([*scripted, *llm]).share_breaches
    one_more = [*scripted[:-1], *llm, _row(9999, source="llm")]  # 101 of 400
    assert set(assemble.check_coverage(one_more).share_breaches) == {"llm"}


def test_two_papers_with_one_stem_are_refused_before_anything_is_built(qp, tmp_path: Path):  # N6
    path, leaves = qp
    specs = _specs()
    rows = _truth_rows(specs)
    _blank_row(rows)
    with pytest.raises(assemble.AssemblyError, match=rf"duplicate.*{STEM}"):
        _build_low(
            tmp_path / "out",
            [_paper(path, leaves, specs), _paper(path, leaves, specs, seed=12)],
            rows,
        )
    assert _out_is_empty(tmp_path / "out")


def _real_row(
    rubric: dict[str, Any], spec: dict[str, Any], prior: dict[str, Any] | None = None
) -> dict[str, Any]:
    return award.truth_row(rubric, spec, prior, paper_id=STEM, page=1, render={})


def _real_rows() -> list[dict[str, Any]]:
    b = {"id": "p1", "kind": "B", "value": 1, "evidence_any": ["heat"]}
    one = {"leaf_id": "1a", "tariff": 1, "points": [b]}

    def spec(text: str | None, **more: Any) -> dict[str, Any]:
        blocks = [] if text is None else [{"region": "answer", "text": text}]
        return {"leaf_id": "1a", "class": "full", "source": "scripted", "blocks": blocks, **more}

    m = {"id": "m", "kind": "M", "value": 1, "evidence_any": ["F = ma"]}
    a = {"id": "a", "kind": "A", "value": 1, "target": {"value": 24}, "depends_on": ["m"]}
    two = {"leaf_id": "1a", "tariff": 2, "points": [a, m]}
    chain = {
        "leaf_id": "1a",
        "tariff": 2,
        "points": [
            {"id": "a", "kind": "A", "value": 1, "target": {"value": 6}, "depends_on": ["m"]},
            {"id": "m", "kind": "M", "value": 1, "evidence_any": ["2 x {v}"]},
        ],
        "inputs": {"v": 3},
        "compute": "2*v",
        "ft_from": {"leaf": "1b", "symbol": "v"},
        "ft_guard": "v != 0",
    }
    wrong = award.evaluate(
        {
            "leaf_id": "1b",
            "tariff": 1,
            "points": [
                {"id": "p", "kind": "A", "value": 1, "standalone": True, "target": {"value": 3}}
            ],
        },
        {**spec("4"), "leaf_id": "1b"},
    )
    working = {"region": "working", "lines": ["F = ma"]}
    return [
        _real_row(one, spec(None, **{"class": "blank"})),
        _real_row(two, {**spec("24"), "blocks": [working, {"region": "answer", "text": "24"}]}),
        _real_row({**one, "answer_type": "graph"}, spec("heat")),
        _real_row(one, {**spec("cold heat"), "strikes": [{"block": 0, "line": 0}]}),
        _real_row(one, spec("heat", source="llm", llm={"model": "x"})),
        _real_row(one, spec("heat", **{"class": "full_paraphrase"})),
        _real_row(one, spec("heat", **{"class": "overflow"})),
        _real_row(
            chain,
            {
                **spec("8"),
                "blocks": [
                    {"region": "working", "lines": ["2 x 4"]},
                    {"region": "answer", "text": "8"},
                ],
            },
            {"1b": wrong},
        ),
    ]


def test_coverage_reads_the_keys_the_award_engines_truth_rows_really_carry():  # N7
    report = assemble.check_coverage(_real_rows())
    assert report.total == 8
    assert dict(report.counts) == {
        "ecf": 1,
        "method_accuracy": 2,  # the M and A leaf, and the follow-through leaf
        "drawing": 0,
        "graph": 1,
        "table": 0,
        "chart": 0,
        "blank": 1,
        "crossed_out": 1,
        "paraphrase": 2,
    }
    assert dict(report.shares) == {"llm": 1, "overflow": 1}


def test_a_real_truth_row_of_a_spec_without_a_source_is_refused():  # N4, N7
    rubric = {"leaf_id": "1a", "tariff": 1, "points": [{"id": "p", "kind": "B", "value": 1}]}
    spec = {"leaf_id": "1a", "class": "full", "blocks": [{"region": "answer", "text": "heat"}]}
    row = _real_row({**rubric, "points": [{**rubric["points"][0], "evidence_any": ["heat"]}]}, spec)
    assert row["source"] is None  # the award engine writes None when the spec names no source
    with pytest.raises(assemble.CoverageError, match="source"):
        assemble.check_coverage([row])


# ----------------------------------------------------------------------------- third review of T7
# Each test below failed against the second fixes; the finding it pins is named in its comment.


def _build_measured(qp, tmp_path: Path, **spec_measures: float):
    """A paper whose grid block is scored on ``spec_measures``; a painter is given to the caller."""
    path, leaves = qp
    block = {"region": "grid", "measures": dict(spec_measures), "lines": []}

    def build(painter) -> assemble.Assembled:
        return assemble.assemble_paper(
            _paper(path, _with_grid(leaves), _overflow_specs(block)),
            tmp_path,
            painters={"grid": painter},
        )

    return build


@pytest.mark.parametrize(
    ("scored", "drawn"),
    [
        (4e-4, 1.3e-3),  # a floor of 1e-3 let a measure over three times the size through
        (0.2, 0.2 + 5e-4),
        (2500.0, 2502.5),
        (82.0, 82.05),
    ],
)
def test_a_painter_measure_that_differs_from_the_spec_stops_the_build(
    qp, tmp_path: Path, scored: float, drawn: float
):  # A1
    build = _build_measured(qp, tmp_path, gradient=scored)
    with pytest.raises(assemble.AssemblyError, match=r"leaf 3.*gradient"):
        build(_measuring(gradient=drawn))
    assert list(tmp_path.iterdir()) == []


def test_a_painter_measure_equal_to_the_spec_up_to_float_noise_is_built(qp, tmp_path: Path):  # A1
    # the painters do not round and a JSON round trip is exact, so equal means equal; only the
    # last digit of a sum done in another order may differ
    build = _build_measured(qp, tmp_path, gradient=0.3, miss_mm=0.0)
    result = build(_measuring(gradient=0.1 + 0.2, miss_mm=0.0))
    assert next(r for r in result.leaves if r.leaf_id == "3").drawn == (
        {"gradient": 0.1 + 0.2, "miss_mm": 0.0},
    )


def test_a_painter_measure_the_spec_leaves_out_stops_the_build(qp, tmp_path: Path):  # A2
    # the award engine reads a measure the block lacks as "not drawn" and withholds the point,
    # while a scan that shows it would earn the point
    painter = _measuring(max_offset_squares=0.2, bad_points=0.0)
    with pytest.raises(assemble.AssemblyError, match=r"leaf 3.*'bad_points'.*spec"):
        _build_with_painter(qp, tmp_path, painter)
    assert list(tmp_path.iterdir()) == []


def test_exactly_three_percent_of_the_overflow_class_is_allowed_and_more_is_not():  # A4
    # plan section 3.3 gives the overflow class as "<=3%" (the spill share above is "under 3%")
    base = _rows_at(assemble.MINIMUMS)  # 268 leaves
    ten = [_row(6000 + n, **{"class": "overflow"}) for n in range(10)]
    nine = ten[:9]  # 9 of 300 is 3.0%
    assemble.require_coverage([*base, *(_row(5000 + n) for n in range(23)), *nine])
    with pytest.raises(assemble.CoverageError, match=r"overflow share 3\.3% > 3%"):
        assemble.require_coverage([*base, *(_row(5000 + n) for n in range(22)), *ten])  # 3.3%
