"""synthcap T5: answer-sheet families and hard negatives (plan section 2.6).

Specimen-dependent tests are skipped when the specimen PDFs are not on this machine;
the SHA-256 guard and family 4 (drawn from scratch) are always exercised.
"""

from __future__ import annotations

import json
import time

import numpy as np
import pymupdf
import pytest
from PIL import Image

from scripts.synthcap import sheets
from scripts.synthcap.common import jsonable

HAS_A = sheets.SPECIMEN_PATHS["specimen_a"].exists()
HAS_B = sheets.SPECIMEN_PATHS["specimen_b"].exists()
needs_a = pytest.mark.skipif(not HAS_A, reason="Specimen A (Languages CAS) not on this machine")
needs_b = pytest.mark.skipif(not HAS_B, reason="Specimen B (Form 2A) not on this machine")

FAMILIES = [
    pytest.param(1, marks=needs_b, id="f1"),
    pytest.param(2, marks=needs_b, id="f2"),
    pytest.param(3, marks=needs_a, id="f3"),
    pytest.param(4, id="f4"),
]
FILLS = ("blank", "partial", "filled")
PENS = ("pencil", "pen")
TEST_DPI = 100
DARK = 170  # luminance below this counts as ink (printed orange is ~180 or lighter)
DETECT = 135  # stricter: Specimen A's grey SAMPLE watermark sits at ~150-170 under some bars


def _lum(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("L"), dtype=np.int16)


def _px(box: list[float]) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = box
    return int(np.floor(x0)), int(np.floor(y0)), int(np.ceil(x1)), int(np.ceil(y1))


def _dark_fraction(lum: np.ndarray, box: list[float]) -> float:
    x0, y0, x1, y1 = _px(box)
    region = lum[y0:y1, x0:x1]
    return float((region < DETECT).mean())


def _union_mask(shape: tuple[int, int], boxes: list[list[float]], grow: int) -> np.ndarray:
    mask = np.zeros(shape, dtype=bool)
    for box in boxes:
        x0, y0, x1, y1 = _px(box)
        mask[max(0, y0 - grow) : y1 + grow, max(0, x0 - grow) : x1 + grow] = True
    return mask


def _grow_px(dpi: int) -> int:
    return int(np.ceil(sheets.OVERSHOOT_MAX_PT * dpi / 72.0)) + 2


def _shading_problems(blank: sheets.SheetImage, filled: sheets.SheetImage, dpi: int) -> list[str]:
    """What is wrong with blank-vs-filled shading: empty list when it is as specified."""
    problems: list[str] = []
    a, b = _lum(blank.image), _lum(filled.image)
    if a.shape != b.shape:
        return ["size differs"]
    boxes = [m["box_px"] for m in filled.truth["answers"]]
    mask = _union_mask(a.shape, boxes, _grow_px(dpi))
    if (a[~mask] != b[~mask]).any():
        problems.append("images differ outside the lozenge regions")
    weak = 0
    for box in boxes:
        x0, y0, x1, y1 = _px(box)
        gain = int(((b[y0:y1, x0:x1] < DARK) & ~(a[y0:y1, x0:x1] < DARK)).sum())
        if gain < 0.25 * (x1 - x0) * (y1 - y0):
            weak += 1
    if weak:
        problems.append(f"{weak} lozenges gained too few ink pixels")
    return problems


# --------------------------------------------------------------------------- specimen guard


def test_missing_specimen_raises_clear_error(monkeypatch, tmp_path):
    monkeypatch.setitem(sheets.SPECIMEN_PATHS, "specimen_b", tmp_path / "nope.pdf")
    with pytest.raises(sheets.SpecimenError, match="not found"):
        sheets.render_sheet(1, "blank", "pencil", 1, dpi=TEST_DPI)


def test_tampered_specimen_raises_without_real_specimen(monkeypatch, tmp_path):
    fake = tmp_path / "fake.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "not the specimen")
    fake.write_bytes(doc.tobytes())
    monkeypatch.setitem(sheets.SPECIMEN_PATHS, "specimen_a", fake)
    with pytest.raises(sheets.SpecimenError, match="SHA-256"):
        sheets.render_sheet(3, "blank", "pencil", 1, dpi=TEST_DPI)


