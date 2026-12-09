#!/usr/bin/env python
r"""Build synthetic filled-in all-MCQ papers with recorded per-question truth (M-ALL smoke).

No real student photo is used. Public Cambridge IGCSE Physics 0625 paper 1/2 question
papers (all-MCQ, mark schemes already det-parsed in ``corpus/mark-schemes/``) are fetched
into their own directory and treated as untrusted data. For each paper a chosen option per
question is drawn onto the rendered pages (circle, tick or cross beside the letter, struck-out
changed answers, blanks, double marks) and recorded in ``truth.jsonl``. Chosen options are
drawn independently of the key, so agreeing with the key is not the same as being right.
Phone-style distortions (rotation, blur, shading, perspective, JPEG noise) are then applied;
some papers stay scanner-clean.

Run with ``-I`` (no cwd or script-dir imports; the fetched PDFs are untrusted data)::

    python -I scripts/mall_smoke/make_synthetic.py fetch --dest <new empty dir>
    python -I scripts/mall_smoke/make_synthetic.py generate --pdfs <that dir> --out <out dir>

The launch subjects (0610 paper 1 and 2, 5070 paper 1) use their own plan sets, ``launch-dev``
(4 papers) and ``launch-holdout`` (8 papers), chosen from the papers whose det-parsed key was
checked against the mark scheme PDF (see ``select_launch_papers``). Their question papers come
from local directories (never the web) and their keys from a directory of det-parsed schemes::

    python -I scripts/mall_smoke/make_synthetic.py stage --plan-set launch-dev \
        --from <bank-qp dir> [<more dirs>] --dest <new empty dir>
    python -I scripts/mall_smoke/make_synthetic.py generate --plan-set launch-dev \
        --pdfs <staged dir> --scheme-dir <scheme dir> --out <out dir>

It imports nothing from ``lemely`` on purpose, so ``-I`` is safe.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import random
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import fitz  # PyMuPDF
import numpy as np
from PIL import Image, ImageFilter

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
MS_DIR = REPO_ROOT / "corpus" / "mark-schemes"

BASE_URL = "https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload"
USER_AGENT = (
    "Lemely-ingest/1.0 (+https://github.com/LemelyIG/Lemely; educational question-paper "
    "page-count ingestion)"
)
PAUSE_SECONDS = 2.0

LETTERS = "ABCD"
N_QUESTIONS = 40

PENS: dict[str, tuple[tuple[float, float, float], float, float]] = {
    # name: (rgb 0-1, stroke width pt, opacity)
    "blue": ((0.10, 0.20, 0.65), 1.35, 0.95),
    "black": ((0.08, 0.08, 0.10), 1.30, 0.95),
    "red": ((0.75, 0.10, 0.10), 1.35, 0.95),
    "pencil": ((0.38, 0.38, 0.42), 1.05, 0.80),
}


@dataclass(frozen=True)
class Profile:
    """One distortion profile (a paper-level setting; each page draws its own jitter)."""

    name: str
    dpi: int
    rotation_deg: float  # max abs rotation per page
    blur_px: float
    noise_sigma: float
    jpeg_quality: int
    perspective: float  # max corner shift, fraction of the short side
    shading: float  # strength of the lighting gradient and vignette (0-1)


PROFILES: dict[str, Profile] = {
    "scanner-clean": Profile("scanner-clean", 200, 0.0, 0.0, 0.0, 92, 0.0, 0.0),
    "phone-mild": Profile("phone-mild", 150, 0.8, 0.45, 2.5, 80, 0.004, 0.08),
    "phone-moderate": Profile("phone-moderate", 150, 1.6, 0.65, 4.5, 70, 0.008, 0.14),
    "phone-rough": Profile("phone-rough", 150, 2.6, 0.85, 7.0, 58, 0.014, 0.22),
}


@dataclass(frozen=True)
class PaperPlan:
    """The marking plan for one synthetic paper. ``stem`` is e.g. ``0625_s23_22``."""

    stem: str
    profile: str
    pen: str
    style: str  # primary chosen-option mark style: circle | tick | cross
    p_correct: float  # target share of single-marked answers that equal the key
    blanks: int
    doubles: int
    changes: int


PLANS: tuple[PaperPlan, ...] = (
    PaperPlan("0625_s23_22", "scanner-clean", "black", "circle", 0.65, 0, 0, 2),
    PaperPlan("0625_w23_12", "phone-mild", "blue", "tick", 0.70, 1, 0, 3),
    PaperPlan("0625_s22_13", "phone-moderate", "black", "circle", 0.62, 2, 1, 4),
    PaperPlan("0625_w21_21", "phone-moderate", "blue", "cross", 0.74, 1, 0, 2),
    PaperPlan("0625_s21_11", "scanner-clean", "blue", "circle", 0.68, 1, 0, 1),
    PaperPlan("0625_s24_12", "phone-rough", "pencil", "circle", 0.60, 3, 0, 3),
    PaperPlan("0625_w24_23", "phone-mild", "red", "circle", 0.72, 0, 0, 2),
    PaperPlan("0625_s25_22", "phone-moderate", "black", "tick", 0.66, 0, 1, 3),
    PaperPlan("0625_w20_13", "phone-mild", "blue", "circle", 0.70, 1, 0, 2),
    PaperPlan("0625_s19_21", "phone-moderate", "black", "cross", 0.63, 0, 0, 3),
    PaperPlan("0625_w19_11", "scanner-clean", "black", "circle", 0.75, 0, 0, 1),
    PaperPlan("0625_s20_23", "phone-rough", "blue", "tick", 0.67, 2, 0, 2),
)

#: Share of answered questions that use a different style than the paper's primary one.
STYLE_MIX = 0.15
STYLES = ("circle", "tick", "cross")


# ------------------------------------------------------------------ launch subjects
#
# 0610 (paper 1 and 2) and 5070 (paper 1) are all-MCQ. Their keys are det-parsed mark schemes
# that Opus checked against the mark scheme PDFs; the papers below are drawn from those checked
# ones only. The rule is the launch split rule (``launch-acc-v1``): within a stratum, walk the
# papers in ascending ``sha256('launch-acc-v1|' + mark scheme stem)`` order, take the holdout
# quota first, then the dev quota.

LAUNCH_SALT = "launch-acc-v1"
#: stratum -> (holdout papers, dev papers): 8 holdout and 4 dev, in the ratio 2:2:4 / 1:1:2.
LAUNCH_QUOTAS: dict[str, tuple[int, int]] = {
    "0610-p1": (2, 1),
    "0610-p2": (2, 1),
    "5070-p1": (4, 2),
}


def launch_hash(ms_stem: str) -> str:
    """The sort key of a mark scheme stem such as ``0610_w21_ms_11``."""
    return hashlib.sha256(f"{LAUNCH_SALT}|{ms_stem}".encode()).hexdigest()


def launch_seed(split: str) -> int:
    """The drawing seed of a split (``dev`` or ``holdout``): fixed before any paper is drawn."""
    return int(hashlib.sha256(f"{LAUNCH_SALT}|mcq-{split}".encode()).hexdigest()[:8], 16)


def _stratum(ms_stem: str) -> str | None:
    parts = ms_stem.split("_")
    if len(parts) != 4 or parts[2] != "ms":
        raise ValueError(f"not a mark scheme stem: {ms_stem!r}")
    key = f"{parts[0]}-p{parts[3][:1]}"
    return key if key in LAUNCH_QUOTAS else None


def _paper_stem(ms_stem: str) -> str:
    code, sess, _ms, variant = ms_stem.split("_")
    return f"{code}_{sess}_{variant}"


def select_launch_papers(checked: Iterable[str]) -> dict[str, tuple[str, ...]]:
    """The 12 launch papers, as ``{"holdout": 8 stems, "dev": 4 stems}`` (paper stems).

    ``checked`` is the mark scheme stems whose key was checked. A paper with no checked key is
    never picked: the walk simply reaches the next stem.
    """
    strata: dict[str, list[str]] = {key: [] for key in LAUNCH_QUOTAS}
    for ms_stem in set(checked):
        key = _stratum(ms_stem)
        if key is not None:
            strata[key].append(ms_stem)
    holdout: list[str] = []
    dev: list[str] = []
    for key, (n_holdout, n_dev) in LAUNCH_QUOTAS.items():
        ordered = sorted(strata[key], key=launch_hash)
        if len(ordered) < n_holdout + n_dev:
            raise ValueError(
                f"stratum {key}: {len(ordered)} checked papers, {n_holdout + n_dev} needed"
            )
        holdout += [_paper_stem(s) for s in ordered[:n_holdout]]
        dev += [_paper_stem(s) for s in ordered[n_holdout : n_holdout + n_dev]]
    return {"holdout": tuple(holdout), "dev": tuple(dev)}


# The marking plans are authored once, before any model call, from the selection above (the
# stems are checked against ``select_launch_papers`` by a test). Each plan varies the profile,
# pen and mark style the way the 0625 plans do; the realised draws come from the split's seed.
LAUNCH_DEV_PLANS: tuple[PaperPlan, ...] = (
    PaperPlan("0610_m25_12", "phone-moderate", "black", "circle", 0.66, 1, 0, 3),
    PaperPlan("0610_s25_22", "scanner-clean", "blue", "tick", 0.70, 0, 0, 2),
    PaperPlan("5070_w21_12", "phone-mild", "black", "circle", 0.64, 2, 1, 2),
    PaperPlan("5070_s25_12", "phone-rough", "pencil", "cross", 0.72, 1, 0, 3),
)
LAUNCH_HOLDOUT_PLANS: tuple[PaperPlan, ...] = (
    PaperPlan("0610_w21_11", "phone-moderate", "blue", "circle", 0.68, 1, 0, 2),
    PaperPlan("0610_w25_12", "phone-mild", "black", "tick", 0.62, 0, 1, 3),
    PaperPlan("0610_w24_22", "scanner-clean", "black", "circle", 0.74, 1, 0, 1),
    PaperPlan("0610_s26_21", "phone-rough", "blue", "circle", 0.60, 3, 0, 3),
    PaperPlan("5070_s20_11", "phone-mild", "red", "circle", 0.70, 0, 0, 2),
    PaperPlan("5070_s25_11", "phone-moderate", "black", "cross", 0.66, 2, 1, 4),
    PaperPlan("5070_s20_12", "scanner-clean", "blue", "circle", 0.75, 0, 0, 1),
    PaperPlan("5070_w24_11", "phone-moderate", "pencil", "tick", 0.63, 1, 0, 3),
)

PLAN_SETS: dict[str, tuple[PaperPlan, ...]] = {
    "0625": PLANS,
    "launch-dev": LAUNCH_DEV_PLANS,
    "launch-holdout": LAUNCH_HOLDOUT_PLANS,
}
DEFAULT_SEEDS: dict[str, int] = {
    "0625": 20261204,
    "launch-dev": launch_seed("dev"),
    "launch-holdout": launch_seed("holdout"),
}
#: Plan sets whose question papers are fetched from the web; every other set is staged locally.
FETCHABLE = frozenset({"0625"})


# --------------------------------------------------------------------------- fetch


def qp_filename(stem: str) -> str:
    """``0625_s23_22`` -> ``0625_s23_qp_22.pdf``."""
    code, sess, pv = stem.split("_")
    return f"{code}_{sess}_qp_{pv}.pdf"


def ms_path(stem: str, scheme_dir: Path | None = None) -> Path:
    """The paper's mark scheme JSON: ``corpus/mark-schemes`` unless ``scheme_dir`` is given."""
    code, sess, pv = stem.split("_")
    return (MS_DIR if scheme_dir is None else scheme_dir) / f"{code}_{sess}_ms_{pv}.json"


