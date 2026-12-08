"""The answer-sheet recogniser on synthetic sheets and question pages (v17 §1.3, B9).

A sheet must never pass as a question page, and a question page must never be called a
sheet. When there is no located page, or only part of a sheet, the verdict is ``unsure``,
which the claim treats as "no positive identity" (clearer photos), not as a refusal. These
prove the mechanics on drawn sheets; real Cambridge specimens are still needed to tune it.
"""

from __future__ import annotations

import numpy as np
import pytest

from lemely.io.page_readers.frame import decode_gray, locate_page, register
from lemely.io.page_readers.sheet import recognise_sheet
from tests.missing_pages_synth import make_answer_sheet, make_pdf, photograph, render

TRIALS = [
    {"angle": 0.0, "tilt": 0.0},
    {"angle": 5.0, "tilt": 0.03, "ink": "hand"},
    {"angle": -7.0, "tilt": 0.02, "blur": 1.6},
    {"angle": 180.0, "tilt": 0.0},
]


def _verdict(reference: np.ndarray, seed: int, **trial: object) -> str:
    gray = decode_gray(photograph(reference, seed=seed, **trial))
    assert gray is not None
    quad = locate_page(gray)
    return recognise_sheet(None if quad is None else register(gray, quad))


@pytest.mark.parametrize("filled", [False, True])
def test_a_sheet_is_recognised_blank_or_filled_and_never_dismissed(filled) -> None:
    results = [
        _verdict(make_answer_sheet(filled=filled, seed=s), seed=s, **trial)
        for s in (1, 2)
        for trial in TRIALS
    ]
    assert "not_sheet" not in results
    assert results.count("sheet") / len(results) >= 0.85, results


def test_a_question_page_is_never_called_a_sheet() -> None:
    for kind in ("mcq", "theory"):
        pages = render(make_pdf("0625/22/M/J/25", variant=4, kind=kind))
        verdicts = [
            _verdict(pages[ordinal], seed=ordinal * 7 + i, **trial)
            for ordinal in range(0, 6)
            for i, trial in enumerate(TRIALS)
        ]
        assert "sheet" not in verdicts
        assert verdicts.count("not_sheet") / len(verdicts) >= 0.85, verdicts


def test_part_of_a_sheet_is_not_called_a_sheet() -> None:
    fragment = make_answer_sheet(filled=False, seed=3, rows=8)
    for i, trial in enumerate(TRIALS[:2]):
        assert _verdict(fragment, seed=i, **trial) in ("unsure", "not_sheet")


def test_no_located_page_is_unsure() -> None:
    assert recognise_sheet(None) == "unsure"


def test_blank_and_noise_pages_are_not_sheets() -> None:
    rng = np.random.default_rng(0)
    for page in (
        np.full((1414, 1000), 255, dtype=np.uint8),
        np.zeros((1414, 1000), dtype=np.uint8),
        rng.integers(0, 255, (1414, 1000), dtype=np.uint8),
    ):
        assert recognise_sheet(page) != "sheet"


def test_a_table_of_ruled_cells_is_not_a_sheet() -> None:
    from PIL import Image, ImageDraw

    img = Image.new("L", (1000, 1414), 255)
    draw = ImageDraw.Draw(img)
    for r in range(14):
        for c in range(7):
            draw.rectangle(
                (100 + c * 110, 150 + r * 80, 100 + (c + 1) * 110, 150 + (r + 1) * 80), outline=0
            )
    assert recognise_sheet(np.asarray(img, dtype=np.uint8)) != "sheet"


def test_the_verdict_is_deterministic() -> None:
    sheet = make_answer_sheet(filled=True, seed=9)
    assert recognise_sheet(sheet) == recognise_sheet(sheet)