@needs_b
def test_sha_mismatch_raises_for_real_specimen(monkeypatch):
    sheets.render_sheet(1, "blank", "pencil", 1, dpi=TEST_DPI)  # passes with the right hash
    monkeypatch.setitem(sheets.SPECIMEN_SHA256, "specimen_b", "0" * 64)
    with pytest.raises(sheets.SpecimenError, match="SHA-256"):
        sheets.render_sheet(1, "blank", "pencil", 1, dpi=TEST_DPI)
    with pytest.raises(sheets.SpecimenError, match="SHA-256"):
        sheets.render_sheet(2, "blank", "pencil", 1, dpi=TEST_DPI)


# --------------------------------------------------------------------------- public surface


def test_exports():
    assert set(sheets.FAMILY_NAMES) == {1, 2, 3, 4}
    assert all(isinstance(v, str) and v for v in sheets.FAMILY_NAMES.values())
    assert sheets.HARD_NEGATIVE_KINDS == (
        "circled_letters_column",
        "data_table",
        "graph_paper",
        "lined_notebook",
    )


def test_bad_arguments_raise():
    with pytest.raises(ValueError, match="family"):
        sheets.render_sheet(9, "blank", "pencil", 1, dpi=TEST_DPI)
    with pytest.raises(ValueError, match="fill"):
        sheets.render_sheet(4, "half", "pencil", 1, dpi=TEST_DPI)
    with pytest.raises(ValueError, match="pen"):
        sheets.render_sheet(4, "blank", "crayon", 1, dpi=TEST_DPI)
    with pytest.raises(ValueError, match="kind"):
        sheets.hard_negative("poster", 1, dpi=TEST_DPI)


def test_sheet_image_is_frozen():
    sheet = sheets.render_sheet(4, "blank", "pencil", 1, dpi=TEST_DPI)
    with pytest.raises(AttributeError):
        sheet.image = sheet.image  # type: ignore[misc]


# --------------------------------------------------------------------------- rendering


@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize("fill", FILLS)
@pytest.mark.parametrize("pen", PENS)
def test_families_render_to_size(family, fill, pen):
    sheet = sheets.render_sheet(family, fill, pen, 3, dpi=TEST_DPI)
    assert sheet.image.mode == "RGB"
    w_pt, h_pt = sheets.page_size_pt(family)
    assert abs(sheet.image.width - w_pt * TEST_DPI / 72) <= 1.0
    assert abs(sheet.image.height - h_pt * TEST_DPI / 72) <= 1.0
    assert sheet.truth["image_size_px"] == [sheet.image.width, sheet.image.height]
    assert sheet.truth["dpi"] == TEST_DPI


@pytest.mark.parametrize("family", FAMILIES)
def test_blank_vs_filled_changes_only_lozenges(family):
    blank = sheets.render_sheet(family, "blank", "pencil", 5, dpi=150)
    filled = sheets.render_sheet(family, "filled", "pencil", 5, dpi=150)
    assert _shading_problems(blank, filled, 150) == []


@pytest.mark.parametrize("pen", PENS)
def test_pen_and_pencil_both_leave_ink_and_differ(pen):
    blank = sheets.render_sheet(4, "blank", pen, 5, dpi=150)
    filled = sheets.render_sheet(4, "filled", pen, 5, dpi=150)
    assert _shading_problems(blank, filled, 150) == []
    other = "pen" if pen == "pencil" else "pencil"
    alt = sheets.render_sheet(4, "filled", other, 5, dpi=150)
    assert not np.array_equal(np.asarray(filled.image), np.asarray(alt.image))
    ink = np.asarray(filled.image).astype(int) - np.asarray(blank.image).astype(int)
    changed = ink.sum(axis=2) != 0
    mean_rgb = np.asarray(filled.image)[changed].mean(axis=0)
    if pen == "pen":  # dark blue or black: much darker than pencil grey
        assert mean_rgb.mean() < 110
    else:  # pencil: neutral grey, channels close
        assert mean_rgb.max() - mean_rgb.min() < 25


def test_noop_shading_fails_the_check(monkeypatch):
    blank = sheets.render_sheet(4, "blank", "pencil", 5, dpi=150)
    monkeypatch.setattr(sheets, "_apply_marks", lambda image, *a, **k: image)
    filled = sheets.render_sheet(4, "filled", "pencil", 5, dpi=150)
    assert filled.truth["answers"]  # truth still claims marks
    problems = _shading_problems(blank, filled, 150)
    assert any("too few ink pixels" in p for p in problems)


