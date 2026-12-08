"""Tests for ``scripts/synthcap/marks.py``: multiple-choice marks drawn on the question paper.

Everything runs on a small synthetic MCQ PDF built here with PyMuPDF (40 questions over 10 pages:
number at x = 50 pt, A-D in a column, and in a row for every fourth question), so no fetched paper
is needed. One smoke test at the bottom uses a real paper from the fetched pool and is skipped
when the pool is absent.

Each guard is written so that a specific mutation turns it red; the mutation is named next to it.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

import fitz
import numpy as np
import pytest

from scripts.synthcap import marks
from scripts.synthcap.common import canonical_json
from scripts.synthcap.params import Params
from scripts.synthcap.vendor.mall_marks import locate_options

LETTERS = "ABCD"
N = 40

# --------------------------------------------------------------------------- synthetic paper


def make_mcq_pdf(
    drop: tuple[int, str] | None = None,
    wrap: tuple[int, str] | None = None,
    bare: int | None = None,
) -> bytes:
    """40 MCQ questions, four per page.

    ``drop=(q, letter)`` omits that option letter, ``wrap=(q, letter)`` wraps that option's words
    onto a second line, ``bare=q`` leaves question q's options as letters only (a diagram).
    """
    doc = fitz.open()
    page = None
    for k in range(N):
        slot = k % 4
        if slot == 0:
            page = doc.new_page(width=595, height=842)
            page.insert_text((50, 815), "UCLES 2018 0625/22/O/N/18", fontsize=7)
        assert page is not None
        y = 90 + slot * 180
        page.insert_text((50, y), str(k + 1), fontsize=11)
        page.insert_text(
            (72, y), "A student measures the length of a rod with a ruler.", fontsize=10
        )
        page.insert_text((72, y + 16), "Which statement about the reading is correct?", fontsize=10)
        for i, letter in enumerate(LETTERS):
            text = ("the rod is shorter", "the rod is longer", "the scale is wrong", "no change")[i]
            if slot == 3:  # a row, like the diagram questions of a real paper
                lx, ly = 72 + i * 130, y + 50
            else:
                lx, ly = 72, y + 40 + i * 22
            if drop != (k + 1, letter):
                page.insert_text((lx, ly), letter, fontsize=10)
            if bare != k + 1:
                page.insert_text((lx + 20, ly), text, fontsize=10)
            if wrap == (k + 1, letter):
                page.insert_text((lx + 20, ly + 11), "and then it goes on and on", fontsize=10)
    out = doc.tobytes()
    doc.close()
    return out


PDF = make_mcq_pdf()
SPECIAL = make_mcq_pdf(wrap=(2, "B"), bare=3)
KEY = {str(i): LETTERS[(i * 7) % 4] for i in range(1, N + 1)}
SHIFTED = {q: LETTERS[(LETTERS.index(v) + 1) % 4] for q, v in KEY.items()}


def gray(pdf: bytes, page_no: int, dpi: int = 72) -> np.ndarray:
    with fitz.open(stream=pdf, filetype="pdf") as doc:
        pix = doc[page_no].get_pixmap(dpi=dpi, colorspace=fitz.csGRAY, alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8)
    return arr.reshape(pix.height, pix.width).astype(np.float64)


def ink(base: np.ndarray, marked: np.ndarray, bbox: list[float], dpi: int = 72) -> float:
    """Darkening of ``marked`` over ``base`` inside ``bbox`` (points), in 'full black pixels'."""
    s = dpi / 72.0
    x0, y0, x1, y1 = (max(0, int(v * s)) for v in bbox)
    diff = base[y0 : y1 + 1, x0 : x1 + 1] - marked[y0 : y1 + 1, x0 : x1 + 1]
    return float(np.clip(diff, 0, None).sum() / 255.0)


def blank_truth() -> list[dict]:
    return [
        {
            "q": str(i),
            "status": "blank",
            "chosen": [],
            "style": None,
            "deleted": [],
            "eliminated": [],
            "ghost": None,
        }
        for i in range(1, N + 1)
    ]


def single(q: int, letter: str, style: str = "circle_letter", **extra: object) -> dict:
    return {
        "q": str(q),
        "status": "single",
        "chosen": [letter],
        "style": style,
        "deleted": [],
        "eliminated": [],
        "ghost": None,
        **extra,
    }


def expand(box: list[float], by: float) -> list[float]:
    return [box[0] - by, box[1] - by, box[2] + by, box[3] + by]


def overlaps(a: list[float], b: list[float]) -> bool:
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


# ------------------------------------------------------------------ the helper paper itself


def test_synthetic_paper_is_locatable_in_column_and_row_layouts() -> None:
    with fitz.open(stream=PDF, filetype="pdf") as doc:
        options = locate_options(doc)
    assert len(options) == N
    assert all(len(ob.boxes) == 4 for ob in options.values())
    assert options["1"].boxes["A"][0] == pytest.approx(options["1"].boxes["D"][0], abs=1)  # column
    assert options["4"].boxes["A"][1] == pytest.approx(options["4"].boxes["D"][1], abs=1)  # row
    assert options["1"].number is not None
    assert options["1"].number[0] == pytest.approx(50, abs=1)


# ------------------------------------------------------------------------------ plan_truth


def check_item(t: dict, split: str) -> None:
    assert set(t) == {"q", "status", "chosen", "style", "deleted", "eliminated", "ghost"}
    assert t["status"] in marks.STATUSES
    assert t["style"] is None or t["style"] in marks.STYLES
    assert all(c in LETTERS for c in t["chosen"] + t["deleted"] + t["eliminated"])
    assert len(set(t["chosen"])) == len(t["chosen"])
    # The strike-versus-select distinction: struck letters are never chosen, nor erased or deleted.
    assert not set(t["eliminated"]) & set(t["chosen"])
    assert not set(t["deleted"]) & set(t["chosen"])
    assert not set(t["eliminated"]) & set(t["deleted"])
    if t["ghost"] is not None:
        assert t["ghost"] in LETTERS
        assert t["ghost"] not in t["chosen"] + t["deleted"] + t["eliminated"]
    status = t["status"]
    assert (status == "blank") == (t["chosen"] == [])
    assert (status == "blank") == (t["style"] is None)
    assert (status == "double") == (len(t["chosen"]) == 2)
    assert (status == "changed") == bool(t["deleted"])
    assert (status == "eliminated") == bool(t["eliminated"])
    assert (status == "eliminated") == (t["style"] == "elimination")
    assert (status == "ghost") == (t["ghost"] is not None)
    if status in ("single", "changed", "eliminated", "ghost"):
        assert len(t["chosen"]) == 1
    if t["style"] == "elimination":
        assert status == "eliminated"
    if status == "ghost":
        assert t["style"] in ("circle_letter", "circle_text")


@pytest.mark.parametrize("split", ["dev", "heldout"])
def test_plan_truth_items_are_valid_json_and_consistent(split: str) -> None:
    for seed in range(120):
        truth = marks.plan_truth(seed, split, key=KEY)
        assert [t["q"] for t in truth] == [str(i) for i in range(1, N + 1)]
        assert json.loads(json.dumps(truth)) == truth  # plain JSON types only
        for t in truth:
            check_item(t, split)


def test_plan_truth_is_deterministic_and_keyed_by_seed_and_split() -> None:
    a = marks.plan_truth(5, "dev", key=KEY, p_correct=0.7)
    assert a == marks.plan_truth(5, "dev", key=KEY, p_correct=0.7)
    assert a != marks.plan_truth(6, "dev", key=KEY, p_correct=0.7)
    assert marks.plan_truth(5, "dev") != marks.plan_truth(5, "heldout")


def test_plan_truth_rejects_bad_arguments() -> None:
    with pytest.raises(ValueError, match="split"):
        marks.plan_truth(1, "test")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="n_questions"):
        marks.plan_truth(1, "dev", n_questions=41)
    with pytest.raises(ValueError, match="p_correct"):
        marks.plan_truth(1, "dev", key=KEY, p_correct=1.5)
    with pytest.raises(ValueError, match="key"):
        marks.plan_truth(1, "dev", key={"1": "A"})


def test_n_questions_gives_a_prefix_of_numbers() -> None:
    truth = marks.plan_truth(3, "dev", n_questions=12)
    assert [t["q"] for t in truth] == [str(i) for i in range(1, 13)]


def test_realised_share_equal_to_key_tracks_p_correct_exactly_by_count() -> None:
    # Mutation: choosing the key with a coin flip, or ignoring p_correct, breaks the tolerance.
    for target in (0.55, 0.7, 0.8):
        shares = []
        for seed in range(150):
            truth = marks.plan_truth(seed, "dev", key=KEY, p_correct=target)
            singles = [t for t in truth if len(t["chosen"]) == 1]
            agree = sum(1 for t in singles if t["chosen"] == [KEY[t["q"]]])
            assert agree == round(target * len(singles))  # an exact count, not a coin per question
            shares.append(agree / len(singles))
        assert abs(float(np.mean(shares)) - target) < 0.01
        assert max(abs(s - target) for s in shares) < 0.02
        assert marks.realised_p_correct(truth, KEY) == pytest.approx(shares[-1])


def test_default_p_correct_is_drawn_inside_the_params_range() -> None:
    lo, hi = Params.load().tier_range("marks.p_correct", "range")
    shares = []
    for seed in range(120):
        truth = marks.plan_truth(seed, "heldout", key=KEY)
        shares.append(marks.realised_p_correct(truth, KEY))
    assert lo - 0.03 <= min(shares) and max(shares) <= hi + 0.03
    assert max(shares) - min(shares) > 0.1  # it is drawn per paper, not fixed


def test_without_a_key_options_are_uniform() -> None:
    counts = dict.fromkeys(LETTERS, 0)
    total = 0
    for seed in range(200):
        for t in marks.plan_truth(seed, "dev"):
            if len(t["chosen"]) == 1:
                counts[t["chosen"][0]] += 1
                total += 1
    assert all(0.21 < c / total < 0.29 for c in counts.values()), counts


def test_the_key_acts_only_through_p_correct() -> None:
    # Mutation: deriving styles, statuses or the picks from the key breaks every assertion here.
    structural = ("q", "status", "style")
    for seed in range(60):
        free = marks.plan_truth(seed, "dev")
        a = marks.plan_truth(seed, "dev", key=KEY, p_correct=0.7)
        b = marks.plan_truth(seed, "dev", key=SHIFTED, p_correct=0.7)
        for x, y, z in zip(free, a, b, strict=True):
            for field in structural:
                assert x[field] == y[field] == z[field]
            assert len(x["chosen"]) == len(y["chosen"]) == len(z["chosen"])
            assert (x["ghost"] is None) == (y["ghost"] is None) == (z["ghost"] is None)
            assert len(x["deleted"]) == len(y["deleted"]) == len(z["deleted"])
            assert len(x["eliminated"]) == len(y["eliminated"]) == len(z["eliminated"])
        singles = [t["q"] for t in free if len(t["chosen"]) == 1]
        agree0 = sum(1 for t in free if t["q"] in singles and t["chosen"] == [KEY[t["q"]]])
        flips = abs(round(0.7 * len(singles)) - agree0)
        moved = sum(1 for x, y in zip(free, a, strict=True) if x["chosen"] != y["chosen"])
        assert moved == flips  # the unconstrained picks change only where the count needs it
        # Doubles never see the key at all.
        assert all(
            x["chosen"] == y["chosen"]
            for x, y in zip(free, a, strict=True)
            if len(x["chosen"]) != 1
        )


def test_picks_already_matching_the_key_are_left_alone() -> None:
    for seed in range(40):
        free = marks.plan_truth(seed, "heldout")
        own_key = {t["q"]: (t["chosen"][0] if t["chosen"] else "A") for t in free}
        kept = marks.plan_truth(seed, "heldout", key=own_key, p_correct=1.0)
        assert kept == free


def test_counts_of_blank_double_changed_and_ghost_follow_the_documented_ranges() -> None:
    seen: dict[str, set[int]] = {"blank": set(), "double": set(), "changed": set(), "ghost": set()}
    for seed in range(200):
        truth = marks.plan_truth(seed, "dev", key=KEY)
        for status, (lo, hi) in (
            ("blank", marks.BLANKS_RANGE),
            ("double", marks.DOUBLES_RANGE),
            ("changed", marks.CHANGES_RANGE),
            ("ghost", (0, marks.GHOSTS_RANGE[1])),
        ):
            n = sum(1 for t in truth if t["status"] == status)
            assert lo <= n <= hi, (status, n)
            seen[status].add(n)
    assert all(len(v) > 1 for v in seen.values()), seen  # they vary from paper to paper


def style_counts(split: str, seeds: int) -> dict[str, int]:
    counts = dict.fromkeys(marks.STYLES, 0)
    for seed in range(seeds):
        for t in marks.plan_truth(seed, split):
            if t["style"] is not None:
                counts[t["style"]] += 1
    return counts


def test_heldout_has_more_ticks_and_elimination_strikes_than_dev() -> None:
    # Mutation: using the dev weights for both splits makes the ratios 1.
    dev, held = style_counts("dev", 300), style_counts("heldout", 300)
    assert held["tick"] > 1.2 * dev["tick"]
    assert held["elimination"] > 2.0 * dev["elimination"]
    assert held["tick"] + held["elimination"] > 1.4 * (dev["tick"] + dev["elimination"])
    assert dev["circle_letter"] > held["circle_letter"]


def test_style_weights_come_from_params_toml() -> None:
    params = Params.load()
    for split in ("dev", "heldout"):
        weights = params.param(f"marks.style_weights_{split}").values
        assert set(weights) == set(marks.STYLES)
    counts = style_counts("dev", 300)
    total = sum(counts.values())
    # circle_letter is the modal dev style (0.40 of the weights, minus the redistributed rest).
    assert counts["circle_letter"] == max(counts.values())
    assert 0.3 < counts["circle_letter"] / total < 0.5


# ----------------------------------------------------------------------------------- draw


def test_every_style_is_drawn_and_recorded() -> None:
    # Pick, from plan_truth alone, a few seeds that between them use every style, a change, a
    # ghost and an elimination; then draw those and check the marks that landed on the page.
    need = set(marks.STYLES) | {"changed", "ghost"}
    chosen_seeds: list[tuple[int, str]] = []
    covered: set[str] = set()
    for seed in range(80):
        for split in ("dev", "heldout"):
            truth = marks.plan_truth(seed, split)
            have = {t["style"] for t in truth if t["style"]} | {t["status"] for t in truth}
            if have & (need - covered):
                chosen_seeds.append((seed, split))
                covered |= have & need
        if covered == need:
            break
    assert covered == need, need - covered
    kinds: set[str] = set()
    for seed, split in chosen_seeds:
        truth = marks.plan_truth(seed, split, key=KEY)
        out, record = marks.draw(PDF, truth, seed)
        assert out != PDF
        kinds |= {m["kind"] for m in record["marks"]}
        by_q: dict[str, set[str]] = {}
        for m in record["marks"]:
            by_q.setdefault(m["q"], set()).add(m["kind"])
        for t in truth:
            if t["style"] is None:
                assert t["q"] not in by_q or by_q[t["q"]] <= {"ghost"}
                continue
            assert marks.STYLE_KIND[t["style"]] in by_q[t["q"]], (t, by_q[t["q"]])
            if t["deleted"]:
                assert "scribble" in by_q[t["q"]]
            if t["ghost"]:
                assert "ghost" in by_q[t["q"]]
    assert kinds >= {
        "circle_letter",
        "circle_text",
        "tick",
        "cross",
        "letter_margin",
        "highlighter",
        "strike",
        "scribble",
        "ghost",
    }, kinds


def test_strikes_land_on_eliminated_letters_and_never_on_the_chosen_one() -> None:
    # Mutation: striking the chosen letter, or listing struck letters in ``chosen``, breaks this.
    saw = 0
    for seed in range(40):
        truth = marks.plan_truth(seed, "heldout", key=KEY)
        _, record = marks.draw(PDF, truth, seed)
        for t in truth:
            struck = {
                m["letter"] for m in record["marks"] if m["q"] == t["q"] and m["kind"] == "strike"
            }
            assert struck == set(t["eliminated"])
            assert not struck & set(t["chosen"])
            saw += len(struck)
        if saw >= 6:
            break
    assert saw >= 6


def test_each_mark_changes_pixels_near_itself_and_nothing_else_changes() -> None:
    # Mutation: draw() as a no-op (or a shape that is never committed) leaves every diff at zero.
    truth = marks.plan_truth(21, "heldout", key=KEY)
    out, record = marks.draw(PDF, truth, 21, pen="blue")
    assert record["boxes_located"] == N
    drawn = record["marks"]
    assert len(drawn) >= sum(1 for t in truth if t["status"] != "blank")
    for page_no in range(10):
        base, after = gray(PDF, page_no), gray(out, page_no)
        page_marks = [m for m in drawn if m["page"] == page_no + 1]
        for m in page_marks:
            assert ink(base, after, m["bbox"]) > 1.0, m
        # Nothing outside the union of the recorded boxes moved, to the pixel.
        changed = np.argwhere(base != after)
        for y, x in changed:
            assert any(
                m["bbox"][0] - 1 <= x <= m["bbox"][2] + 1
                and m["bbox"][1] - 1 <= y <= m["bbox"][3] + 1
                for m in page_marks
            ), (page_no, x, y)
        if not page_marks:
            assert (base == after).all()


def test_every_mark_sits_by_its_option_or_its_question_number() -> None:
    truth = marks.plan_truth(8, "heldout", key=KEY)
    _, record = marks.draw(PDF, truth, 8, pen="black")
    for m in record["marks"]:
        opt = record["options"][m["q"]]
        if m["kind"] == "letter_margin":
            near = expand(opt["number"], 24)
        else:
            near = expand(opt["boxes"][m["letter"]], 30)
        assert overlaps(m["bbox"], near), m
    # A mark in a far corner would fail the check above; so would one on the wrong question.
    assert all(m["bbox"][0] >= 0 and m["bbox"][2] <= 595 for m in record["marks"])


def test_circle_text_goes_round_the_words_not_the_letter() -> None:
    truth = blank_truth()
    truth[1] = single(2, "B", "circle_text")
    truth[5] = single(6, "B", "circle_letter")
    _, record = marks.draw(PDF, truth, 4, pen="black")
    text = next(m for m in record["marks"] if m["q"] == "2")
    letter = next(m for m in record["marks"] if m["q"] == "6")
    assert text["kind"] == "circle_text" and letter["kind"] == "circle_letter"
    # Same option position in both questions: the text loop is much wider and starts right of
    # the letter, the letter loop stays around the letter.
    box_b = record["options"]["2"]["boxes"]["B"]
    assert text["bbox"][2] - text["bbox"][0] > 3 * (letter["bbox"][2] - letter["bbox"][0])
    assert text["bbox"][0] > box_b[0] + 2
    assert text["bbox"][2] > box_b[2] + 60


def test_circle_text_follows_a_wrapped_option_onto_its_second_line() -> None:
    # Mutation: a words box that ignores continuation lines gives the same height for both.
    truth = blank_truth()
    truth[0] = single(1, "B", "circle_text")
    truth[1] = single(2, "B", "circle_text")
    _, record = marks.draw(SPECIAL, truth, 4, pen="black")
    one = next(m for m in record["marks"] if m["q"] == "1")
    wrapped = next(m for m in record["marks"] if m["q"] == "2")
    assert (wrapped["bbox"][3] - wrapped["bbox"][1]) > (one["bbox"][3] - one["bbox"][1]) + 6
    # ... and it stops before the next option's letter.
    next_letter = record["options"]["2"]["boxes"]["C"]
    assert wrapped["bbox"][3] < next_letter[3]


def test_options_without_words_fall_back_to_the_letter_and_say_so() -> None:
    truth = blank_truth()
    truth[2] = single(3, "B", "circle_text")
    truth[6] = single(7, "B", "circle_text")
    _, record = marks.draw(SPECIAL, truth, 4)
    bare = next(m for m in record["marks"] if m["q"] == "3")
    words = next(m for m in record["marks"] if m["q"] == "7")
    assert record["text_box_fallbacks"] == ["3"]
    assert bare["bbox"][2] - bare["bbox"][0] < 35  # round the letter, not a stretch of blank page
    assert words["bbox"][2] - words["bbox"][0] > 80


def test_letter_margin_is_written_beside_the_question_number() -> None:
    truth = blank_truth()
    truth[2] = single(3, "C", "letter_margin")
    out, record = marks.draw(PDF, truth, 2, pen="blue")
    (m,) = record["marks"]
    number = record["options"]["3"]["number"]
    assert m["kind"] == "letter_margin" and m["letter"] == "C"
    assert abs((m["bbox"][1] + m["bbox"][3]) / 2 - (number[1] + number[3]) / 2) < 8
    assert m["bbox"][2] <= number[0] + 1 or m["bbox"][0] >= number[2] - 1  # beside, not over it
    assert ink(gray(PDF, 0), gray(out, 0), m["bbox"]) > 2.0


def test_highlighter_is_translucent_over_the_option_line() -> None:
    truth = blank_truth()
    truth[0] = single(1, "B", "highlighter")
    out, record = marks.draw(PDF, truth, 9)
    (m,) = record["marks"]
    base, after = gray(PDF, 0), gray(out, 0)
    box = record["options"]["1"]["boxes"]["B"]
    x, y = int((box[0] + box[2]) / 2), int((box[1] + box[3]) / 2)
    # The band darkens white paper a little (translucent), the text underneath stays dark.
    white_px = int(m["bbox"][2]) - 4
    assert 0 < base[y, white_px] - after[y, white_px] < 60
    assert after[y, x] < 200  # the letter is still readable through the band


def test_ghost_is_a_faint_pencil_circle_on_another_option() -> None:
    # Mutation: drawing the ghost at full contrast (ratio ~1) or not at all (ratio 0) is red.
    for pen in ("black", "blue", "pencil"):
        ratios = []
        for seed in range(6):
            ghost = blank_truth()
            ghost[1] = single(2, "A", status="ghost", ghost="D")  # type: ignore[arg-type]
            real = blank_truth()
            real[1] = single(2, "D")
            g_out, g_rec = marks.draw(PDF, ghost, seed, pen=pen)
            r_out, r_rec = marks.draw(PDF, real, seed, pen=pen)
            base = gray(PDF, 0)
            region = expand(g_rec["options"]["2"]["boxes"]["D"], 8)
            g_ink = ink(base, gray(g_out, 0), region)
            r_ink = ink(base, gray(r_out, 0), region)
            ratios.append(g_ink / r_ink)
            (g_mark,) = [m for m in g_rec["marks"] if m["kind"] == "ghost" and m["letter"] == "D"]
            assert 0.15 <= g_mark["contrast"] <= 0.35
        ratio = float(np.mean(ratios))
        assert 0.1 < ratio < 0.5, (pen, ratio)


def test_changed_answer_is_circled_scribbled_out_and_replaced() -> None:
    truth = blank_truth()
    truth[4] = single(5, "C", status="changed", deleted=["A"])  # type: ignore[arg-type]
    out, record = marks.draw(PDF, truth, 6, pen="red")
    kinds = {(m["letter"], m["kind"]) for m in record["marks"]}
    assert ("A", "scribble") in kinds and ("C", "circle_letter") in kinds
    assert not any(k == "scribble" and letter == "C" for letter, k in kinds)
    # The scribble covers more ink than a lone circle on the same letter.
    base = gray(PDF, 1)
    box = expand(record["options"]["5"]["boxes"]["A"], 8)
    lone = blank_truth()
    lone[4] = single(5, "A")
    lone_out, _ = marks.draw(PDF, lone, 6, pen="red")
    assert ink(base, gray(out, 1), box) > 1.3 * ink(base, gray(lone_out, 1), box)


def test_doubles_mark_two_letters_and_blanks_none() -> None:
    truth = blank_truth()
    truth[6] = {**single(7, "A", "tick"), "status": "double", "chosen": ["A", "C"]}
    _, record = marks.draw(PDF, truth, 3)
    assert sorted(m["letter"] for m in record["marks"]) == ["A", "C"]


# ----------------------------------------------------------------------------- determinism


def test_draw_is_byte_identical_for_the_same_inputs_even_a_second_later() -> None:
    # Mutation: a clock in the output (creation date, random /ID) breaks equality; so does an
    # unseeded random draw.
    truth = marks.plan_truth(13, "dev", key=KEY)
    a, rec_a = marks.draw(PDF, truth, 13, pen="pencil")
    time.sleep(1.1)
    b, rec_b = marks.draw(PDF, truth, 13, pen="pencil")
    assert a == b
    assert hashlib.sha256(a).digest() == hashlib.sha256(b).digest()
    assert canonical_json(rec_a) == canonical_json(rec_b)
    assert rec_a["truth"] == truth and rec_a["pen"] == "pencil"
    assert json.loads(json.dumps(rec_a)) == rec_a  # the record is plain JSON


def test_seed_and_pen_change_the_drawing_and_pen_defaults_from_the_seed() -> None:
    truth = marks.plan_truth(2, "dev", key=KEY)
    base, _ = marks.draw(PDF, truth, 2, pen="blue")
    assert marks.draw(PDF, truth, 3, pen="blue")[0] != base
    assert marks.draw(PDF, truth, 2, pen="black")[0] != base
    out, rec = marks.draw(PDF, truth, 2)
    assert rec["pen"] in {"blue", "black", "red", "pencil"}
    assert marks.draw(PDF, truth, 2)[0] == out
    pens = {marks.draw(PDF, blank_truth(), s)[1]["pen"] for s in range(30)}
    assert pens == {"blue", "black", "red", "pencil"}


def test_pencil_marks_are_lighter_than_pen_marks() -> None:
    truth = blank_truth()
    truth[0] = single(1, "A")
    base = gray(PDF, 0)
    total = {}
    for pen in ("black", "pencil"):
        out, rec = marks.draw(PDF, truth, 1, pen=pen)
        total[pen] = ink(base, gray(out, 0), rec["marks"][0]["bbox"])
    assert total["pencil"] < 0.75 * total["black"]


def test_draw_does_not_touch_the_input_bytes() -> None:
    before = hashlib.sha256(PDF).hexdigest()
    marks.draw(PDF, marks.plan_truth(1, "dev"), 1)
    assert hashlib.sha256(PDF).hexdigest() == before


# ------------------------------------------------------------------------------ failures


def test_unlocatable_option_raises_naming_the_question() -> None:
    broken = make_mcq_pdf(drop=(7, "D"))
    with pytest.raises(ValueError, match=r"questions? [^\n]*\b7\b"):
        marks.draw(broken, marks.plan_truth(1, "dev"), 1)


def test_missing_question_numbers_raise_naming_where_they_stop() -> None:
    doc = fitz.open()
    doc.new_page().insert_text((50, 100), "1", fontsize=11)
    pdf = doc.tobytes()
    with pytest.raises(ValueError, match=r"found 1 of 40"):
        marks.draw(pdf, marks.plan_truth(1, "dev"), 1)


def test_draw_rejects_truth_that_contradicts_itself_or_the_paper() -> None:
    good = marks.plan_truth(1, "dev")
    bad_elim = [dict(t) for t in good]
    bad_elim[0] = {**single(1, "A", "elimination"), "status": "eliminated", "eliminated": ["A"]}
    with pytest.raises(ValueError, match="eliminated"):
        marks.draw(PDF, bad_elim, 1)
    bad_letter = [dict(t) for t in good]
    bad_letter[0] = single(1, "E")
    with pytest.raises(ValueError, match="letter"):
        marks.draw(PDF, bad_letter, 1)
    extra = [*good, single(41, "A")]
    with pytest.raises(ValueError, match="41"):
        marks.draw(PDF, extra, 1)
    with pytest.raises(ValueError, match="pen"):
        marks.draw(PDF, good, 1, pen="crayon")
    dup = [good[0], good[0]]
    with pytest.raises(ValueError, match=r"twice|duplicate"):
        marks.draw(PDF, dup, 1)


# ------------------------------------------------------------------------------ provenance

VENDOR = Path(marks.__file__).parent / "vendor" / "mall_marks.py"
REF = Path("/home/sico/.cache/lemely-synth/scratch/synthcap/ref_make_synthetic.py")


def test_vendored_module_records_its_origin_and_imports_nothing_from_lemely() -> None:
    text = VENDOR.read_text()
    header = text.split('"""', 2)[1]
    assert "scripts/mall_smoke/make_synthetic.py" in header
    assert "624e370f" in header
    assert re.search(r"sha256[^\n]*[0-9a-f]{64}", header)
    assert "Changes" in header
    assert not re.search(r"^\s*(from|import)\s+lemely", text, re.M)
    assert "urllib" not in text and "argparse" not in text


