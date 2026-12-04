"""The handwriting text renderer: determinism, layout, overflow, strikes, ink, the seam.

Most tests drive a trivial fake StrokeSource so they need no font cache and run in CI.
Tests that need the real fonts skip when ``~/.cache/lemely-synth/fonts`` is missing.
"""

from __future__ import annotations

import dataclasses
import math
import random
from collections.abc import Sequence
from typing import cast

import numpy as np
import pytest
from PIL import Image

from scripts.synth_written.hw import fonts, render, symbols
from scripts.synth_written.hw.persona import WriterPersona, make_persona, make_personas
from scripts.synth_written.hw.render import RenderResult, Strike, render_text
from scripts.synth_written.hw.strokes import FontStrokeSource, GlyphInk

DPI = 100
PPP = DPI / 72  # pixels per point
needs_cache = pytest.mark.skipif(
    not fonts.cache_ready(),
    reason="font cache missing; run: python -I scripts/synth_written/hw/fonts.py fetch",
)


def _persona(pen: str = "blue", sigma: float = 0.7) -> WriterPersona:
    return dataclasses.replace(
        make_persona("t", 3),
        pen=pen,  # type: ignore[arg-type]
        primary_font="Kalam",
        secondary_font="Patrick Hand",
        x_height_mm=2.6,
        slant_deg=6.0,
        letter_spacing=1.0,
        neatness_sigma=sigma,
        pressure=0.75,
    )