def test_shading_outside_lozenges_fails_the_check(monkeypatch):
    blank = sheets.render_sheet(4, "blank", "pencil", 5, dpi=150)
    real = sheets._apply_marks

    def leaky(image, *args, **kwargs):
        out = real(image, *args, **kwargs)
        out = out.copy()
        out.paste((0, 0, 0), (0, 0, 40, 40))
        return out

    monkeypatch.setattr(sheets, "_apply_marks", leaky)
    filled = sheets.render_sheet(4, "filled", "pencil", 5, dpi=150)
    assert any("outside" in p for p in _shading_problems(blank, filled, 150))


@pytest.mark.parametrize("family", FAMILIES)
def test_shaded_rows_detected_from_image_match_truth(family):
    sheet = sheets.render_sheet(family, "partial", "pencil", 11, dpi=150)
    lum = _lum(sheet.image)
    cells = sheets.option_cells(family, dpi=150)
    detected: dict[int, str] = {}
    for cell in cells:
        if _dark_fraction(lum, cell["box_px"]) >= 0.35:
            assert cell["question"] not in detected, "two shaded options in one row"
            detected[cell["question"]] = cell["letter"]
    claimed = {m["question"]: m["letter"] for m in sheet.truth["answers"]}
    assert len(claimed) == sheet.truth["shaded_rows"] == len(sheet.truth["answers"])
    assert detected == claimed
    blank = sheets.render_sheet(family, "blank", "pencil", 11, dpi=150)
    assert not [c for c in cells if _dark_fraction(_lum(blank.image), c["box_px"]) >= 0.35]


@pytest.mark.parametrize("family", FAMILIES)
def test_fill_states_shade_expected_share_of_rows(family):
    for seed in range(6):
        blank = sheets.render_sheet(family, "blank", "pencil", seed, dpi=TEST_DPI)
        partial = sheets.render_sheet(family, "partial", "pencil", seed, dpi=TEST_DPI)
        filled = sheets.render_sheet(family, "filled", "pencil", seed, dpi=TEST_DPI)
        rows = blank.truth["rows"]
        assert blank.truth["shaded_rows"] == 0 and blank.truth["answers"] == []
        assert filled.truth["shaded_rows"] == rows
        share = partial.truth["shaded_rows"] / rows
        assert 0.28 <= share <= 0.72, share
    shares = {
        sheets.render_sheet(family, "partial", "pencil", s, dpi=TEST_DPI).truth["shaded_rows"]
        for s in range(6)
    }
    assert len(shares) > 1, "partial share never varies with the seed"


def test_overshoot_is_bounded_and_random():
    """Ink may leave the lozenge, but never by more than OVERSHOOT_MAX_PT."""
    # two overshoots must fit in the ~3.7 pt gap between neighbouring bars on the specimens
    assert 0 < sheets.OVERSHOOT_MAX_PT <= 1.8
    dpi = 300
    sheet = sheets.render_sheet(4, "filled", "pen", 8, dpi=dpi)
    blank = sheets.render_sheet(4, "blank", "pen", 8, dpi=dpi)
    a, b = _lum(blank.image), _lum(sheet.image)
    mask = _union_mask(a.shape, [m["box_px"] for m in sheet.truth["answers"]], _grow_px(dpi))
    assert not (a[~mask] != b[~mask]).any()
    sizes = {
        tuple(round(v) for v in m["ink_box_px"]) for m in sheet.truth["answers"]
    }  # overshoot differs per mark
    assert len(sizes) > 5


# --------------------------------------------------------------------------- families 1-3 geometry