def load_key(stem: str, scheme_dir: Path | None = None) -> dict[str, str]:
    """The paper's answer key by question id, from the det-parsed mark scheme."""
    data = json.loads(ms_path(stem, scheme_dir).read_text())
    key: dict[str, str] = {}
    for q in data["questions"]:
        letter = q.get("mcq_answer")
        if q.get("type") != "mcq" or letter not in tuple(LETTERS):
            raise ValueError(f"{stem}: question {q.get('id')} is not a lettered MCQ")
        key[str(q["id"])] = letter
    if sorted(key, key=int) != [str(i) for i in range(1, N_QUESTIONS + 1)]:
        raise ValueError(f"{stem}: expected questions 1..{N_QUESTIONS}, got {sorted(key)}")
    return key


def _download(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
    with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
        body = resp.read()
        declared = resp.headers.get("Content-Length")
    if declared is not None and int(declared) != len(body):
        raise ValueError(f"truncated: {len(body)} of {declared} bytes")
    return body


def _plausible_pdf(data: bytes) -> str | None:
    """Why ``data`` is not a complete question paper PDF (8 to 40 pages), else None."""
    if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-2048:]:
        return "not a complete PDF"
    try:
        with fitz.open(stream=data, filetype="pdf") as doc:
            pages = doc.page_count
    except (RuntimeError, ValueError) as exc:
        return f"unreadable PDF ({exc})"
    if not 8 <= pages <= 40:
        return f"implausible page count {pages}"
    return None