class Bars:
    """Fake StrokeSource: every non-space character is a vertical bar one x-height tall."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, WriterPersona, object]] = []

    def line_ink(
        self, text: str, persona: WriterPersona, rng: np.random.Generator
    ) -> Sequence[GlyphInk]:
        self.calls.append((text, persona, rng))
        bar = np.array([[0.15, 0.0], [0.15, 1.0]])
        return [
            GlyphInk(c, 0.55)
            if c == " "
            else GlyphInk(c, 0.55, strokes=(bar,), stroke_w=0.14, origin="bars")
            for c in text
        ]


def _canvas(w: int = 640, h: int = 420) -> Image.Image:
    return Image.new("RGB", (w, h), (255, 255, 255))


def _draw(
    lines, *, seed=1, persona=None, source=None, canvas=None, origin=(30.0, 60.0), width=400.0, **kw
):
    canvas = canvas if canvas is not None else _canvas()
    result = render_text(
        canvas, DPI, lines, origin, width, persona or _persona(), seed,
        source=source if source is not None else Bars(), **kw,
    )  # fmt: skip
    return canvas, result


def _ink_mask(canvas: Image.Image) -> np.ndarray:
    return np.asarray(canvas).min(axis=2) < 250


# ------------------------------------------------------------------ determinism


def test_same_seed_gives_identical_pixels_and_different_seed_differs():
    a, ra = _draw(["hello world", "= 24 N"], seed=11)
    b, rb = _draw(["hello world", "= 24 N"], seed=11)
    c, _ = _draw(["hello world", "= 24 N"], seed=12)
    assert a.tobytes() == b.tobytes()
    assert ra == rb
    assert a.tobytes() != c.tobytes()


def test_a_different_persona_changes_the_pixels():
    a, _ = _draw(["hello world"], persona=_persona("blue"))
    b, _ = _draw(["hello world"], persona=_persona("black"))
    assert a.tobytes() != b.tobytes()


def test_global_random_state_is_neither_read_nor_disturbed():
    random.seed(1)
    np.random.seed(1)
    py_before, np_before = random.getstate(), cast("tuple", np.random.get_state())
    a, _ = _draw(["hello world"], seed=4)
    assert random.getstate() == py_before
    assert np.array_equal(cast("tuple", np.random.get_state())[1], np_before[1])
    random.seed(999)
    np.random.seed(999)
    b, _ = _draw(["hello world"], seed=4)
    assert a.tobytes() == b.tobytes()


def test_a_line_does_not_change_when_a_later_line_is_edited():
    a, _ = _draw(["first line", "second"], seed=2)
    b, _ = _draw(["first line", "totally different second"], seed=2)
    top = int(68 * PPP)  # the first line ends near y=66pt; the second starts near 71pt
    assert np.array_equal(np.asarray(a)[:top], np.asarray(b)[:top])


def test_negative_seed_is_rejected_cleanly():
    with pytest.raises(ValueError, match="seed"):
        _draw(["x"], seed=-1)


# ------------------------------------------------------------------ geometry


def test_draws_in_place_and_reports_per_line_boxes_in_points():
    canvas, res = _draw(["hello world", "= 24 N", "ok"])
    assert isinstance(res, RenderResult)
    assert _ink_mask(canvas).any()
    assert len(res.line_bboxes) == 3
    assert res.glyph_count == len("helloworld") + len("=24N") + len("ok")
    for x0, y0, x1, y1 in res.line_bboxes:
        assert 0 <= x0 < x1 <= 640 / PPP and 0 <= y0 < y1 <= 420 / PPP
    assert res.line_bboxes[0][1] < res.line_bboxes[1][1] < res.line_bboxes[2][1]
    assert not res.overflow and not res.clipped


def test_bbox_covers_exactly_the_inked_pixels():
    canvas, res = _draw(["hello world"])
    ys, xs = np.nonzero(np.asarray(canvas).min(axis=2) < 255)
    x0, y0, x1, y1 = res.line_bboxes[0]
    assert xs.min() >= math.floor(x0 * PPP) and xs.max() < math.ceil(x1 * PPP)
    assert ys.min() >= math.floor(y0 * PPP) and ys.max() < math.ceil(y1 * PPP)
    assert xs.min() - x0 * PPP < 2 and y1 * PPP - ys.max() < 2 + 1  # and the box is tight


def test_origin_is_the_left_end_of_the_first_baseline():
    _, res = _draw(["hello world"], origin=(50.0, 100.0))
    x0, y0, x1, y1 = res.line_bboxes[0]
    xh_pt = 2.6 * 72 / 25.4
    assert 46 < x0 < 56  # starts at the origin, give or take the glyph's own offset
    assert y1 - 100.0 < 0.9 * xh_pt  # nothing hangs far below the baseline
    assert 100.0 - y0 < 2.2 * xh_pt  # bars are one x-height tall


def test_explicit_pitch_spaces_the_lines_and_the_default_follows_the_x_height():
    _, res = _draw(["aaa", "aaa"], pitch_pt=30.0)
    gap = res.line_bboxes[1][3] - res.line_bboxes[0][3]
    assert gap == pytest.approx(30.0, abs=7.0)
    _, res = _draw(["aaa", "aaa"])
    xh_pt = 2.6 * 72 / 25.4
    gap = res.line_bboxes[1][3] - res.line_bboxes[0][3]
    assert gap == pytest.approx(render.DEFAULT_PITCH_XH * xh_pt, abs=7.0)


def test_baseline_wanders_but_stays_close_to_the_line():
    canvas, res = _draw(["a" * 60], width=900.0, canvas=_canvas(1100, 200), origin=(10.0, 80.0))
    cols = _ink_mask(canvas)
    bottoms = [np.nonzero(cols[:, x])[0].max() for x in range(cols.shape[1]) if cols[:, x].any()]
    spread = (max(bottoms) - min(bottoms)) / PPP
    assert 0.5 < spread < 12.0


# ------------------------------------------------------------------ overflow and wrapping


def test_a_word_wider_than_the_box_sets_overflow_and_is_drawn_whole():
    word = "Supercalifragilistic"
    canvas, res = _draw([word], width=40.0)
    assert res.overflow
    assert res.glyph_count == len(word)  # nothing silently dropped
    assert res.line_bboxes[0][2] - res.line_bboxes[0][0] > 40.0  # it really overruns


def test_text_that_fits_one_row_does_not_overflow():
    _, res = _draw(["hello world"], width=400.0)
    assert not res.overflow
    assert len(res.row_bboxes) == 1 and res.row_lines == (0,)


def test_long_lines_wrap_at_spaces_and_nothing_is_lost():
    text = "the quick brown fox jumps over the lazy dog and keeps running"
    _, res = _draw([text, "end"], width=120.0, canvas=_canvas(640, 600))
    assert not res.overflow
    assert len(res.row_bboxes) > 2
    assert res.row_lines[0] == 0 and res.row_lines[-1] == 1
    assert set(res.row_lines) == {0, 1}
    assert res.glyph_count == len(text.replace(" ", "")) + 3
    for x0, _, x1, _ in res.row_bboxes:
        assert x1 - x0 <= 120.0 + 8.0  # slack for slant and offset
    ys = [b[3] for b in res.row_bboxes]
    assert ys == sorted(ys) and len(set(round(y) for y in ys)) == len(ys)  # one row below another


def test_wrap_can_be_switched_off_and_then_overflow_is_reported():
    text = "the quick brown fox jumps over the lazy dog"
    _, res = _draw([text], width=100.0, wrap=False)
    assert res.overflow
    assert len(res.row_bboxes) == 1
    assert res.glyph_count == len(text.replace(" ", ""))


def test_ink_running_off_the_canvas_is_reported_not_hidden():
    _, res = _draw(["aaaaaaaaaaaaaaaaaaaaaaaa"], width=2000.0, canvas=_canvas(120, 200))
    assert res.clipped
    assert res.glyph_count == 24


def test_blank_lines_keep_their_place():
    _, res = _draw(["aaa", "", "aaa"])
    assert len(res.line_bboxes) == 3
    gap = res.line_bboxes[2][3] - res.line_bboxes[0][3]
    assert gap > 1.6 * (2.6 * 72 / 25.4) * render.DEFAULT_PITCH_XH * 0.9


# ------------------------------------------------------------------ strikes


@pytest.mark.parametrize("kind", ["single", "double", "scribble"])
def test_strike_changes_pixels_only_within_the_struck_lines_bbox(kind):
    lines = ["alpha beta", "gamma delta", "epsilon zeta"]
    base_canvas, base = _draw(lines, seed=5)
    hit_canvas, hit = _draw(lines, seed=5, strikes=[Strike(1, kind)])
    a, b = np.asarray(base_canvas).astype(int), np.asarray(hit_canvas).astype(int)
    diff = np.any(a != b, axis=2)
    assert diff.any(), "the strike drew nothing"
    ys, xs = np.nonzero(diff)
    x0, y0, x1, y1 = hit.line_bboxes[1]
    assert xs.min() >= math.floor(x0 * PPP) and xs.max() < math.ceil(x1 * PPP)
    assert ys.min() >= math.floor(y0 * PPP) and ys.max() < math.ceil(y1 * PPP)
    assert hit.strikes == (Strike(1, kind),)
    assert base.strikes == ()
    for i in (0, 2):  # neighbours are untouched
        assert hit.line_bboxes[i] == base.line_bboxes[i]


def test_strike_kinds_leave_different_amounts_of_ink():
    lines = ["alpha beta gamma"]
    ink = {}
    for kind in ("single", "double", "scribble"):
        c, _ = _draw(lines, seed=5, strikes=[Strike(0, kind)])
        ink[kind] = int(_ink_mask(c).sum())
    base = int(_ink_mask(_draw(lines, seed=5)[0]).sum())
    assert base < ink["single"] < ink["double"] < ink["scribble"]


def test_strike_on_a_wrapped_line_marks_every_row_of_that_line():
    text = "the quick brown fox jumps over the lazy dog"
    canvas, res = _draw([text], width=50.0, canvas=_canvas(640, 600), strikes=[Strike(0, "single")])
    plain, _ = _draw([text], width=50.0, canvas=_canvas(640, 600))
    diff = np.any(np.asarray(canvas) != np.asarray(plain), axis=2)
    assert len(res.row_bboxes) >= 3
    for x0, y0, x1, y1 in res.row_bboxes:
        band = diff[
            math.floor(y0 * PPP) : math.ceil(y1 * PPP), math.floor(x0 * PPP) : math.ceil(x1 * PPP)
        ]
        assert band.any()


def test_strike_arguments_are_validated():
    with pytest.raises(IndexError):
        _draw(["a"], strikes=[Strike(3, "single")])
    with pytest.raises(ValueError, match="kind"):
        _draw(["a"], strikes=[Strike(0, "wavy")])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="blank"):
        _draw([""], strikes=[Strike(0, "single")])


# ------------------------------------------------------------------ ink colour


def _mean_ink_rgb(canvas: Image.Image, threshold: int) -> np.ndarray:
    a = np.asarray(canvas).astype(float)
    pix = a[a.min(axis=2) < threshold]
    assert len(pix) > 50
    return pix.mean(axis=0)


def test_blue_ballpoint_stays_blue():
    c, _ = _draw(["hello world = 24 N"], persona=_persona("blue"))
    r, g, b = _mean_ink_rgb(c, 170)
    assert b > r + 40 and b > g + 25 and b < 230


def test_black_ballpoint_stays_black():
    c, _ = _draw(["hello world = 24 N"], persona=_persona("black"))
    r, g, b = _mean_ink_rgb(c, 170)
    assert max(r, g, b) < 100 and max(r, g, b) - min(r, g, b) < 25


def test_pencil_is_grey_and_lighter_than_ballpoint():
    c, _ = _draw(["hello world = 24 N"], persona=_persona("pencil"))
    r, g, b = _mean_ink_rgb(c, 225)
    assert 90 < (r + g + b) / 3 < 205 and max(r, g, b) - min(r, g, b) < 22
    dark = {}
    for pen in ("black", "pencil"):
        cv, _ = _draw(["hello world = 24 N"], persona=_persona(pen))
        dark[pen] = float((255 - np.asarray(cv).astype(float)).sum())
    assert dark["pencil"] < 0.75 * dark["black"]


def test_ink_multiplies_onto_a_coloured_page_instead_of_replacing_it():
    cream = Image.new("RGB", (640, 420), (250, 240, 215))
    _draw(["hello world"], canvas=cream)
    arr = np.asarray(cream).astype(int)
    assert tuple(arr[0, 0]) == (250, 240, 215)  # paper untouched away from the ink
    assert arr[arr.min(axis=2) < 120].size > 0


# ------------------------------------------------------------------ the StrokeSource seam


def test_a_fake_stroke_source_replaces_fonts_without_touching_the_renderer():
    src = Bars()
    persona = _persona()
    canvas, res = _draw(["ab cd", "ef"], source=src, persona=persona)
    assert [c[0] for c in src.calls] == ["ab cd", "ef"]  # one request per input line
    assert all(c[1] is persona for c in src.calls)
    assert all(isinstance(c[2], np.random.Generator) for c in src.calls)
    assert res.glyph_count == 6
    assert {g.origin for g in res.glyphs} == {"bars"}
    assert _ink_mask(canvas).any()


def test_a_source_that_returns_the_wrong_number_of_glyphs_is_rejected():
    class Short(Bars):
        def line_ink(self, text, persona, rng):
            return super().line_ink(text, persona, rng)[:-1]

    with pytest.raises(ValueError, match="one GlyphInk per character"):
        _draw(["abc"], source=Short())


def test_outline_holes_stay_open_and_overlapping_contours_fill():
    outer = np.array([[0.0, 0.0], [3.0, 0.0], [3.0, 3.0], [0.0, 3.0]])  # counter-clockwise
    hole = np.array([[1.0, 1.0], [1.0, 2.0], [2.0, 2.0], [2.0, 1.0]])  # clockwise: a counter
    ring = GlyphInk("o", 3.4, outlines=(outer, hole), origin="sq")

    class Square(Bars):
        def line_ink(self, text, persona, rng):
            return [ring]

    canvas, res = _draw(["o"], source=Square(), persona=_persona("black", sigma=0.55), width=300.0)
    x0, y0, x1, y1 = res.glyphs[0].bbox_pt
    arr = np.asarray(canvas).min(axis=2)
    cx, cy = int((x0 + x1) / 2 * PPP), int((y0 + y1) / 2 * PPP)
    side = (x1 - x0) / 3.0 * PPP  # roughly one x-height in pixels
    assert arr[cy, cx] > 235  # the counter is paper
    assert arr[cy, int(x0 * PPP + 0.5 * side)] < 80  # the ring is ink


# ------------------------------------------------------------------ real fonts


@needs_cache
def test_real_font_render_is_deterministic():
    lines = ["F = m v / t", "= 0.16 \u00d7 18 / 0.12", "= 24 N"]
    a, ra = _draw(lines, seed=9, source=FontStrokeSource())
    b, rb = _draw(lines, seed=9, source=FontStrokeSource())
    c, _ = _draw(lines, seed=10, source=FontStrokeSource())
    assert a.tobytes() == b.tobytes() and ra == rb
    assert a.tobytes() != c.tobytes()
    assert not ra.overflow


@needs_cache
@pytest.mark.parametrize("subject", ["physics", "maths"])
def test_all_twelve_personas_draw_every_required_character(subject):
    charset = sorted(symbols.required_charset(subject))
    line = " ".join("".join(charset[i : i + 6]) for i in range(0, len(charset), 6))
    for persona in make_personas(2026):
        canvas, res = _draw(
            [line],
            persona=persona,
            source=FontStrokeSource(),
            width=2400.0,
            canvas=_canvas(3600, 160),
        )
        assert res.glyph_count == len(line.replace(" ", "")), persona.name
        assert not res.overflow and not res.clipped, persona.name


def _crop_darkness(
    canvas: np.ndarray, bbox_pt: tuple[float, float, float, float], ppp: float
) -> np.ndarray:
    x0, y0, x1, y1 = bbox_pt
    xa, ya = max(0, math.floor(x0 * ppp) - 1), max(0, math.floor(y0 * ppp) - 1)
    xb, yb = math.ceil(x1 * ppp) + 1, math.ceil(y1 * ppp) + 1
    return 255.0 - canvas[ya:yb, xa:xb].mean(axis=2)


class _Pairs:
    """Same-character crop pairs: how many look identical (NCC > 0.97) and their mean NCC."""

    def __init__(self, same: int, total: int, ncc_sum: float) -> None:
        self.same, self.total, self.mean = same, total, ncc_sum / max(total, 1)

    @property
    def rate(self) -> float:
        return self.same / max(self.total, 1)


def _pair_stats(canvas_arr: np.ndarray, glyphs, ppp: float) -> _Pairs:
    """Compare every same-character pair of crops, allowing a one-pixel shift either way."""
    by_char: dict[str, list[np.ndarray]] = {}
    for g in glyphs:
        by_char.setdefault(g.char, []).append(_crop_darkness(canvas_arr, g.bbox_pt, ppp))
    same = total = 0
    ncc_sum = 0.0
    for crops in by_char.values():
        n = len(crops)
        if n < 2:
            continue
        hh = max(c.shape[0] for c in crops) + 4
        ww = max(c.shape[1] for c in crops) + 4
        stack = np.zeros((n, hh, ww))
        for i, c in enumerate(crops):
            stack[i, 2 : 2 + c.shape[0], 2 : 2 + c.shape[1]] = c
        z = stack.reshape(n, -1)
        z = z - z.mean(axis=1, keepdims=True)
        z /= np.linalg.norm(z, axis=1, keepdims=True) + 1e-9
        best = np.full((n, n), -1.0)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                shifted = np.roll(stack, (dy, dx), axis=(1, 2)).reshape(n, -1)
                shifted = shifted - shifted.mean(axis=1, keepdims=True)
                shifted /= np.linalg.norm(shifted, axis=1, keepdims=True) + 1e-9
                best = np.maximum(best, z @ shifted.T)
        best = np.maximum(best, best.T)
        iu = np.triu_indices(n, k=1)
        same += int((best[iu] > 0.97).sum())
        total += len(iu[0])
        ncc_sum += float(best[iu].sum())
    return _Pairs(same, total, ncc_sum)


_WORDS = (  # noqa: SIM905
    "the force acting on a mass causes it to accelerate so we find that velocity equals distance "
    "divided by time and the resultant of two forces is found by adding them as vectors then "
    "kinetic energy is half mass times speed squared while power is the rate of doing work in "
    "watts a current flows through the resistor when the potential difference is applied across "
    "its ends and the gradient of the graph gives the acceleration of the trolley down the slope "
    "calculate the area of the triangle using base and height then solve the equation for x "
    "and check the answer by substituting back into the original expression"
).split()
SAMPLE_DPI = 150
MEAN_NCC_CEILING = 0.8  # same-character crops of a real hand share a shape, not a bitmap


def _sample_stats(sigma: float, secondary_rate: float) -> tuple[RenderResult, _Pairs]:
    rnd = random.Random(2026)
    words = [rnd.choice(_WORDS) for _ in range(500)]
    paragraphs = [" ".join(words[i : i + 50]) for i in range(0, 500, 50)]
    ppp = SAMPLE_DPI / 72
    canvas = Image.new("RGB", (int(480 * ppp), int(1800 * ppp)), (255, 255, 255))
    res = render_text(
        canvas, SAMPLE_DPI, paragraphs, (20.0, 30.0), 440.0, _persona("blue", sigma=sigma), 77,
        source=FontStrokeSource(secondary_rate=secondary_rate),
    )  # fmt: skip
    assert not res.overflow and not res.clipped
    assert res.glyph_count == sum(len(w) for w in words)
    return res, _pair_stats(np.asarray(canvas).astype(float), res.glyphs, ppp)


@needs_cache
def test_repeated_glyph_rate_is_under_two_percent_on_a_500_word_sample():
    _, pairs = _sample_stats(sigma=1.0, secondary_rate=0.2)
    assert pairs.total > 20000
    assert pairs.rate < 0.02, f"{pairs.same}/{pairs.total} same-character pairs look identical"
    assert pairs.mean < MEAN_NCC_CEILING, f"mean same-character NCC {pairs.mean:.3f}"


@needs_cache
def test_repeat_metric_goes_red_when_jitter_and_the_secondary_font_are_removed():
    # Proof the check can fail: strip the per-glyph variation and the mean correlation of
    # same-character crops rises above the ceiling a real sample must stay under.
    _, pairs = _sample_stats(sigma=0.01, secondary_rate=0.0)
    assert pairs.mean > MEAN_NCC_CEILING, f"mean NCC {pairs.mean:.3f}: the metric cannot tell"


def test_repeat_metric_flags_typed_text():
    # A control: text typeset at integer pixel positions repeats every glyph exactly.
    from PIL import ImageDraw, ImageFont

    @dataclasses.dataclass
    class Fake:
        char: str
        bbox_pt: tuple[float, float, float, float]

    font = ImageFont.load_default(size=26)
    canvas = Image.new("RGB", (900, 400), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    glyphs = []
    for row in range(8):
        for col in range(30):
            ch = "eatonsrih"[(row * 7 + col) % 9]
            x, y = 10 + col * 28, 10 + row * 40
            draw.text((x, y), ch, font=font, fill=(0, 0, 0))
            bx0, by0, bx1, by1 = font.getbbox(ch)
            glyphs.append(Fake(ch, (x + bx0, y + by0, x + bx1, y + by1)))
    pairs = _pair_stats(np.asarray(canvas).astype(float), glyphs, 1.0)
    assert pairs.total > 500
    assert pairs.rate > 0.95
    assert pairs.mean > 0.99