@needs_b
def test_family1_never_shades_beyond_d_and_has_eight_columns():
    cells = sheets.option_cells(1, dpi=TEST_DPI)
    assert {c["letter"] for c in cells} == set("ABCDEFGH")
    assert len({c["question"] for c in cells}) == 40
    for seed in range(8):
        sheet = sheets.render_sheet(1, "filled", "pencil", seed, dpi=150)
        assert {m["letter"] for m in sheet.truth["answers"]} <= set("ABCD")
        assert sheet.truth["columns"] == 8 and sheet.truth["rows"] == 40
        # E-H lozenges are byte-identical to the blank sheet
        blank = sheets.render_sheet(1, "blank", "pencil", seed, dpi=150)
        a, b = _lum(blank.image), _lum(sheet.image)
        for c in sheets.option_cells(1, dpi=150):
            if c["letter"] in "EFGH":
                x0, y0, x1, y1 = _px(c["box_px"])
                assert np.array_equal(
                    a[y0 - 2 : y1 + 2, x0 - 2 : x1 + 2], b[y0 - 2 : y1 + 2, x0 - 2 : x1 + 2]
                )


@needs_b
def test_family2_has_no_print_or_ink_in_e_to_h_columns():
    dpi = 150
    full = sheets.option_cells(1, dpi=dpi)
    scale = dpi / 72.0
    pad = round(1.0 * scale)
    reach = round(15.0 * scale)  # the letter sits ~14 pt above its bar

    def region(c):
        x0, y0, x1, y1 = _px(c["box_px"])
        return x0 - pad, y0 - reach, x1 + pad, y1 + pad

    for fill in ("blank", "filled"):
        f2 = _lum(sheets.render_sheet(2, fill, "pen", 2, dpi=dpi).image)
        for c in full:
            if c["letter"] in "EFGH":
                x0, y0, x1, y1 = region(c)
                assert f2[y0:y1, x0:x1].min() > 225, (fill, c["question"], c["letter"])
    # control: the same regions on family 1 do hold print, so the check above can go red
    f1 = _lum(sheets.render_sheet(1, "blank", "pen", 2, dpi=dpi).image)
    inked = 0
    for c in full:
        if c["letter"] in "EFGH":
            x0, y0, x1, y1 = region(c)
            inked += int(f1[y0:y1, x0:x1].min() < 225)
    assert inked == 4 * 40
    cells2 = sheets.option_cells(2, dpi=dpi)
    assert {c["letter"] for c in cells2} == set("ABCD")
    assert len({c["question"] for c in cells2}) == 40
    for seed in range(8):
        t = sheets.render_sheet(2, "filled", "pencil", seed, dpi=TEST_DPI).truth
        assert {m["letter"] for m in t["answers"]} <= set("ABCD")
        assert t["columns"] == 4


@needs_b
def test_family2_page_text_and_example_row_lose_e_to_h():
    doc, cells = sheets._build(2)
    page = doc[0]
    stray = [w[4] for w in page.get_text("words") if len(w[4]) == 1 and w[4] in "EFGH"]
    assert stray == []
    assert {c["letter"] for c in cells} == set("ABCD")
    doc1, _ = sheets._build(1)  # control: the untouched page does carry them
    assert [w for w in doc1[0].get_text("words") if len(w[4]) == 1 and w[4] in "EFGH"]


@needs_b
def test_family2_keeps_the_rest_of_the_page():
    """Only E-H goes: A-D lozenges and the header area still match family 1."""
    dpi = 100
    f1 = _lum(sheets.render_sheet(1, "blank", "pen", 2, dpi=dpi).image)
    f2 = _lum(sheets.render_sheet(2, "blank", "pen", 2, dpi=dpi).image)
    assert f1.shape == f2.shape
    for c in sheets.option_cells(1, dpi=dpi):
        if c["letter"] in "ABCD":
            x0, y0, x1, y1 = _px(c["box_px"])
            assert np.array_equal(f1[y0:y1, x0:x1], f2[y0:y1, x0:x1])
    assert np.array_equal(f1[: int(250 * dpi / 72)], f2[: int(250 * dpi / 72)])
    assert (f1 != f2).any()


@needs_a
def test_family3_layout_matches_specimen_a():
    cells = sheets.option_cells(3, dpi=TEST_DPI)
    per_row: dict[int, str] = {}
    for c in cells:
        per_row[c["question"]] = per_row.get(c["question"], "") + c["letter"]
    assert sorted(per_row) == list(range(1, 38))
    expected = (
        ["ABCD"] * 8 + ["ABCD"] * 6 + ["ABCDEF"] * 5 + ["ABC"] * 9 + ["ABCD"] * 6 + ["ABCDE"] * 3
    )
    assert [per_row[q] for q in range(1, 38)] == expected
    sheet = sheets.render_sheet(3, "filled", "pen", 4, dpi=TEST_DPI)
    assert sheet.truth["rows"] == 37 and sheet.truth["columns"] == 6
    for m in sheet.truth["answers"]:
        assert m["letter"] in per_row[m["question"]]