def cmd_stage(plan_set: str, sources: Sequence[Path], dest: Path) -> int:
    """Copy each plan's question paper from local directories into a new, empty ``dest``.

    A paper is looked for in each source in the order given, directly and under ``<code>/``;
    the first copy found is used. Nothing is written unless every paper is found and plausible.
    ``dest`` gets a ``MANIFEST.sha256`` (``<sha256>  <file>``) so the staged papers are pinned.
    """
    if dest.exists() and any(dest.iterdir()):
        print(f"{dest} is not empty: stage into a new, empty directory", file=sys.stderr)
        return 2
    found: dict[str, bytes] = {}
    problems: list[str] = []
    for plan in PLAN_SETS[plan_set]:
        name = qp_filename(plan.stem)
        candidates = [
            c
            for src in sources
            for c in (src / name, src / plan.stem.split("_")[0] / name)
            if c.is_file()
        ]
        if not candidates:
            problems.append(f"missing {name}")
            continue
        data = candidates[0].read_bytes()
        why = _plausible_pdf(data)
        if why is not None:
            problems.append(f"{name}: {why} ({candidates[0]})")
            continue
        found[name] = data
    if problems:
        for line in problems:
            print(line, file=sys.stderr)
        return 2
    dest.mkdir(parents=True, exist_ok=True)
    for name, data in found.items():
        (dest / name).write_bytes(data)
        print(f"staged {name} {len(data)} bytes", file=sys.stderr)
    manifest = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in sorted(found.items())
    )
    (dest / "MANIFEST.sha256").write_text(manifest, encoding="utf-8")
    return 0


def cmd_fetch(dest: Path, plan_set: str = "0625") -> int:
    """Fetch each plan's question paper into ``dest`` (sequential, polite, verified)."""
    if plan_set not in FETCHABLE:
        print(
            f"plan set {plan_set!r} is not fetched from the web: "
            "use `stage` with local directories",
            file=sys.stderr,
        )
        return 2
    dest.mkdir(parents=True, exist_ok=True)
    failures = 0
    for plan in PLAN_SETS[plan_set]:
        name = qp_filename(plan.stem)
        target = dest / name
        if target.exists():
            print(f"have {name}", file=sys.stderr)
            continue
        try:
            data = _download(f"{BASE_URL}/{name}")
            if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-2048:]:
                raise ValueError("not a complete PDF")
            with fitz.open(stream=data, filetype="pdf") as doc:
                if not 8 <= doc.page_count <= 40:
                    raise ValueError(f"implausible page count {doc.page_count}")
            target.write_bytes(data)
            print(f"fetched {name} {len(data)} bytes", file=sys.stderr)
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            failures += 1
            print(f"FAILED {name}: {exc}", file=sys.stderr)
        time.sleep(PAUSE_SECONDS)
    return 1 if failures else 0


# ------------------------------------------------------------------ locate options

Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class OptionBoxes:
    """Where one question's four option letters are, in page points."""

    page: int
    boxes: dict[str, Box]
    #: left gutter free of other words, per letter, in points (for placing a tick or cross).
    gutter: dict[str, float]
    #: how the four letters are laid out: column | row | grid | scatter (letters around a
    #: diagram, found by the fallback). Never written into the truth rows.
    layout: str = "column"


class OptionGeometryError(ValueError):
    """Option letters could not be located, or their geometry cannot carry a drawn mark."""


#: One ``page.get_text("words")`` entry: ``(x0, y0, x1, y1, word, block, line, word number)``.
_Word = tuple[float, float, float, float, str, int, int, int]


