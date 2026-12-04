"""Ink model: pressure field, erosion/dilation, skips, blobs, colour and pencil grain."""

from __future__ import annotations

import math

import numpy as np
import pytest

from scripts.synth_written.hw import ink


def _bar(h: int = 60, w: int = 400, thick: int = 8) -> np.ndarray:
    a = np.zeros((h, w), np.float32)
    a[h // 2 - thick // 2 : h // 2 + thick // 2, 20 : w - 20] = 1.0
    return a


def test_smooth_noise_is_deterministic_and_smooth():
    a = ink.smooth_noise((80, 300), 25.0, np.random.default_rng(1))
    b = ink.smooth_noise((80, 300), 25.0, np.random.default_rng(1))
    c = ink.smooth_noise((80, 300), 25.0, np.random.default_rng(2))
    assert a.shape == (80, 300) and a.dtype == np.float32
    assert np.array_equal(a, b) and not np.array_equal(a, c)
    assert np.abs(np.diff(a, axis=1)).mean() < 0.25 * a.std() + 1e-6
    assert a.std() > 0.1


def test_width_field_stays_in_the_pressure_range():
    f = ink.width_field((100, 800), 30.0, np.random.default_rng(0), pressure=0.75)
    assert f.min() >= 0.7 and f.max() <= 1.3
    assert f.max() - f.min() > 0.1


def test_higher_pressure_gives_a_wider_stroke_on_average():
    lo = ink.width_field((100, 800), 30.0, np.random.default_rng(0), pressure=0.5).mean()
    hi = ink.width_field((100, 800), 30.0, np.random.default_rng(0), pressure=1.0).mean()
    assert hi > lo + 0.05


def test_erode_dilate_scales_stroke_width_with_the_field():
    bar = _bar()
    thin = ink.erode_dilate(bar, np.full(bar.shape, 0.7, np.float32), stroke_w_px=8.0).sum()
    same = ink.erode_dilate(bar, np.full(bar.shape, 1.0, np.float32), stroke_w_px=8.0).sum()
    fat = ink.erode_dilate(bar, np.full(bar.shape, 1.3, np.float32), stroke_w_px=8.0).sum()
    assert thin < same < fat
    assert 1.4 < fat / thin < 2.4
    assert same == pytest.approx(bar.sum(), rel=0.12)


def test_erode_dilate_at_unit_width_keeps_a_thin_stroke_thin():
    bar = _bar(thick=4)
    out = ink.erode_dilate(bar, np.ones(bar.shape, np.float32), stroke_w_px=4.0)
    assert out.sum() == pytest.approx(bar.sum(), rel=0.12)


def test_erode_dilate_never_erases_a_thin_stroke_at_light_pressure():
    bar = _bar(thick=4)
    out = ink.erode_dilate(bar, np.full(bar.shape, 0.7, np.float32), stroke_w_px=4.0)
    assert out.max() > 0.9
    assert 0.5 * bar.sum() < out.sum() < 0.9 * bar.sum()


def test_erode_dilate_output_is_a_soft_alpha_in_unit_range():
    out = ink.erode_dilate(_bar(), np.ones((60, 400), np.float32), stroke_w_px=8.0)
    assert out.min() >= 0.0 and out.max() <= 1.0
    assert ((out > 0.02) & (out < 0.98)).any()  # anti-aliased edge


def test_ink_skips_remove_about_half_a_percent_of_stroke_length():
    bar = _bar(h=30, w=60000, thick=4)
    out = ink.ink_skips(bar, stroke_w_px=4.0, rng=np.random.default_rng(0), rate=0.005)
    columns = bar.max(axis=0) > 0
    gone = (out.max(axis=0) < 0.5) & columns
    frac = gone.sum() / columns.sum()
    assert 0.002 < frac < 0.009


def test_ink_skips_leave_most_of_the_stroke_alone_and_never_add_ink():
    bar = _bar()
    out = ink.ink_skips(bar, stroke_w_px=8.0, rng=np.random.default_rng(1), rate=0.005)
    assert (out <= bar + 1e-6).all()
    assert out.sum() > 0.9 * bar.sum()


def test_blobs_add_ink_at_stroke_starts():
    empty = np.zeros((60, 100), np.float32)
    out = ink.add_blobs(empty, [(50.0, 30.0, 1.0)], stroke_w_px=6.0)
    assert out[30, 50] > 0.6
    assert out[30, 95] == 0.0
    assert out.max() <= 1.0


def test_a_blob_is_a_small_disc_with_a_defined_edge_not_a_cloud():
    out = ink.add_blobs(np.zeros((80, 80), np.float32), [(40.0, 40.0, 1.0)], stroke_w_px=6.0)
    core = int((out > 0.5).sum())
    disc = math.pi * (0.6 * 6.0) ** 2
    assert 0.6 * disc < core < 1.8 * disc
    assert int((out > 0.02).sum()) < 1.6 * core  # no fuzzy halo


def test_ballpoint_ink_is_nearly_opaque_and_pencil_is_light_and_grainy():
    bar = _bar()
    tone = np.zeros_like(bar)
    for pen, hi in (("blue", 1.0), ("black", 1.0), ("pencil", 0.78)):
        a, rgb = ink.ink_layer(
            bar, tone, [], 8.0, ink.PENS[pen], 0.75, 1.0, np.random.default_rng(0)
        )
        assert a.shape == bar.shape and rgb.shape == (*bar.shape, 3)
        core = a[28:32, 100:300]
        assert core.max() <= hi + 1e-6, pen
        if pen == "pencil":
            assert 0.35 < core.mean() < 0.78
            assert core.std() > 0.03  # grain
        else:
            assert core.mean() > 0.8


def test_pen_colours_stay_in_their_family():
    blue, black, pencil = (np.array(ink.PENS[p].rgb, float) for p in ("blue", "black", "pencil"))
    assert blue[2] > blue[0] + 80 and blue[2] > blue[1] + 60
    assert black.max() < 60 and np.ptp(black) < 15
    assert 50 < pencil.mean() < 120 and np.ptp(pencil) < 15


def test_tone_shifts_colour_but_not_the_family():
    bar = _bar()
    dark = np.full_like(bar, -1.0)
    light = np.full_like(bar, 1.0)
    pen = ink.PENS["blue"]
    _, rgb_dark = ink.ink_layer(bar, dark, [], 8.0, pen, 0.75, 1.0, np.random.default_rng(0))
    _, rgb_light = ink.ink_layer(bar, light, [], 8.0, pen, 0.75, 1.0, np.random.default_rng(0))
    d, lt = rgb_dark[30, 200], rgb_light[30, 200]
    assert lt.sum() > d.sum() + 6
    assert d[2] > d[0] and lt[2] > lt[0]


def test_ink_layer_is_deterministic():
    bar = _bar()
    tone = np.zeros_like(bar)
    args = (bar, tone, [(40.0, 30.0, 1.0)], 8.0, ink.PENS["blue"], 0.8, 1.0)
    a1, c1 = ink.ink_layer(*args, np.random.default_rng(5))
    a2, c2 = ink.ink_layer(*args, np.random.default_rng(5))
    a3, _ = ink.ink_layer(*args, np.random.default_rng(6))
    assert np.array_equal(a1, a2) and np.array_equal(c1, c2)
    assert not np.array_equal(a1, a3)