# --------------------------------------------------------------------------- truth


EXPECTED_FLAGS = {
    1: ("specimen_b", False),
    2: ("specimen_b", True),
    3: ("specimen_a", False),
    4: ("drawn", True),
}
EXPECTED_SHAPE = {1: (40, 8), 2: (40, 4), 3: (37, 6), 4: (40, 4)}


@pytest.mark.parametrize("family", FAMILIES)
def test_truth_round_trips_and_is_complete(family):
    sheet = sheets.render_sheet(family, "partial", "pen", 21, dpi=TEST_DPI)
    t = sheet.truth
    assert json.loads(json.dumps(jsonable(t))) == jsonable(t)
    assert json.loads(json.dumps(t)) == t  # already JSON types
    layout_source, uncalibrated = EXPECTED_FLAGS[family]
    assert t["family"] == family and t["family_name"] == sheets.FAMILY_NAMES[family]
    assert t["layout_source"] == layout_source
    assert t["uncalibrated"] is uncalibrated
    assert t["calibration_note"]
    assert (t["rows"], t["columns"]) == EXPECTED_SHAPE[family]
    assert t["pen"] == "pen" and t["fill"] == "partial" and t["seed"] == 21
    assert t["expected_sheet"] is True
    assert t["expected_reader_outcome"] == "answer_sheet_unsupported"
    want = {1: sheets.SPECIMEN_SHA256["specimen_b"], 2: sheets.SPECIMEN_SHA256["specimen_b"]}
    want[3] = sheets.SPECIMEN_SHA256["specimen_a"]
    want[4] = None
    assert t["specimen_sha256"] == want[family]
    for m in t["answers"]:
        assert set(m) >= {"question", "letter", "box_px", "ink_box_px"}
        if family != 3:
            assert m["letter"] in "ABCD"
    assert len({m["question"] for m in t["answers"]}) == len(t["answers"])


def test_calibration_note_mentions_recogniser_for_real_layouts():
    sheet = sheets.render_sheet(4, "blank", "pencil", 1, dpi=TEST_DPI)
    assert sheet.truth["uncalibrated"] is True
    assert "recognis" in sheets.CALIBRATION_NOTES[1].lower()
    assert "recognis" in sheets.CALIBRATION_NOTES[3].lower()


# --------------------------------------------------------------------------- determinism


@pytest.mark.parametrize("family", FAMILIES)
def test_render_is_deterministic_and_seed_sensitive(family):
    a = sheets.render_sheet(family, "filled", "pencil", 7, dpi=TEST_DPI)
    b = sheets.render_sheet(family, "filled", "pencil", 7, dpi=TEST_DPI)
    c = sheets.render_sheet(family, "filled", "pencil", 8, dpi=TEST_DPI)
    assert a.image.tobytes() == b.image.tobytes()
    assert a.truth == b.truth
    assert a.truth["answers"] != c.truth["answers"]
    assert a.image.tobytes() != c.image.tobytes()


def test_answers_do_not_depend_on_pen_or_fill_state():
    """The letters come from (seed, family) only: a partial sheet is a subset of the filled one."""
    full = sheets.render_sheet(4, "filled", "pencil", 13, dpi=TEST_DPI).truth["answers"]
    part = sheets.render_sheet(4, "partial", "pen", 13, dpi=TEST_DPI).truth["answers"]
    by_q = {m["question"]: m["letter"] for m in full}
    assert part and all(by_q[m["question"]] == m["letter"] for m in part)


# --------------------------------------------------------------------------- family 4 (always runs)