def _page_words(page: fitz.Page) -> list[_Word]:
    """``page.get_text("words")``, typed (PyMuPDF's stub types it as a union of every mode)."""
    return cast("list[_Word]", page.get_text("words"))


def _question_anchors(
    doc: fitz.Document, first: int = 1, last: int = N_QUESTIONS
) -> list[tuple[int, int, float]]:
    """``(question, page, y)`` for question numbers ``first``..``last`` in the left margin."""
    anchors: list[tuple[int, int, float]] = []
    want = first
    for pno in range(doc.page_count):
        page = doc[pno]
        height = page.rect.height
        words = sorted(_page_words(page), key=lambda w: (w[1], w[0]))
        for w in words:
            x0, y0, _x1, _y1, text = w[:5]
            if not (44.0 <= x0 <= 58.0 and 30.0 <= y0 <= height - 50.0):
                continue
            if re.fullmatch(r"\d{1,2}", text) and int(text) == want:
                anchors.append((want, pno, float(y0)))
                want += 1
                if want > last:
                    return anchors
    return anchors


def _layout_kind(boxes: list[Box]) -> str | None:
    """``column`` or ``row`` (four letters in line), ``grid`` (2x2), else None."""
    xs = [b[0] for b in boxes]
    ys = [b[1] for b in boxes]
    if max(xs) - min(xs) < 4.0 and all(ys[i + 1] - ys[i] > 8.0 for i in range(3)):
        return "column"
    if max(ys) - min(ys) < 4.0 and all(xs[i + 1] > xs[i] for i in range(3)):
        return "row"
    if (
        xs[0] < xs[1]
        and xs[2] < xs[3]
        and abs(ys[0] - ys[1]) < 20.0
        and abs(ys[2] - ys[3]) < 20.0
        and ys[2] > ys[0]
    ):
        return "grid"
    return None


def _layout_score(boxes: list[Box]) -> int:
    """3 for a column or a row of four letters, 2 for a 2x2 grid, else 0."""
    kind = _layout_kind(boxes)
    return {"column": 3, "row": 3, "grid": 2}.get(kind or "", 0)


def _find_sequence(letters: list[tuple[str, Box]]) -> list[Box] | None:
    """The most regular A-B-C-D run (column, row or 2x2 grid), in reading order.

    Standalone capital letters also occur inside stems and option text ("A neutron ..."), so
    the first A-B-C-D subsequence is not enough: every ordered choice is scored for how
    regularly the four letters are laid out, and the last of the best-scored wins.
    """
    # An option's own text may start with the same letter ("A  A neutron ..."): skip the
    # second of two equal letters side by side on one line.
    kept: list[tuple[str, Box]] = []
    for letter, box in letters:
        if kept and kept[-1][0] == letter and abs(kept[-1][1][1] - box[1]) < 3.0:
            continue
        kept.append((letter, box))
    idx = {c: [i for i, (letter, _b) in enumerate(kept) if letter == c] for c in LETTERS}
    best: tuple[int, int, list[Box]] | None = None
    for ia in idx["A"]:
        for ib in (i for i in idx["B"] if i > ia):
            for ic in (i for i in idx["C"] if i > ib):
                for id_ in (i for i in idx["D"] if i > ic):
                    boxes = [kept[i][1] for i in (ia, ib, ic, id_)]
                    score = _layout_score(boxes)
                    if score and (best is None or (score, ia) >= (best[0], best[1])):
                        best = (score, ia, boxes)
    return None if best is None else best[2]


def _find_by_last(letters: list[tuple[str, Box]]) -> list[Box] | None:
    """Fallback for options labelled around a diagram (not in A-B-C-D reading order).

    The last occurrence of each letter, accepted only when the four boxes are all distinct and
    no two overlap. The stem's own leading "A" is never last when the option labels follow it.
    """
    last: dict[str, Box] = {}
    for letter, box in letters:
        last[letter] = box
    if set(last) != set(LETTERS):
        return None
    boxes = [last[c] for c in LETTERS]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1 :]:
            if min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1]):
                return None
    return boxes


#: Largest side, in points, of a located option letter. A letter is about 7 x 10 pt; anything
#: much bigger is a heading, a diagram or a word, not an option label.
MAX_LETTER_SIDE = 20.0
#: How far a drawn circle reaches from a letter's centre, in multiples of its half-axes: the
#: widest ``draw_circle`` loop is ``max(8, w/2 + 5)`` by ``max(9, h/2 + 3.5)`` times its
#: ``rng.uniform(0.95, 1.12)`` size jitter times ``1 + wobble 0.09 + drift 0.10``.
CIRCLE_REACH = 1.12 * (1.0 + 0.09 + 0.10)


def _centre(box: Box) -> tuple[float, float]:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def _mark_would_reach(box: Box, other: Box) -> bool:
    """True when a circle drawn round ``box``'s letter can swallow the centre of ``other``."""
    cx, cy = _centre(box)
    ox, oy = _centre(other)
    rx = max(8.0, (box[2] - box[0]) / 2 + 5.0) * CIRCLE_REACH
    ry = max(9.0, (box[3] - box[1]) / 2 + 3.5) * CIRCLE_REACH
    return ((ox - cx) / rx) ** 2 + ((oy - cy) / ry) ** 2 < 1.0


