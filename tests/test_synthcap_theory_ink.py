"""synthcap T4: handwriting interference on theory pages and cover boxes.

Everything runs on small synthetic PDFs built here with PyMuPDF, so no fetched paper is needed;
two smoke tests at the bottom use a fetched cover when it is on this machine. Tests that render
handwriting are skipped when the vendored handwriting fonts are not in the font cache.

Each guard names the mutation that turns it red.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

import numpy as np
import pymupdf
import pytest
from PIL import Image

from scripts.synthcap import theory_ink
from scripts.synthcap.theory_ink import (
    SPLIT_FAMILIES,
    InkLayer,
    Region,
    composite,
    cover_ink,
    find_regions,
    ink_layer,
    split_persona,
)
from scripts.synthcap.vendor.hw import fonts

needs_fonts = pytest.mark.skipif(
    not fonts.cache_ready(), reason="vendored handwriting fonts are not in the font cache"
)

A4_W, A4_H = 595.276, 841.89
TOP = 0.06 * A4_H
FOOT = 0.93 * A4_H
DPI = 100
DOT_W = 0.278 * 11  # Helvetica dot advance at 11 pt
DOTS_N = 140
DOT_X0 = 57.0
DOT_X1 = DOT_X0 + DOTS_N * DOT_W
# PyMuPDF's word box for 11 pt Helvetica: 11.85 pt above the baseline, 3.3 pt below
DOT_ASC, DOT_DESC = 11.85, 3.3
DOT_ROWS = [130.0, 156.0, 570.0, 596.0, 622.0, 700.0]
RULED_YS = [270.0, 296.0]
# the test's own padding, deliberately NOT read from the module: if the module pads further,
# the in-region guard goes red
T_UP, T_DOWN = 22.0, 10.0


def _theory_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=A4_W, height=A4_H)
    helv = {"fontsize": 11, "fontname": "helv"}
    page.insert_text((57, 34), "SAMPLE PAPER HEADER", fontsize=8, fontname="helv")
    page.insert_text((57, 80), "1 (a) State two properties of a gas.", **helv)
    for y in (130.0, 156.0):
        page.insert_text((DOT_X0, y), "." * DOTS_N, **helv)
    page.insert_text((500, 156), "[2]", **helv)
    page.insert_text((57, 210), "2 The table shows some data.", **helv)
    for y in RULED_YS:
        page.draw_line((57, y), (538, y), width=0.5)
    page.insert_text((57, 360), "3 Calculate the speed of the car.", **helv)
    page.insert_text((57, 520), "4 Explain why ice floats on water.", **helv)
    for y in (570.0, 596.0, 622.0):
        page.insert_text((DOT_X0, y), "." * DOTS_N, **helv)
    page.insert_text((500, 622), "[3]", **helv)
    page.insert_text((57, 680), "5 State one use of a lens.", **helv)
    page.insert_text((DOT_X0, 700), "." * DOTS_N, **helv)
    page.insert_text((57, 730), "6 Name the process.", **helv)
    page.insert_text((50, 822), "UCLES 2025", fontsize=7, fontname="helv")
    page.insert_text((235, 822), "0625/41/M/J/24", fontsize=8, fontname="helv")
    page.insert_text((538, 836), "3", fontsize=9, fontname="helv")
    data = doc.tobytes()
    doc.close()
    return data


THEORY = _theory_pdf()


def _answer_boxes() -> list[tuple[float, float, float, float]]:
    """Padded writing areas for every answer line, built from the coordinates used above."""
    boxes = []
    for b in DOT_ROWS:
        boxes.append((DOT_X0, b - DOT_ASC - T_UP, DOT_X1, b + DOT_DESC + T_DOWN))
    for y in RULED_YS:
        boxes.append((57.0, y - 12.0 - T_UP, 538.0, y + 3.0 + T_DOWN))
    return boxes


def _line_bands() -> list[tuple[float, float, float, float]]:
    """The unpadded band of every answer line."""
    bands = [(DOT_X0, b - DOT_ASC, DOT_X1, b + DOT_DESC) for b in DOT_ROWS]
    bands += [(57.0, y - 12.0, 538.0, y + 3.0) for y in RULED_YS]
    return bands


WORKING_BOX = (57.0, 367.0, 538.0, 505.0)  # q3 text bottom to q4 text top, a little inside


def _words(pdf: bytes, index: int = 0) -> list[tuple[float, float, float, float, str]]:
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    out = [(w[0], w[1], w[2], w[3], w[4]) for w in doc[index].get_text("words")]
    doc.close()
    return out


def _is_dots(text: str) -> bool:
    return re.fullmatch(r"[.…_]{5,}", text) is not None


def _px(box: tuple[float, float, float, float], dpi: int = DPI, slack: int = 2):
    s = dpi / 72.0
    return (
        max(0, math.floor(box[0] * s) - slack),
        max(0, math.floor(box[1] * s) - slack),
        math.ceil(box[2] * s) + slack,
        math.ceil(box[3] * s) + slack,
    )


def _outside(layer: InkLayer, boxes, dpi: int = DPI) -> int:
    """Number of inked pixels that fall in none of ``boxes`` (points)."""
    alpha = np.asarray(layer.image)[..., 3]
    allowed = np.zeros(alpha.shape, bool)
    for box in boxes:
        x0, y0, x1, y1 = _px(box, dpi)
        allowed[y0:y1, x0:x1] = True
    return int(((alpha > 0) & ~allowed).sum())


def _ink_in(layer: InkLayer, box, dpi: int = DPI) -> int:
    alpha = np.asarray(layer.image)[..., 3]
    x0, y0, x1, y1 = _px(box, dpi, slack=0)
    return int((alpha[y0:y1, x0:x1] > 0).sum())


def _quiet(**kw):
    """Keyword arguments that switch every optional interference off."""
    return {"arrow_p": 0.0, "crossing_p": 0.0, "footer_note_p": 0.0, **kw}


def _run(seed: int = 1, density: float = 1.0, **kw) -> InkLayer:
    args = {"dpi": DPI, "density": density, "split": "dev", "seed": seed, "tier": "typical"}
    args.update(kw)
    return ink_layer(THEORY, 0, **args)


# ------------------------------------------------------------------------------ the font split


def test_split_families_are_frozen():
    # mutation: moving any family across the split, or letting Shadows Into Light in
    assert SPLIT_FAMILIES["dev"] == (
        "Caveat",
        "Kalam",
        "Patrick Hand",
        "Indie Flower",
        "Gochi Hand",
    )
    assert SPLIT_FAMILIES["heldout"] == (
        "Architects Daughter",
        "Reenie Beanie",
        "Covered By Your Grace",
    )
    assert not set(SPLIT_FAMILIES["dev"]) & set(SPLIT_FAMILIES["heldout"])
    every = set(SPLIT_FAMILIES["dev"]) | set(SPLIT_FAMILIES["heldout"])
    assert "Shadows Into Light" not in every
    assert every <= set(fonts.families())


@pytest.mark.parametrize("split", ["dev", "heldout"])
def test_persona_uses_only_its_split_for_both_fonts(split):
    # mutation: using the vendored make_persona (it draws from all nine families)
    other = "heldout" if split == "dev" else "dev"
    seen = set()
    for seed in range(300):
        p = split_persona(split, seed)
        assert p.primary_font in SPLIT_FAMILIES[split]
        assert p.secondary_font in SPLIT_FAMILIES[split]
        assert p.primary_font != p.secondary_font
        assert not {p.primary_font, p.secondary_font} & set(SPLIT_FAMILIES[other])
        assert "Shadows Into Light" not in (p.primary_font, p.secondary_font)
        seen.update((p.primary_font, p.secondary_font))
    assert seen == set(SPLIT_FAMILIES[split])  # every family of the split is reachable


def test_persona_is_deterministic_and_seed_sensitive():
    assert split_persona("dev", 5) == split_persona("dev", 5)
    assert len({split_persona("dev", s) for s in range(40)}) > 20
    assert split_persona("dev", 5) != split_persona("heldout", 5)


def test_unknown_split_is_rejected():
    with pytest.raises(ValueError, match="split"):
        split_persona("train", 1)


@needs_fonts
def test_every_phrase_is_drawable_in_every_split_font():
    # mutation: adding a phrase with a character no font or primitive can draw (such as "^")
    from scripts.synthcap.vendor.hw.strokes import FontStrokeSource

    src = FontStrokeSource()
    gen = np.random.default_rng(0)
    texts = [*theory_ink.ANSWER_PHRASES, *theory_ink.WORKING_BLOCKS_FLAT, *theory_ink.FOOTER_NOTES]
    for split in ("dev", "heldout"):
        for seed in range(3):
            p = split_persona(split, seed)
            for text in texts:
                src.line_ink(text, p, gen)  # raises UnsupportedCharacterError when undrawable


# ----------------------------------------------------------------------------------- regions


def test_find_regions_finds_every_answer_line_and_the_working_band():
    # mutation: shifting every region by a few points, dropping the ruled-line pass, or
    # dropping the working-space pass
    regions = find_regions(THEORY, 0)
    lines = sorted((r for r in regions if r.kind == "answer_line"), key=lambda r: (r.y0, r.x0))
    bands = sorted(_line_bands(), key=lambda b: (b[1], b[0]))
    assert len(lines) == len(bands)
    for region, band in zip(lines, bands, strict=True):
        got = (region.x0, region.y0, region.x1, region.y1)
        assert all(abs(g - e) <= 3.0 for g, e in zip(got, band, strict=True)), (got, band)
    working = [r for r in regions if r.kind == "working_space"]
    assert len(working) == 1
    w = working[0]
    assert w.y1 - w.y0 > 60
    assert WORKING_BOX[1] - 6 <= w.y0 <= WORKING_BOX[1] + 6
    assert WORKING_BOX[3] - 6 <= w.y1 <= WORKING_BOX[3] + 6
    assert w.x0 >= 50 and w.x1 <= 545


def test_regions_never_overlap_words_footer_or_top():
    # mutation: ignoring the word list when trimming, or the 6 % / 93 % limits
    words = [w for w in _words(THEORY) if not _is_dots(w[4])]
    regions = find_regions(THEORY, 0)
    assert regions
    for r in regions:
        assert r.y0 >= TOP - 1e-6
        assert r.y1 <= FOOT + 1e-6
        for x0, y0, x1, y1, text in words:
            overlap = min(r.x1, x1) > max(r.x0, x0) and min(r.y1, y1) > max(r.y0, y0)
            assert not overlap, (r, text)


def test_dots_row_is_trimmed_before_a_mark_bracket_on_the_same_line():
    # mutation: returning the whole dots word, which would run under "[4]"
    doc = pymupdf.open()
    page = doc.new_page(width=A4_W, height=A4_H)
    page.insert_text((57, 200), "." * 150, fontsize=11, fontname="helv")  # to about x = 516
    page.insert_text((505, 200), "[4]", fontsize=11, fontname="helv")
    pdf = doc.tobytes()
    doc.close()
    (line,) = [r for r in find_regions(pdf, 0) if r.kind == "answer_line"]
    bracket = next(w for w in _words(pdf) if w[4] == "[4]")
    assert line.x1 <= bracket[0], (line, bracket)
    assert line.x1 - line.x0 > 300


def test_tight_gaps_are_not_working_space():
    # mutation: a working-space threshold below 60 pt
    doc = pymupdf.open()
    page = doc.new_page(width=A4_W, height=A4_H)
    for i, y in enumerate(range(100, 790, 50)):  # a text line every 50 pt: gaps of about 35 pt
        page.insert_text((57, y), f"{i + 1} A question stem of ordinary length here.", fontsize=11)
    pdf = doc.tobytes()
    doc.close()
    assert [r for r in find_regions(pdf, 0) if r.kind == "working_space"] == []


def test_short_dotted_runs_in_a_sentence_are_not_answer_lines():
    # mutation: lowering the minimum width of a dots word
    doc = pymupdf.open()
    page = doc.new_page(width=A4_W, height=A4_H)
    page.insert_text((57, 200), "The ... is heated and the ........ rises.", fontsize=11)
    pdf = doc.tobytes()
    doc.close()
    assert [r for r in find_regions(pdf, 0) if r.kind == "answer_line"] == []


def test_region_is_a_frozen_dataclass_of_five_fields():
    r = Region("answer_line", 1.0, 2.0, 3.0, 4.0)
    assert (r.kind, r.x0, r.y0, r.x1, r.y1) == ("answer_line", 1.0, 2.0, 3.0, 4.0)
    with pytest.raises(AttributeError):
        r.x0 = 9.0  # type: ignore[misc]


# ------------------------------------------------------------------------- density and layout


def test_density_zero_is_an_empty_transparent_layer_even_in_the_hard_tier():
    # mutation: drawing a footer note or arrow when nothing else was written
    layer = _run(density=0.0, tier="hard", footer_note_p=1.0, arrow_p=1.0, crossing_p=1.0)
    arr = np.asarray(layer.image)
    assert arr.shape == (math.ceil(A4_H * DPI / 72), math.ceil(A4_W * DPI / 72), 4)
    assert int(arr[..., 3].max()) == 0
    assert layer.truth["density_requested"] == 0.0
    assert layer.truth["density_achieved"] == 0.0
    assert layer.truth["strings"] == []
    assert layer.truth["footer_note"] is False


@needs_fonts
def test_density_one_fills_every_answer_line():
    # mutation: skipping the last line, or a fit step that drops lines silently
    layer = _run(seed=3, density=1.0, **_quiet())
    assert layer.truth["density_achieved"] == 1.0
    assert layer.truth["answer_lines_total"] == len(_line_bands())
    for band in _line_bands():
        assert _ink_in(layer, band) > 40, band
    assert _ink_in(layer, WORKING_BOX) > 40  # the working band is filled at density 1 too


@needs_fonts
def test_density_half_fills_about_half_over_many_seeds():
    # mutation: ignoring density (always filling), or rounding it up
    achieved = [_run(seed=s, density=0.5, **_quiet()).truth["density_achieved"] for s in range(20)]
    assert 0.3 < float(np.mean(achieved)) < 0.7
    assert min(achieved) < 0.5 < max(achieved) or len(set(achieved)) > 1


@needs_fonts
def test_inked_lines_in_truth_match_pixels():
    # mutation: reporting a line as filled when nothing was drawn
    layer = _run(seed=11, density=0.5, **_quiet())
    filled = [r for r in layer.truth["regions"] if r["kind"] == "answer_line" and r["filled"]]
    empty = [r for r in layer.truth["regions"] if r["kind"] == "answer_line" and not r["filled"]]
    assert len(filled) == layer.truth["answer_lines_filled"]
    for r in filled:
        assert r["text"]
        assert _ink_in(layer, (r["x0"], r["y0"], r["x1"], r["y1"])) > 20
    for r in empty:
        band = (r["x0"], r["y0"] + 4, r["x1"], r["y1"] - 4)
        # an empty line can still carry the tail of the line below's ascenders, never a text line
        assert (
            _ink_in(layer, band) < 0.6 * _ink_in(layer, (r["x0"], r["y0"], r["x1"], r["y1"])) + 400
        )


# ---------------------------------------------------------------------- where the ink may go


@needs_fonts
@pytest.mark.parametrize("tier", ["clean", "typical", "hard"])
@pytest.mark.parametrize("split", ["dev", "heldout"])
def test_ink_stays_inside_answer_and_working_regions(tier, split):
    # mutation: shifting the regions or the baseline (the next test proves this guard can fail),
    # or letting a canvas run past the pads
    boxes = [*_answer_boxes(), WORKING_BOX]
    for seed in range(3):
        layer = _run(seed=seed, density=1.0, tier=tier, split=split, **_quiet())
        assert _outside(layer, boxes) == 0, (tier, split, seed)


@needs_fonts
def test_the_region_guard_goes_red_when_regions_are_shifted():
    layer = _run(seed=2, density=1.0, **_quiet())
    boxes = [*_answer_boxes(), WORKING_BOX]
    assert _outside(layer, boxes) == 0
    shifted = [(x0, y0 + 40, x1, y1 + 40) for x0, y0, x1, y1 in boxes]
    assert _outside(layer, shifted) > 500  # a 40 pt shift leaves a lot of ink outside


@needs_fonts
@pytest.mark.parametrize("split", ["dev", "heldout"])
def test_ink_never_touches_printed_words(split):
    # mutation: padding the canvas over the question text above a dotted line
    words = [w for w in _words(THEORY) if not _is_dots(w[4])]
    layer = _run(seed=4, density=1.0, split=split, **_quiet())
    alpha = np.asarray(layer.image)[..., 3]
    s = DPI / 72.0
    for x0, y0, x1, y1, text in words:
        if y0 < TOP or y1 > FOOT:
            continue
        sub = alpha[
            math.ceil(y0 * s) + 1 : math.floor(y1 * s) - 1,
            math.ceil(x0 * s) + 1 : math.floor(x1 * s) - 1,
        ]
        assert int((sub > 0).sum()) == 0, text


@needs_fonts
def test_top_band_and_footer_band_are_clean_without_the_footer_note():
    # mutation: letting a pad or arrow reach the footer band
    layer = _run(seed=5, density=1.0, tier="hard", **_quiet())
    alpha = np.asarray(layer.image)[..., 3]
    s = DPI / 72.0
    assert int(alpha[: math.floor(TOP * s)].max()) == 0
    assert int(alpha[math.ceil(FOOT * s) :].max()) == 0
    assert layer.truth["footer_note"] is False


@needs_fonts
def test_footer_note_only_in_the_hard_tier_and_only_when_flagged():
    # mutation: writing the note in other tiers, or in the footer without the flag
    s = DPI / 72.0
    foot_row = math.floor(FOOT * s)
    for tier in ("clean", "typical"):
        layer = _run(seed=6, density=1.0, tier=tier, **_quiet(footer_note_p=1.0))
        assert layer.truth["footer_note"] is False
        assert int(np.asarray(layer.image)[foot_row:, :, 3].max()) == 0
    layer = _run(seed=6, density=1.0, tier="hard", **_quiet(footer_note_p=1.0))
    assert layer.truth["footer_note"] is True
    assert layer.truth["footer_note_text"]
    rect = tuple(layer.truth["footer_note_rect"])
    assert rect[1] >= FOOT - 1e-6 and rect[3] <= A4_H
    footer_words = [w for w in _words(THEORY) if w[3] > FOOT]
    for x0, y0, x1, y1, _t in footer_words:
        assert not (min(rect[2], x1) > max(rect[0], x0) and min(rect[3], y1) > max(rect[1], y0))
    foot_ink = np.asarray(layer.image)[foot_row:, :, 3]
    assert int((foot_ink > 0).sum()) > 30
    # everything inked in the footer band lies inside the recorded note rectangle
    boxes = [*_answer_boxes(), WORKING_BOX, rect]
    assert _outside(layer, boxes) == 0


@needs_fonts
def test_footer_note_probability_comes_from_params():
    # mutation: hard-coding the probability: with the parameter at 0.05 the note is rare
    from scripts.synthcap.params import Params

    assert Params.load().tier_range("ink.theory_footer_note_hard_p", "hard")[0] == pytest.approx(
        theory_ink.footer_note_probability("hard")
    )
    assert theory_ink.footer_note_probability("typical") == 0.0
    assert theory_ink.footer_note_probability("clean") == 0.0
    notes = sum(
        _run(seed=s, density=1.0, tier="hard", dpi=50, arrow_p=0.0, crossing_p=0.0).truth[
            "footer_note"
        ]
        for s in range(60)
    )
    assert notes <= 12  # about 5 % of 60 pages, never most of them


@needs_fonts
def test_crossings_out_are_recorded_and_stay_inside_the_line_areas():
    # mutation: striking through a different row, or a strike that drifts out of the line area
    layer = _run(seed=7, density=1.0, **_quiet(crossing_p=1.0))
    crossings = layer.truth["crossings_out"]
    assert len(crossings) >= 3
    for c in crossings:
        assert c["kind"] in {"single", "double", "scribble"}
        assert c["word"]
        assert _ink_in(layer, tuple(c["rect"])) > 10
    assert _outside(layer, [*_answer_boxes(), WORKING_BOX]) == 0
    for c in crossings:  # the struck word is in what was written but not in the surviving text
        entry = layer.truth["regions"][c["region"]]
        assert len(entry["written"].split()) == len(entry["text"].split()) + 1
    plain = _run(seed=7, density=1.0, **_quiet(crossing_p=0.0))
    assert plain.truth["crossings_out"] == []


@needs_fonts
def test_margin_arrows_sit_in_the_margin_and_are_recorded():
    # mutation: placing an arrow over the text column, or not recording it
    layer = _run(seed=8, density=1.0, tier="typical", **_quiet(arrow_p=1.0))
    arrows = layer.truth["margin_arrows"]
    assert 1 <= len(arrows) <= 3
    words = [w for w in _words(THEORY) if not _is_dots(w[4])]
    for a in arrows:
        x0, y0, x1, y1 = a["rect"]
        assert x1 < 55 or x0 > 540, a  # left margin ends at the text, right starts after it
        assert x0 >= 0 and x1 <= A4_W and y0 >= TOP and y1 <= FOOT
        assert not any(
            min(x1, w[2]) > max(x0, w[0]) and min(y1, w[3]) > max(y0, w[1]) for w in words
        )
        assert _ink_in(layer, (x0, y0, x1, y1)) > 20
    assert (
        _outside(layer, [*_answer_boxes(), WORKING_BOX, *(tuple(a["rect"]) for a in arrows)]) == 0
    )
    for seed in range(4):  # the clean tier's default rates carry no interference at all
        clean = _run(seed=seed, density=1.0, tier="clean")
        assert clean.truth["margin_arrows"] == []
        assert clean.truth["crossings_out"] == []


# ------------------------------------------------------------- determinism, size, hold-outs


@needs_fonts
def test_same_inputs_give_identical_bytes_and_truth():
    # mutation: any use of global random state or the clock
    a = _run(seed=9, density=0.7, tier="hard")
    b = _run(seed=9, density=0.7, tier="hard")
    assert a.image.tobytes() == b.image.tobytes()
    assert json.dumps(a.truth, sort_keys=True) == json.dumps(b.truth, sort_keys=True)
    c = _run(seed=10, density=0.7, tier="hard")
    assert c.image.tobytes() != a.image.tobytes()
    other_page = ink_layer(THEORY, 0, dpi=DPI, density=0.7, split="dev", seed=9, tier="hard")
    assert other_page.image.tobytes() == a.image.tobytes()


def test_truth_is_json_serialisable():
    layer = _run(seed=1, density=0.0)
    json.dumps(layer.truth)


@pytest.mark.parametrize("dpi", [72, 100, 150, 300])
def test_image_is_exactly_the_page_render_size(dpi):
    # mutation: floor or round instead of ceil, or a hard-coded 300 dpi
    doc = pymupdf.open(stream=THEORY, filetype="pdf")
    pix = doc[0].get_pixmap(dpi=dpi, alpha=False)
    doc.close()
    layer = ink_layer(THEORY, 0, dpi=dpi, density=0.0, split="dev", seed=1)
    assert layer.image.size == (pix.width, pix.height)
    assert layer.image.mode == "RGBA"


@needs_fonts
def test_written_layer_matches_page_size_and_has_ink():
    doc = pymupdf.open(stream=THEORY, filetype="pdf")
    pix = doc[0].get_pixmap(dpi=DPI, alpha=False)
    doc.close()
    layer = _run(seed=1, density=1.0)
    assert layer.image.size == (pix.width, pix.height)
    assert int(np.asarray(layer.image)[..., 3].max()) > 200  # opaque where inked


@needs_fonts
@pytest.mark.parametrize("split", ["dev", "heldout"])
def test_truth_fonts_stay_inside_the_split(split):
    # mutation: a persona drawn from every family
    other = "heldout" if split == "dev" else "dev"
    for seed in range(4):
        layer = _run(seed=seed, density=1.0, split=split, **_quiet())
        used = set(layer.truth["fonts_used"])
        assert used <= set(SPLIT_FAMILIES[split])
        assert not used & set(SPLIT_FAMILIES[other])
        assert "Shadows Into Light" not in used
        assert layer.truth["persona"]["primary_font"] in SPLIT_FAMILIES[split]
        assert layer.truth["split"] == split


@needs_fonts
def test_heldout_uses_different_personas_than_dev_for_the_same_seed():
    a = _run(seed=12, density=1.0, split="dev", **_quiet())
    b = _run(seed=12, density=1.0, split="heldout", **_quiet())
    assert a.truth["persona"] != b.truth["persona"]
    assert a.image.tobytes() != b.image.tobytes()


# ----------------------------------------------------------------------------------- covers


def _label_cover() -> bytes:
    """A cover with printed labels, like tests/missing_pages_synth._cover_page plus number boxes."""
    doc = pymupdf.open()
    page = doc.new_page(width=A4_W, height=A4_H)
    page.insert_text((60, 90), "Cambridge IGCSE", fontsize=22, fontname="helv")
    page.draw_rect(pymupdf.Rect(60, 170, 535, 230), width=1.0)
    page.draw_line((70, 195), (520, 195), width=0.5)
    page.insert_text((70, 190), "Candidate name", fontsize=9, fontname="helv")
    page.insert_text((70, 262), "Centre number", fontsize=9, fontname="helv")
    page.draw_rect(pymupdf.Rect(150, 250, 262, 272), width=1.0)
    page.insert_text((300, 262), "Candidate number", fontsize=9, fontname="helv")
    page.draw_rect(pymupdf.Rect(392, 250, 474, 272), width=1.0)
    page.insert_text(
        (60, 330),
        "Write your Centre number, candidate number and name on all the work you hand in.",
        fontsize=9,
        fontname="helv",
    )
    data = doc.tobytes()
    doc.close()
    return data


NAME_BOX = (60.0, 170.0, 535.0, 230.0)
CENTRE_BOX = (150.0, 250.0, 262.0, 272.0)
CAND_BOX = (392.0, 250.0, 474.0, 272.0)


def _vector_cover() -> bytes:
    """A 2024-style cover: labels are drawn outlines (not text), boxes are cell rows."""
    doc = pymupdf.open()
    page = doc.new_page(width=A4_W, height=A4_H)
    page.draw_rect(pymupdf.Rect(128.1, 140.3, 538.1, 174.3), width=0.5)
    for rect, n in (
        (pymupdf.Rect(128.1, 182.8, 251.5, 216.8), 5),
        (pymupdf.Rect(439.6, 182.8, 538.1, 216.8), 4),
    ):
        page.draw_rect(rect, width=0.5)
        for i in range(1, n):
            x = rect.x0 + rect.width * i / n
            page.draw_line((x, rect.y0), (x, rect.y1), width=0.5)
    page.insert_text(
        (57, 392),
        "Write your name, centre number and candidate number in the boxes at the top of the page.",
        fontsize=9,
        fontname="helv",
    )
    data = doc.tobytes()
    doc.close()
    return data


V_NAME = (128.1, 140.3, 538.1, 174.3)
V_CENTRE = (128.1, 182.8, 251.5, 216.8)
V_CAND = (439.6, 182.8, 538.1, 216.8)


def _no_box_cover() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=A4_W, height=A4_H)
    page.insert_text((60, 90), "Cambridge IGCSE", fontsize=22, fontname="helv")
    page.insert_text(
        (60, 355),
        "Write your Centre number, candidate number and name on all the work you hand in.",
        fontsize=9,
        fontname="helv",
    )
    data = doc.tobytes()
    doc.close()
    return data


@needs_fonts
def test_cover_labels_found_and_boxes_filled():
    # mutation: filling the wrong box, writing outside the box, or skipping a field
    layer = cover_ink(_label_cover(), dpi=DPI, split="dev", seed=3)
    t = layer.truth
    assert t["filled"] is True
    assert t["route"] == "labels"
    assert set(t["strings"]) == {"name", "centre_number", "candidate_number"}
    assert re.fullmatch(r"\d{5}", t["strings"]["centre_number"])
    assert re.fullmatch(r"\d{4}", t["strings"]["candidate_number"])
    assert t["strings"]["name"].strip()
    assert _outside(layer, [NAME_BOX, CENTRE_BOX, CAND_BOX]) == 0
    assert _ink_in(layer, (*NAME_BOX[:2], NAME_BOX[2], NAME_BOX[3])) > 100
    assert _ink_in(layer, CENTRE_BOX) > 40
    assert _ink_in(layer, CAND_BOX) > 40
    # the name is written to the right of its printed label, never over it
    assert _ink_in(layer, (60, 170, 125, 230)) == 0
    assert layer.image.size == (math.ceil(A4_W * DPI / 72), math.ceil(A4_H * DPI / 72))


@needs_fonts
def test_cover_vector_labels_found_by_box_geometry_one_digit_per_cell():
    # mutation: requiring label words, or writing the digits in one lump
    layer = cover_ink(_vector_cover(), dpi=DPI, split="heldout", seed=4)
    t = layer.truth
    assert t["filled"] is True
    assert t["route"] == "geometry"
    assert _outside(layer, [V_NAME, V_CENTRE, V_CAND]) == 0
    assert _ink_in(layer, V_NAME) > 100
    for box, n in ((V_CENTRE, 5), (V_CAND, 4)):
        for i in range(n):
            cell = (
                box[0] + (box[2] - box[0]) * i / n + 1.5,
                box[1] + 1.5,
                box[0] + (box[2] - box[0]) * (i + 1) / n - 1.5,
                box[3] - 1.5,
            )
            assert _ink_in(layer, cell) > 15, (box, i)


@needs_fonts
def test_cover_without_boxes_is_empty_and_says_so():
    # mutation: guessing a box position from the instruction sentence
    layer = cover_ink(_no_box_cover(), dpi=DPI, split="dev", seed=3)
    assert layer.truth == {"filled": False}
    assert int(np.asarray(layer.image)[..., 3].max()) == 0
    assert layer.image.size == (math.ceil(A4_W * DPI / 72), math.ceil(A4_H * DPI / 72))


@needs_fonts
def test_cover_is_deterministic_and_seed_sensitive():
    a = cover_ink(_label_cover(), dpi=DPI, split="dev", seed=5)
    b = cover_ink(_label_cover(), dpi=DPI, split="dev", seed=5)
    c = cover_ink(_label_cover(), dpi=DPI, split="dev", seed=6)
    assert a.image.tobytes() == b.image.tobytes()
    assert a.truth == b.truth
    assert a.truth["strings"] != c.truth["strings"]


@needs_fonts
@pytest.mark.parametrize("split", ["dev", "heldout"])
def test_cover_persona_stays_in_split(split):
    layer = cover_ink(_label_cover(), dpi=DPI, split=split, seed=7)
    assert set(layer.truth["fonts_used"]) <= set(SPLIT_FAMILIES[split])


# ------------------------------------------------------------------------------- composite


def test_composite_changes_pixels_only_where_alpha_is_positive():
    # mutation: pasting the whole layer, ignoring alpha, or drawing opaque over transparent
    rng = np.random.default_rng(0)
    page = Image.fromarray(rng.integers(150, 255, (60, 80, 3), dtype=np.uint8), "RGB")
    layer_arr = np.zeros((60, 80, 4), np.uint8)
    layer_arr[10:30, 20:50] = (20, 40, 160, 255)
    layer_arr[35:45, 5:25] = (20, 40, 160, 90)
    layer = InkLayer(Image.fromarray(layer_arr, "RGBA"), {})
    out = composite(page, layer)
    assert out.mode == "RGB" and out.size == page.size
    before, after = np.asarray(page), np.asarray(out)
    changed = (before != after).any(axis=2)
    assert not changed[layer_arr[..., 3] == 0].any()
    assert changed[layer_arr[..., 3] > 0].all()
    assert (after[10:30, 20:50] == (20, 40, 160)).all()  # opaque ink replaces the page
    half = after[35:45, 5:25].astype(int)
    expect = before[35:45, 5:25].astype(float) * (1 - 90 / 255) + np.array([20, 40, 160]) * 90 / 255
    assert np.abs(half - expect).max() <= 1.5  # a partly transparent stroke blends


def test_composite_of_an_empty_layer_is_the_identity_and_size_mismatch_raises():
    page = Image.new("RGB", (40, 30), (240, 240, 235))
    empty = InkLayer(Image.new("RGBA", (40, 30), (0, 0, 0, 0)), {})
    assert composite(page, empty).tobytes() == page.tobytes()
    with pytest.raises(ValueError, match="size"):
        composite(page, InkLayer(Image.new("RGBA", (41, 30), (0, 0, 0, 0)), {}))


@needs_fonts
def test_written_layer_composited_on_white_matches_a_multiply_render():
    # the layer's alpha and colour reproduce the renderer's result over white paper
    layer = _run(seed=2, density=1.0, **_quiet())
    page = Image.new("RGB", layer.image.size, (255, 255, 255))
    out = np.asarray(composite(page, layer)).astype(int)
    assert out.min() < 120  # real dark ink
    # no colour channel went above white and ink is darker than paper where alpha is high
    assert out.max() <= 255
    hi = np.asarray(layer.image)[..., 3] > 200
    assert (out[hi].min(axis=1) < 160).all()


# -------------------------------------------------------------------------------- provenance


HW = Path(theory_ink.__file__).parent / "vendor" / "hw"


def _original_sha(name: str) -> str:
    """sha256 of the vendored file with the import rewrite reversed."""
    text = (HW / name).read_text(encoding="utf-8")
    if name.endswith(".py"):
        text = re.sub(
            r"^(\s*)from \. import ", r"\1from scripts.synth_written.hw import ", text, flags=re.M
        )
        text = re.sub(
            r"^(\s*)from \.(\w+) import ",
            r"\1from scripts.synth_written.hw.\2 import ",
            text,
            flags=re.M,
        )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_provenance_lists_the_true_sha256_of_every_original():
    # mutation: editing a vendored file beyond the documented import rewrite
    prov = (HW / "PROVENANCE.md").read_text(encoding="utf-8")
    assert "a0e0a0f8" in prov
    rows = dict(re.findall(r"\|\s*`([\w.]+)`\s*\|\s*([0-9a-f]{64})\s*\|", prov))
    expected = {
        "fonts.py",
        "ink.py",
        "pen.py",
        "persona.py",
        "render.py",
        "strokes.py",
        "symbols.py",
        "fonts.lock.json",
    }
    assert set(rows) == expected
    for name, sha in rows.items():
        assert _original_sha(name) == sha, name


def test_vendored_package_has_no_scripts_synth_written_imports_left():
    for path in HW.glob("*.py"):
        assert "synth_written" not in "".join(
            line
            for line in path.read_text(encoding="utf-8").splitlines(True)
            if line.lstrip().startswith(("from", "import"))
        ), path.name


def test_no_lemely_import_in_the_module():
    src = Path(theory_ink.__file__).read_text(encoding="utf-8")
    assert not re.search(r"^\s*(from|import)\s+lemely", src, flags=re.M)


# ------------------------------------------------------------------------- real-pool smoke

POOL_2018 = Path(
    "/home/sico/.cache/lemely-synth/scratch/launch-fetch/isolated/0625/m18/"
    "0625_m18_qp_42.pdf/0625_m18_qp_42.pdf"
)
_SPECIMEN_2024 = "/tmp/opencode/corpus2/0625/CAIE/igcse/physics-0625/2024/s24/0625_s24_qp_41.pdf"  # noqa: S108
SPECIMEN_2024 = Path(_SPECIMEN_2024)  # a read-only fetched specimen, nothing is written there


@needs_fonts
@pytest.mark.skipif(not POOL_2018.exists(), reason="fetched pool not on this machine")
def test_real_2018_cover_is_filled_through_box_geometry_and_a_page_without_boxes_is_not():
    # mutation: guessing boxes on a page that has none
    pdf = POOL_2018.read_bytes()
    layer = cover_ink(pdf, dpi=72, split="dev", seed=1)
    assert layer.truth["filled"] is True
    assert layer.truth["route"] == "geometry"
    assert set(layer.truth["strings"]) == {"name", "centre_number", "candidate_number"}
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    doc.select([2])  # a question page: no name or number boxes
    body_only = doc.tobytes()
    doc.close()
    assert cover_ink(body_only, dpi=72, split="dev", seed=1).truth == {"filled": False}


@needs_fonts
@pytest.mark.skipif(not SPECIMEN_2024.exists(), reason="2024 specimen not on this machine")
def test_real_2024_cover_is_filled_through_box_geometry():
    layer = cover_ink(SPECIMEN_2024.read_bytes(), dpi=72, split="dev", seed=1)
    assert layer.truth["filled"] is True
    assert layer.truth["route"] == "geometry"


@pytest.mark.skipif(not POOL_2018.exists(), reason="fetched pool not on this machine")
def test_real_theory_page_has_regions_clear_of_words():
    pdf = POOL_2018.read_bytes()
    words = [w for w in _words(pdf, 2) if not _is_dots(w[4])]
    regions = find_regions(pdf, 2)
    assert sum(r.kind == "answer_line" for r in regions) >= 3
    for r in regions:
        for x0, y0, x1, y1, _t in words:
            assert not (min(r.x1, x1) > max(r.x0, x0) and min(r.y1, y1) > max(r.y0, y0))