def _grid(
    *,
    rows: int,
    cols: int,
    jitter: int = 0,
    seed: int = 0,
    size: tuple[int, int] = (34, 22),
    style: str = "ring",
    big_column: int | None = None,
    stagger: bool = False,
) -> np.ndarray:
    """Ovals in ``rows`` rows and ``cols`` columns on a plain page.

    ``jitter`` spaces a row unevenly, ``style="arc"`` leaves each oval open, ``big_column``
    draws one column much larger, and ``stagger`` puts one oval in each row, cycling through
    the columns (aligned columns, no rows).
    """
    from PIL import Image, ImageDraw

    rng = np.random.default_rng(seed)
    img = Image.new("L", (1000, 1414), 255)
    draw = ImageDraw.Draw(img)

    def oval(x: float, y: float, col: int) -> None:
        w, h = (56, 36) if col == big_column else size
        box = (x - w / 2, y - h / 2, x + w / 2, y + h / 2)
        if style == "arc":
            draw.arc(box, 40, 320, fill=0, width=2)
        else:
            draw.ellipse(box, outline=0, width=2)

    for r in range(rows):
        y = 160 + r * 52
        if stagger:
            oval(120.0 + (r % cols) * 70, y, r % cols)
            continue
        x = 120.0
        for c in range(cols):
            oval(x, y, c)
            x += 70 + (float(rng.integers(-jitter, jitter + 1)) if jitter else 0.0)
    return np.asarray(img, dtype=np.uint8)


def test_the_grid_thresholds_separate_sheet_unsure_and_not_sheet() -> None:
    assert recognise_sheet(_grid(rows=20, cols=4)) == "sheet"
    assert recognise_sheet(_grid(rows=10, cols=4)) == "sheet"
    assert recognise_sheet(_grid(rows=9, cols=4)) == "unsure"  # columns one short of full
    assert recognise_sheet(_grid(rows=20, cols=3)) == "unsure"  # too few columns for a sheet
    assert recognise_sheet(_grid(rows=8, cols=4)) == "unsure"
    assert recognise_sheet(_grid(rows=5, cols=4)) == "not_sheet"  # too few rows to be a grid
    assert recognise_sheet(_grid(rows=1, cols=4)) == "not_sheet"


def test_ovals_at_an_uneven_pitch_are_not_a_sheet() -> None:
    assert recognise_sheet(_grid(rows=20, cols=5, jitter=30, seed=1)) == "not_sheet"


def test_a_few_ovals_are_not_a_sheet() -> None:
    assert recognise_sheet(_grid(rows=2, cols=4)) == "not_sheet"


def test_aligned_columns_without_rows_are_not_a_sheet() -> None:
    assert recognise_sheet(_grid(rows=48, cols=4, stagger=True)) == "not_sheet"


def test_open_arcs_are_not_ovals() -> None:
    assert recognise_sheet(_grid(rows=20, cols=4, style="arc")) == "not_sheet"


def test_one_oversize_column_does_not_count_as_a_column_of_answer_ovals() -> None:
    assert recognise_sheet(_grid(rows=20, cols=4, big_column=3)) == "unsure"


def test_ovals_too_small_to_be_answer_ovals_are_not_a_sheet() -> None:
    assert recognise_sheet(_grid(rows=20, cols=4, size=(20, 11))) == "not_sheet"


def test_a_page_busier_than_any_sheet_is_not_examined_at_all() -> None:
    from lemely.io.page_readers.sheet import _ovals

    rng = np.random.default_rng(0)
    assert _ovals(rng.integers(0, 255, (1414, 1000), dtype=np.uint8)) is None
    assert _ovals(_grid(rows=20, cols=4)) is not None


def test_tall_and_very_wide_rings_are_not_answer_ovals() -> None:
    assert recognise_sheet(_grid(rows=20, cols=4, size=(22, 34))) == "not_sheet"  # taller than wide
    assert recognise_sheet(_grid(rows=20, cols=4, size=(60, 14))) == "not_sheet"  # a wide slot


def test_rows_of_only_two_ovals_are_not_rows() -> None:
    assert recognise_sheet(_grid(rows=20, cols=2)) == "not_sheet"