def _geometry_problems(boxes: dict[str, Box], page: fitz.Rect) -> list[str]:
    """Why four located option boxes cannot carry a drawn mark, one line each (empty if fine)."""
    problems: list[str] = []
    for letter, (x0, y0, x1, y1) in boxes.items():
        if x1 - x0 > MAX_LETTER_SIDE or y1 - y0 > MAX_LETTER_SIDE:
            problems.append(
                f"option {letter} is not letter sized ({x1 - x0:.1f} x {y1 - y0:.1f} pt)"
            )
        if x0 < page.x0 or x1 > page.x1 or y0 < page.y0 or y1 > page.y1:
            problems.append(f"option {letter} is outside the page")
    letters = list(boxes)
    for i, a in enumerate(letters):
        for b in letters[i + 1 :]:
            ba, bb = boxes[a], boxes[b]
            if min(ba[2], bb[2]) > max(ba[0], bb[0]) and min(ba[3], bb[3]) > max(ba[1], bb[1]):
                problems.append(f"option boxes {a} and {b} overlap")
    for a in letters:
        reached = [b for b in letters if b != a and _mark_would_reach(boxes[a], boxes[b])]
        if reached:
            problems.append(f"a mark on option {a} would reach the letter of {', '.join(reached)}")
    return problems


def locate_options(
    doc: fitz.Document, first: int = 1, last: int = N_QUESTIONS
) -> dict[str, OptionBoxes]:
    """Option-letter boxes for questions ``first``..``last``.

    Raises ``OptionGeometryError`` naming every question whose four letters cannot be located
    or whose geometry cannot carry a drawn mark (letters not letter sized, overlapping, or so
    close that a circle round one reaches another), so no truth is ever drawn on a guess. A
    ``ValueError`` is raised when the question numbers themselves are not all found.
    """
    anchors = _question_anchors(doc, first, last)
    wanted = last - first + 1
    if len(anchors) != wanted:
        raise ValueError(f"found {len(anchors)} of {wanted} question numbers")
    out: dict[str, OptionBoxes] = {}
    problems: list[str] = []
    unusable: list[str] = []
    for idx, (q, pno, y_top) in enumerate(anchors):
        page = doc[pno]
        nxt = anchors[idx + 1] if idx + 1 < len(anchors) else None
        y_bottom = nxt[2] - 1.0 if nxt is not None and nxt[1] == pno else page.rect.height - 52.0
        words = _page_words(page)
        in_region = [
            w
            for w in sorted(words, key=lambda w: (round(w[1] / 4.0), w[0]))
            if y_top - 1.0 <= w[1] and w[3] <= y_bottom + 1.0 and w[0] > 58.0
        ]
        letters = [
            (w[4], (float(w[0]), float(w[1]), float(w[2]), float(w[3])))
            for w in in_region
            if w[4] in tuple(LETTERS)
        ]
        run = _find_sequence(letters)
        layout = None if run is None else _layout_kind(run)
        if run is None:
            run = _find_by_last(letters)
            layout = "scatter"
        if run is None:
            problems.append(str(q))
            continue
        boxes = dict(zip(LETTERS, run, strict=True))
        bad = _geometry_problems(boxes, page.rect)
        if bad:
            unusable.append(f"question {q}: {'; '.join(bad)}")
            continue
        gutter: dict[str, float] = {}
        for letter, (x0, y0, _x1, y1) in boxes.items():
            left_edge = 30.0  # the page margin: marks may sit left of the letter column
            for w in words:
                same_line = min(w[3], y1) - max(w[1], y0) > 0.4 * (y1 - y0)
                if same_line and w[2] <= x0 - 0.5 and w[0] != x0:
                    left_edge = max(left_edge, float(w[2]))
            gutter[letter] = x0 - left_edge
        out[str(q)] = OptionBoxes(pno, boxes, gutter, layout or "scatter")
    messages: list[str] = []
    if problems:
        messages.append(f"option letters not found for questions {', '.join(problems)}")
    messages += unusable
    if messages:
        raise OptionGeometryError("; ".join(messages))
    return out


def geometry_summary(options: dict[str, OptionBoxes]) -> dict[str, Any]:
    """How a paper's options were located: a count per layout and the diagram-label questions."""
    counts = Counter(ob.layout for ob in options.values())
    return {
        "layouts": dict(sorted(counts.items())),
        "scatter_questions": sorted(
            (q for q, ob in options.items() if ob.layout == "scatter"), key=int
        ),
    }


# ------------------------------------------------------------------------- drawing


def _jit(rng: random.Random, scale: float) -> float:
    return rng.gauss(0.0, scale)


def _stroke(
    shape: fitz.Shape, pts: list[tuple[float, float]], pen: str, rng: random.Random
) -> None:
    color, width, opacity = PENS[pen]
    w = width * rng.uniform(0.85, 1.2)
    shape.draw_polyline([fitz.Point(x, y) for x, y in pts])
    shape.finish(
        color=color,
        fill=None,
        width=w,
        closePath=False,
        lineCap=1,
        lineJoin=1,
        stroke_opacity=opacity,
    )


def draw_circle(shape: fitz.Shape, box: Box, pen: str, rng: random.Random) -> None:
    """A hand-drawn loop around the letter: overshoots its start, wobbles, sits off-centre."""
    x0, y0, x1, y1 = box
    cx = (x0 + x1) / 2 + _jit(rng, 0.7)
    cy = (y0 + y1) / 2 + _jit(rng, 0.7)
    rx = max(8.0, (x1 - x0) / 2 + 5.0) * rng.uniform(0.95, 1.12)
    ry = max(9.0, (y1 - y0) / 2 + 3.5) * rng.uniform(0.95, 1.12)
    start = rng.uniform(0, 2 * math.pi)
    sweep = 2 * math.pi + rng.uniform(0.3, 0.8)
    phase = rng.uniform(0, 2 * math.pi)
    wobble = rng.uniform(0.04, 0.09)
    drift = rng.uniform(-0.10, 0.10)  # the loop's end sits a little off its start
    n = 56
    pts = []
    for i in range(n + 1):
        t = i / n
        ang = start + sweep * t
        r = 1.0 + wobble * math.sin(2 * ang + phase) + drift * t
        pts.append((cx + rx * r * math.cos(ang), cy + ry * r * math.sin(ang)))
    _stroke(shape, pts, pen, rng)