def test_family4_is_two_columns_of_equal_ovals():
    cells = sheets.option_cells(4, dpi=300)
    assert len(cells) == 40 * 4
    assert {c["letter"] for c in cells} == set("ABCD")
    sizes = {
        (round(c["box_px"][2] - c["box_px"][0], 1), round(c["box_px"][3] - c["box_px"][1], 1))
        for c in cells
    }
    assert len(sizes) == 1
    assert all(c["shape"] == "oval" for c in cells)
    first_col = {round(c["box_px"][0]) for c in cells if c["question"] == 1}
    second_col = {round(c["box_px"][0]) for c in cells if c["question"] == 21}
    assert len(first_col) == 4 and len(second_col) == 4
    assert min(second_col) > max(first_col)
    rows_y = {round(c["box_px"][1]) for c in cells if c["question"] <= 20 and c["letter"] == "A"}
    assert len(rows_y) == 20


def test_render_time_budget_at_300_dpi():
    sheets.render_sheet(4, "filled", "pencil", 1)  # warm-up (font and import caches)
    t0 = time.perf_counter()
    sheet = sheets.render_sheet(4, "filled", "pen", 2)
    elapsed = time.perf_counter() - t0
    assert sheet.truth["dpi"] == 300
    assert elapsed < 3.0, elapsed


@needs_b
def test_render_time_budget_specimen_at_300_dpi():
    sheets.render_sheet(1, "filled", "pencil", 1)
    t0 = time.perf_counter()
    sheets.render_sheet(2, "filled", "pen", 2)
    assert time.perf_counter() - t0 < 3.0


# --------------------------------------------------------------------------- hard negatives


@pytest.mark.parametrize("kind", sheets.HARD_NEGATIVE_KINDS)
def test_hard_negative_renders_with_truth(kind):
    hn = sheets.hard_negative(kind, 3, dpi=TEST_DPI)
    assert hn.image.mode == "RGB"
    assert abs(hn.image.width - 595.276 * TEST_DPI / 72) <= 1.0
    assert abs(hn.image.height - 841.89 * TEST_DPI / 72) <= 1.0
    t = hn.truth
    assert json.loads(json.dumps(t)) == t
    assert t["kind"] == kind
    assert t["expected_sheet"] is False
    assert t["expected_reader_outcome"] == "not_sheet"
    assert t["seed"] == 3 and t["dpi"] == TEST_DPI
    assert t["image_size_px"] == [hn.image.width, hn.image.height]
    lum = _lum(hn.image)
    assert lum.std() > 8, "page is nearly blank"
    assert (lum < 200).mean() > 0.002


def test_hard_negatives_differ_by_kind_and_seed_and_are_deterministic():
    images = {k: sheets.hard_negative(k, 3, dpi=TEST_DPI) for k in sheets.HARD_NEGATIVE_KINDS}
    kinds = list(images)
    for i, a in enumerate(kinds):
        for b in kinds[i + 1 :]:
            diff = np.abs(_lum(images[a].image) - _lum(images[b].image)).mean()
            assert diff > 3, (a, b, diff)
    for kind in kinds:
        again = sheets.hard_negative(kind, 3, dpi=TEST_DPI)
        assert again.image.tobytes() == images[kind].image.tobytes()
        assert again.truth == images[kind].truth
        other = sheets.hard_negative(kind, 4, dpi=TEST_DPI)
        assert other.image.tobytes() != images[kind].image.tobytes()


def test_circled_letters_column_has_ink_in_the_left_margin_and_text_beside():
    hn = sheets.hard_negative("circled_letters_column", 5, dpi=150)
    lum = _lum(hn.image)
    scale = 150 / 72
    margin = lum[:, : int(75 * scale)]
    body = lum[:, int(75 * scale) : int(520 * scale)]
    assert (margin < DARK).sum() > 500
    assert (body < DARK).sum() > (margin < DARK).sum()
    assert hn.truth["circled"] >= 8


def test_graph_paper_is_a_fine_regular_grid_and_notebook_has_a_margin_line():
    gp = _lum(sheets.hard_negative("graph_paper", 1, dpi=150).image)
    col_profile = (gp < 245).mean(axis=0)
    assert (col_profile > 0.9).sum() > 100  # a long line every millimetre or so
    nb = sheets.hard_negative("lined_notebook", 1, dpi=150)
    assert nb.truth["rules"] >= 15
    assert nb.truth["margin_x_pt"] > 0


def test_data_table_truth_lists_shape():
    t = sheets.hard_negative("data_table", 2, dpi=TEST_DPI).truth
    assert t["rows"] >= 8 and t["columns"] >= 3