@pytest.mark.skipif(not REF.is_file(), reason="reference copy of make_synthetic.py not present")
def test_recorded_sha256_matches_the_reference_source() -> None:
    header = VENDOR.read_text().split('"""', 2)[1]
    recorded = re.search(r"sha256[^\n]*?([0-9a-f]{64})", header)
    assert recorded is not None
    assert recorded.group(1) == hashlib.sha256(REF.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------------- smoke

POOL = Path("/home/sico/.cache/lemely-synth/scratch/launch-fetch/isolated/0625")
EXACT = POOL / "m21/0625_m21_qp_22.pdf/0625_m21_qp_22.pdf"
CANDIDATES = (
    [EXACT] if EXACT.is_file() else sorted(POOL.glob("*/*_qp_2?.pdf/*_qp_2?.pdf"), reverse=True)
)


@pytest.mark.skipif(not CANDIDATES, reason="fetched 0625 paper-2 pool not present")
def test_smoke_real_paper_locates_all_forty_questions_and_marks_them() -> None:
    pdf = None
    for path in CANDIDATES:  # not every paper 2 in the pool is multiple choice
        data = path.read_bytes()
        try:
            with fitz.open(stream=data, filetype="pdf") as doc:
                locate_options(doc)
        except ValueError:
            continue
        pdf = data
        break
    if pdf is None:
        pytest.skip("no multiple-choice paper 2 with locatable options in the pool")
    truth = marks.plan_truth(11, "dev", key={str(i): LETTERS[i % 4] for i in range(1, N + 1)})
    out, record = marks.draw(pdf, truth, 11)
    assert record["boxes_located"] == N
    assert len(record["options"]) == N
    marked = {m["q"] for m in record["marks"]}
    assert {t["q"] for t in truth if t["status"] != "blank"} <= marked
    with fitz.open(stream=pdf, filetype="pdf") as src, fitz.open(stream=out, filetype="pdf") as dst:
        assert dst.page_count == src.page_count
    first = min(m["page"] for m in record["marks"]) - 1
    assert (gray(pdf, first, dpi=50) != gray(out, first, dpi=50)).any()