def _place_beside(box: Box, gutter: float, size: float) -> tuple[float, float]:
    """Top-left of a ``size`` glyph: in the left gutter when there is room, else over the letter."""
    x0, y0, x1, y1 = box
    cy = (y0 + y1) / 2
    if gutter >= size + 4.0:
        return x0 - size - 3.0, cy - size / 2
    return (x0 + x1) / 2 - size / 2, cy - size / 2


def draw_tick(shape: fitz.Shape, box: Box, gutter: float, pen: str, rng: random.Random) -> None:
    size = rng.uniform(11.0, 14.0)
    ox, oy = _place_beside(box, gutter, size)
    ox += _jit(rng, 0.5)
    oy += _jit(rng, 0.5)
    pts = [
        (ox + 0.00 * size, oy + 0.55 * size + _jit(rng, 0.3)),
        (ox + 0.18 * size, oy + 0.72 * size),
        (ox + 0.36 * size, oy + 0.98 * size + _jit(rng, 0.3)),
        (ox + 0.70 * size, oy + 0.40 * size),
        (ox + 1.05 * size, oy - 0.10 * size + _jit(rng, 0.3)),
    ]
    _stroke(shape, pts, pen, rng)


def draw_cross(shape: fitz.Shape, box: Box, gutter: float, pen: str, rng: random.Random) -> None:
    """An X written beside the letter (not through it: through it would read as deleted)."""
    size = rng.uniform(8.0, 10.5)
    ox, oy = _place_beside(box, gutter, size)
    ox += _jit(rng, 0.4)
    oy += _jit(rng, 0.4)
    _stroke(
        shape,
        [(ox, oy + _jit(rng, 0.3)), (ox + size, oy + size + _jit(rng, 0.3))],
        pen,
        rng,
    )
    _stroke(
        shape,
        [(ox + size, oy + _jit(rng, 0.3)), (ox + _jit(rng, 0.3), oy + size)],
        pen,
        rng,
    )


def draw_strike(shape: fitz.Shape, box: Box, pen: str, rng: random.Random) -> None:
    """A deleted option: a zig-zag scribble through the letter."""
    x0, y0, x1, y1 = box
    pad = 3.5
    left, right = x0 - pad, x1 + pad
    top, bottom = y0 - 1.0, y1 + 1.0
    pts = []
    passes = rng.choice((3, 4))
    for i in range(passes + 1):
        x = left if i % 2 == 0 else right
        y = top + (bottom - top) * (i / passes)
        pts.append((x + _jit(rng, 0.5), y + _jit(rng, 0.5)))
    _stroke(shape, pts, pen, rng)


def draw_mark(
    shape: fitz.Shape, style: str, ob: OptionBoxes, letter: str, pen: str, rng: random.Random
) -> None:
    box = ob.boxes[letter]
    if style == "circle":
        draw_circle(shape, box, pen, rng)
    elif style == "tick":
        draw_tick(shape, box, ob.gutter[letter], pen, rng)
    elif style == "cross":
        draw_cross(shape, box, ob.gutter[letter], pen, rng)
    else:
        raise ValueError(f"unknown style {style!r}")


# ------------------------------------------------------------------- truth planning


def plan_answers(plan: PaperPlan, key: dict[str, str], rng: random.Random) -> dict[str, dict]:
    """Per-question truth: chosen options, status, style, deleted options.

    Chosen options do not look at the key except through ``p_correct``: that share of the
    single-marked answers (an exact count) equals the key and the rest are a uniform wrong option.
    """
    qids = [str(i) for i in range(1, N_QUESTIONS + 1)]
    rest = qids[:]
    rng.shuffle(rest)
    blanks = set(rest[: plan.blanks])
    doubles = set(rest[plan.blanks : plan.blanks + plan.doubles])
    changers = set(rest[plan.blanks + plan.doubles : plan.blanks + plan.doubles + plan.changes])
    singles = [q for q in qids if q not in blanks and q not in doubles]
    order = singles[:]
    rng.shuffle(order)
    # An exact count, not a coin per question, so every paper lands on its target share.
    agree = set(order[: round(plan.p_correct * len(singles))])
    truth: dict[str, dict] = {}
    for q in qids:
        k = key[q]
        if q in blanks:
            truth[q] = {"chosen": [], "status": "blank", "style": None, "deleted": []}
            continue
        style = plan.style if rng.random() > STYLE_MIX else rng.choice(STYLES)
        if q in doubles:
            a, b = sorted(rng.sample(LETTERS, 2))
            truth[q] = {"chosen": [a, b], "status": "double", "style": style, "deleted": []}
            continue
        pick = k if q in agree else rng.choice([c for c in LETTERS if c != k])
        deleted: list[str] = []
        status = "single"
        if q in changers:
            status = "changed"
            deleted = [rng.choice([c for c in LETTERS if c != pick])]
        truth[q] = {"chosen": [pick], "status": status, "style": style, "deleted": deleted}
    return truth


# ---------------------------------------------------------------------- distortion


def _noise(arr: np.ndarray, sigma: float, rng: np.random.Generator) -> np.ndarray:
    if sigma <= 0:
        return arr
    return arr + rng.normal(0.0, sigma, arr.shape)


def distort(img: Image.Image, prof: Profile, rng: random.Random) -> tuple[Image.Image, dict]:
    """Phone-style distortions for one page; returns the image and what was applied."""
    applied: dict[str, Any] = {"profile": prof.name}
    if prof.name == "scanner-clean":
        applied.update(rotation_deg=0.0, blur_px=0.0, noise_sigma=0.0, perspective=0.0)
        return img, applied
    w, h = img.size
    surround = (
        round(rng.uniform(150, 200)),
        round(rng.uniform(140, 190)),
        round(rng.uniform(125, 175)),
    )
    # 1. perspective: a small random quadrilateral
    if prof.perspective > 0:
        m = prof.perspective * min(w, h)
        quad = [
            (rng.uniform(0, m), rng.uniform(0, m)),
            (rng.uniform(0, m), h - rng.uniform(0, m)),
            (w - rng.uniform(0, m), h - rng.uniform(0, m)),
            (w - rng.uniform(0, m), rng.uniform(0, m)),
        ]
        src = [(0, 0), (0, h), (w, h), (w, 0)]
        # PIL maps output -> input; solve for the coefficients taking the quad to the rect.
        rows = []
        vals = []
        for (xo, yo), (xi, yi) in zip(src, quad, strict=True):
            rows.append([xo, yo, 1, 0, 0, 0, -xi * xo, -xi * yo])
            vals.append(xi)
            rows.append([0, 0, 0, xo, yo, 1, -yi * xo, -yi * yo])
            vals.append(yi)
        coeffs = np.linalg.solve(np.array(rows, dtype=float), np.array(vals, dtype=float))
        bg = Image.new("RGB", (w, h), surround)
        warped = img.transform(
            (w, h), Image.Transform.PERSPECTIVE, tuple(coeffs), resample=Image.Resampling.BICUBIC
        )
        mask = Image.new("L", (w, h), 255).transform(
            (w, h), Image.Transform.PERSPECTIVE, tuple(coeffs), resample=Image.Resampling.BILINEAR
        )
        bg.paste(warped, (0, 0), mask)
        img = bg
        applied["perspective"] = round(prof.perspective, 4)
    else:
        applied["perspective"] = 0.0
    # 2. rotation
    rot = rng.uniform(0.35, 1.0) * prof.rotation_deg * rng.choice((-1, 1))
    img = img.rotate(rot, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=surround)
    applied["rotation_deg"] = round(rot, 2)
    # 3. lighting: gradient plus vignette, and a warm cast
    arr = np.asarray(img, dtype=np.float64)
    yy, xx = np.mgrid[0:h, 0:w]
    u = xx / w - 0.5
    v = yy / h - 0.5
    ang = rng.uniform(0, 2 * math.pi)
    grad = u * math.cos(ang) + v * math.sin(ang)
    shade = 1.0 - prof.shading * (0.9 * grad + 0.9 * (u * u + v * v) * 2.0)
    arr *= shade[..., None]
    arr *= np.array([1.0, rng.uniform(0.965, 0.995), rng.uniform(0.90, 0.97)])
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    # 4. blur
    blur = prof.blur_px * rng.uniform(0.8, 1.2)
    if blur > 0:
        img = img.filter(ImageFilter.GaussianBlur(blur))
    applied["blur_px"] = round(blur, 2)
    # 5. sensor noise
    nrng = np.random.default_rng(rng.randrange(2**32))
    arr = _noise(np.asarray(img, dtype=np.float64), prof.noise_sigma, nrng)
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    applied["noise_sigma"] = round(prof.noise_sigma, 2)
    return img, applied


# ------------------------------------------------------------------------ generate


def render_page(page: fitz.Page, dpi: int) -> Image.Image:
    zoom = dpi / 72.0
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def jpeg_bytes(img: Image.Image, quality: int) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def make_paper(
    plan: PaperPlan,
    pdf_path: Path,
    out_dir: Path,
    seed: int,
    scheme_dir: Path | None = None,
    geometry_sink: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Draw one paper's marks, distort the pages, write the images and a PDF; return its record.

    ``geometry_sink`` (optional) receives ``{stem: geometry_summary}``; it never changes the record.
    """
    key = load_key(plan.stem, scheme_dir)
    digest = hashlib.sha256(f"{seed}:{plan.stem}".encode()).hexdigest()
    rng = random.Random(int(digest[:16], 16))  # noqa: S311
    prof = PROFILES[plan.profile]
    with fitz.open(pdf_path) as doc:
        options = locate_options(doc)
        if geometry_sink is not None:
            geometry_sink[plan.stem] = geometry_summary(options)
        truth = plan_answers(plan, key, rng)
        by_page: dict[int, list[str]] = {}
        for q, ob in options.items():
            by_page.setdefault(ob.page, []).append(q)
        paper_dir = out_dir / plan.stem
        paper_dir.mkdir(parents=True, exist_ok=True)
        pdf_out = fitz.open()
        page_records: list[dict[str, Any]] = []
        rows: list[dict[str, Any]] = []
        for pno in range(doc.page_count):
            page = doc[pno]
            shape = page.new_shape()
            for q in sorted(by_page.get(pno, []), key=int):
                ob = options[q]
                t = truth[q]
                for letter in t["deleted"]:
                    draw_strike(shape, ob.boxes[letter], plan.pen, rng)
                for letter in t["chosen"]:
                    draw_mark(shape, t["style"], ob, letter, plan.pen, rng)
            shape.commit(overlay=True)
            img = render_page(page, prof.dpi)
            img, applied = distort(img, prof, rng)
            data = jpeg_bytes(img, prof.jpeg_quality)
            name = f"p{pno + 1:02d}.jpg"
            (paper_dir / name).write_bytes(data)
            out_page = pdf_out.new_page(width=page.rect.width, height=page.rect.height)
            out_page.insert_image(out_page.rect, stream=data)
            page_records.append({"page": pno + 1, "file": name, "bytes": len(data), **applied})
            for q in by_page.get(pno, []):
                t = truth[q]
                ob = options[q]
                rows.append(
                    {
                        "paper_id": plan.stem,
                        "question_id": q,
                        "key": key[q],
                        "chosen": t["chosen"],
                        "status": t["status"],
                        "style": t["style"],
                        "deleted": t["deleted"],
                        "page": pno + 1,
                        "boxes": {c: [round(v, 1) for v in b] for c, b in ob.boxes.items()},
                        "pen": plan.pen,
                        "profile": plan.profile,
                        "rotation_deg": applied["rotation_deg"],
                        "blur_px": applied["blur_px"],
                        "noise_sigma": applied["noise_sigma"],
                        "perspective": applied["perspective"],
                        "jpeg_quality": prof.jpeg_quality,
                        "dpi": prof.dpi,
                    }
                )
        pdf_file = out_dir / f"{plan.stem}.pdf"
        pdf_out.save(pdf_file, deflate=True)
        pdf_out.close()
        n_pages = doc.page_count
    rows.sort(key=lambda r: int(r["question_id"]))
    single = [r for r in rows if r["status"] in ("single", "changed")]
    return {
        "paper_id": plan.stem,
        "source_pdf": qp_filename(plan.stem),
        "pdf": pdf_file.name,
        "pages": n_pages,
        "profile": plan.profile,
        "pen": plan.pen,
        "style": plan.style,
        "p_correct_target": plan.p_correct,
        "p_correct_realised": (
            round(sum(1 for r in single if r["chosen"] == [r["key"]]) / len(single), 3)
            if single
            else None
        ),
        "blanks": sum(1 for r in rows if r["status"] == "blank"),
        "doubles": sum(1 for r in rows if r["status"] == "double"),
        "changed": sum(1 for r in rows if r["status"] == "changed"),
        "page_records": page_records,
        "rows": rows,
    }


def cmd_generate(
    pdfs: Path,
    out: Path,
    seed: int,
    only: list[str] | None,
    *,
    plan_set: str = "0625",
    scheme_dir: Path | None = None,
    geometry_report: Path | None = None,
) -> int:
    out.mkdir(parents=True, exist_ok=True)
    papers: list[dict[str, Any]] = []
    geometry: dict[str, Any] = {}
    for plan in PLAN_SETS[plan_set]:
        if only and plan.stem not in only:
            continue
        pdf = pdfs / qp_filename(plan.stem)
        if not pdf.exists():
            print(f"missing {pdf.name}; run fetch or stage first", file=sys.stderr)
            return 2
        rec = make_paper(plan, pdf, out, seed, scheme_dir, geometry)
        papers.append(rec)
        print(
            f"{plan.stem}: {rec['pages']} pages, {rec['profile']}, pen {plan.pen}, "
            f"style {plan.style}, correct {rec['p_correct_realised']}, "
            f"blank {rec['blanks']}, double {rec['doubles']}, changed {rec['changed']}",
            file=sys.stderr,
        )
    with (out / "truth.jsonl").open("w", encoding="utf-8") as fh:
        for rec in papers:
            for row in rec["rows"]:
                fh.write(json.dumps(row, sort_keys=True) + "\n")
    summary = [{k: v for k, v in rec.items() if k != "rows"} for rec in papers]
    (out / "papers.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    if geometry_report is not None:
        geometry_report.write_text(json.dumps(geometry, indent=1, sort_keys=True) + "\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=cast("str", __doc__).split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    plan_sets = sorted(PLAN_SETS)
    f = sub.add_parser("fetch", help="download the public question papers (0625 only)")
    f.add_argument("--dest", type=Path, required=True)
    f.add_argument("--plan-set", choices=plan_sets, default="0625")
    st = sub.add_parser("stage", help="copy a plan set's question papers from local directories")
    st.add_argument("--plan-set", choices=plan_sets, required=True)
    st.add_argument("--from", dest="sources", type=Path, nargs="+", required=True)
    st.add_argument("--dest", type=Path, required=True, help="a new, empty directory")
    g = sub.add_parser("generate", help="draw marks, distort, write images, PDFs and truth.jsonl")
    g.add_argument("--plan-set", choices=plan_sets, default="0625")
    g.add_argument("--pdfs", type=Path, required=True)
    g.add_argument("--out", type=Path, required=True)
    g.add_argument(
        "--scheme-dir", type=Path, default=None, help="det-parsed schemes (default: corpus)"
    )
    g.add_argument(
        "--seed", type=int, default=None, help="drawing seed (default: the plan set's fixed seed)"
    )
    g.add_argument("--only", nargs="*", default=None, help="paper stems, e.g. 0625_s23_22")
    g.add_argument(
        "--geometry-report",
        type=Path,
        default=None,
        help="write how each paper's options were found",
    )
    args = ap.parse_args(argv)
    if args.cmd == "fetch":
        return cmd_fetch(args.dest, args.plan_set)
    if args.cmd == "stage":
        return cmd_stage(args.plan_set, args.sources, args.dest)
    seed = DEFAULT_SEEDS[args.plan_set] if args.seed is None else args.seed
    return cmd_generate(
        args.pdfs,
        args.out,
        seed,
        args.only,
        plan_set=args.plan_set,
        scheme_dir=args.scheme_dir,
        geometry_report=args.geometry_report,
    )


if __name__ == "__main__":
    raise SystemExit(main())
