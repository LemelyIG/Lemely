#!/usr/bin/env python3
# ruff: noqa: E501, ANN401, S101, S311, S603, S607, D105, TC003, RUF059
# A replay script, not product code: long report strings, duck-typed fitz pages, seeded
# (non-crypto) draws and a fixed-argument git call are deliberate.
"""Free measurement sweep for the "Mark without them" missing-pages design (stages M0 to M3).

Makes no model call and needs no API key. It re-runs stored binder reads with pages
deleted, so every number here is a replay: nothing is sent anywhere.

The rules are a port of the design author's prototype (``proto5x`` is the recommended
rule, ``proto6x`` adds the edge check R7). Behaviour is kept line for line so the
published table reproduces; the only changes are that the paths are arguments, the
script is a parameter instead of a global, R7 is a switch, and the seeds are fixed.

Run from the repository root, one command per stage::

    PYTHONPATH=. python scripts/missing_pages_sweep.py table        # M0, the design table
    PYTHONPATH=. python scripts/missing_pages_sweep.py cells        # M0, the missing cells
    PYTHONPATH=. python scripts/missing_pages_sweep.py heldout      # M1
    PYTHONPATH=. python scripts/missing_pages_sweep.py regress      # M2
    PYTHONPATH=. python scripts/missing_pages_sweep.py map          # M3
    PYTHONPATH=. python scripts/missing_pages_sweep.py all

Paths are overridden with environment variables. ``MPS_CACHE_ROOT``
(``BUILD/accuracy-runs``) and ``MPS_REFERENCE`` (the claude-c reference scripts) default to
the main checkout's, because that data is not committed; ``MPS_SCHEMES`` (mark schemes)
and ``MPS_FIXTURES`` (the recorded 0625/41 reads) default to the committed ones of this
checkout. ``MPS_QP_ROOT`` (question-paper PDFs) defaults to ``corpus/question-papers``,
which commits no PDF: ``map`` stops with an error until it is set.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import itertools
import json
import logging
import math
import os
import random
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import fitz  # noqa: E402  (after the path insert)
import structlog  # noqa: E402

from lemely.core.binding import (  # noqa: E402
    BindingCheck,
    SeenLabel,
    SeenWriting,
    StreamItem,
)
from lemely.core.binding_gate import (  # noqa: E402
    GateThresholds,
    SkippedParts,
    all_multiple_choice,
    check_duplicate_ids,
    check_label_coverage,
    check_second_read,
    check_shape,
    check_shift,
    check_unknown_ids,
    skipped_parts,
)
from lemely.core.label_sequence import BoundStream, bind_stream  # noqa: E402
from lemely.core.loose_schemas import MarkScheme  # noqa: E402
from lemely.core.schemas import ExtractedAnswers  # noqa: E402
from lemely.io.binding.label_binder import (  # noqa: E402
    BoundRead,
    parse_stream_items,
    to_bound_read,
)

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.CRITICAL))


def _main_checkout(root: Path) -> Path:
    """The main checkout of the repository ``root`` belongs to (``root`` itself unless it is a linked worktree).

    A linked worktree's ``.git`` is a file naming ``<main>/.git/worktrees/<name>``, as an
    absolute path or (``worktree.useRelativePaths``) relative to the file. Any other
    ``.git`` file (a submodule's, a ``--separate-git-dir`` checkout's) names no main
    checkout, and ``root`` is returned.
    """
    pointer = root / ".git"
    if not pointer.is_file():
        return root
    text = pointer.read_text().strip()
    if not text.startswith("gitdir:"):
        return root
    gitdir = (root / text.removeprefix("gitdir:").strip()).resolve()
    if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git":
        return gitdir.parents[2]
    return root


MAIN = _main_checkout(REPO_ROOT)
QP_ROOT = Path(os.environ.get("MPS_QP_ROOT", REPO_ROOT / "corpus/question-papers"))
SCHEMES = Path(os.environ.get("MPS_SCHEMES", REPO_ROOT / "corpus/mark-schemes"))
CACHE_ROOT = Path(os.environ.get("MPS_CACHE_ROOT", MAIN / "BUILD/accuracy-runs"))
REFERENCE = Path(os.environ.get("MPS_REFERENCE", CACHE_ROOT / "claude-c-reference"))
FIXTURES = Path(
    os.environ.get("MPS_FIXTURES", REPO_ROOT / "tests/fixtures/binding/0625_w24_41/streams")
)
SEED = 1
TH = GateThresholds()
# Switches a cell sets for the process that runs it (a worker runs one cell at a time).
RULES: dict[str, bool] = {"r4": True}

# Six leaves of 0625/41 O/N 2024 that the automatic page map does not place; the design's
# prototype filled them by hand. ``map`` reports what an automatic rule gives for each.
HAND_FILLED = {"2b_i": 7, "2b_ii": 7, "4b_ii": 11, "4b_iii": 11, "8c_ii": 19, "8d": 19}
# Label-position settings of the page-map builder that gave the published yield.
POS_ARGS = (62, 130)
# The real 0625/41 scan has no printed page 5 (a blank page); scan page index -> printed page.
W24_41_PRINT: Callable[[int], int] = lambda s: s + 1 if s < 4 else s + 2  # noqa: E731


# ------------------------------------------------- what the gate does with one read
# Local copies of the per-read pieces ``lemely.io.binding.orchestrate`` keeps private
# (``_Read``, ``_label_coverage``, ``_label_checks``, ``_skipped`` and their constants),
# taken as they stood at c9c0002a. They freeze how the checks are put together and with
# what constants, so that a refactor of ``orchestrate`` cannot move the replay silently.
# The checks themselves (``check_*``, ``skipped_parts``, ``GateThresholds``) and the
# binder (``bind_stream``, ``to_bound_read``) are the live public ones: a change to them
# moves the replay as it moves production, which is wanted.
# ``tests/test_missing_pages_sweep_drift.py`` goes red when ``orchestrate`` or these copies
# change (behaviour or source). Re-freeze or re-port, update its pins and re-pin the sweep.

# A read whose bound leaves are fewer than this share of the paper's leaves is a stub.
_MIN_READ_LABEL_COVERAGE = 0.3
# Reasons in ``StreamRead.drops`` for a reply item left out that may have been writing.
_LOST_ITEM_REASONS = ("malformed_item", "unknown_type")


@dataclass(frozen=True, slots=True)
class _Read:
    """One read of the script: what ``bind_stream`` made of it, as records and as bound."""

    bound: BoundRead
    writings: dict[str, list[SeenWriting]]
    doubts: dict[str, list[str]] = field(default_factory=dict)
    stream: BoundStream | None = None
    items: tuple[StreamItem, ...] = ()
    stub: bool = False


def _label_coverage(bound: BoundStream) -> float:
    """The share of the paper's leaves whose label the read bound (1.0 for no leaves)."""
    total = len(bound.leaves) + len(bound.unaligned_ids)
    return len(bound.leaves) / total if total else 1.0


def _label_checks(
    read: BoundRead,
    mark_scheme: MarkScheme,
    thresholds: GateThresholds,
    skipped: SkippedParts | None = None,
) -> list[BindingCheck]:
    """G1, G2, G5, G6 and G7 over one bound read."""
    extracted = ExtractedAnswers(paper_id="", source_scan="", answers=read.answers)
    return [
        check_unknown_ids(extracted, mark_scheme),
        check_duplicate_ids(extracted),
        check_label_coverage(
            extracted,
            mark_scheme,
            read.unaligned_ids,
            read.unplaced_labels,
            thresholds,
            listing_suspects=read.listing_suspects,
            lost_items=sum(read.drops.get(reason, 0) for reason in _LOST_ITEM_REASONS),
            unaligned_reasons=read.unaligned_reasons,
            skipped=skipped,
        ),
        check_shape(extracted, mark_scheme, thresholds),
        *check_shift(extracted, mark_scheme, thresholds),
    ]


def _skipped(read: _Read | None, other: _Read | None, mark_scheme: MarkScheme) -> SkippedParts:
    """The parts of ``read`` that both reads show the student skipped on a handwritten sheet."""
    if read is None or other is None or read.stream is None or other.stream is None:
        return SkippedParts()
    return skipped_parts(read.stream, other.stream, mark_scheme)


# --------------------------------------------------------------------------- statistics


def upper_bound(events: int, n: int, alpha: float = 0.05) -> float:
    """One-sided Clopper-Pearson upper bound of a rate, ``events`` of ``n``."""
    if n <= 0:
        return float("nan")
    if events >= n:
        return 1.0
    if events == 0:
        return 1.0 - alpha ** (1.0 / n)
    lo, hi = events / n, 1.0
    for _ in range(80):  # bisection on the binomial tail
        mid = (lo + hi) / 2
        tail = sum(math.comb(n, k) * mid**k * (1 - mid) ** (n - k) for k in range(events + 1))
        if tail > alpha:
            lo = mid
        else:
            hi = mid
    return hi


def wilson(events: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson two-sided 95% interval."""
    if n <= 0:
        return (float("nan"), float("nan"))
    p = events / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


# --------------------------------------------------------------------------- page map (M3)

_NUM = re.compile(r"^\d{1,2}$")
_PART = re.compile(r"^\([a-z]{1,4}\)$")


def bold_labels(doc: Any) -> list[tuple[int, str]]:
    """Printed labels in bold at the left margin, ``(pdf page, label)``; cover and blank pages skipped."""
    out: list[tuple[int, str]] = []
    for pno in range(1, doc.page_count):
        page = doc[pno]
        if "BLANK PAGE" in page.get_text("text") and len(page.get_text("text")) < 400:
            continue
        toks: list[tuple[int, float, str]] = []
        h = page.rect.height
        for b in page.get_text("dict")["blocks"]:
            for ln in b.get("lines", []):
                if abs(ln["dir"][0] - 1) > 0.01:
                    continue
                for s in ln["spans"]:
                    if "bold" not in s["font"].lower() and not s["flags"] & 16:
                        continue
                    x, y = s["bbox"][0], s["origin"][1]
                    if y < 50 or y > h - 45:
                        continue
                    for m in re.finditer(r"\S+", s["text"]):
                        t = m.group()
                        sub = re.findall(r"\(\w{1,4}\)|\d{1,2}(?!\w)|\S+", t)
                        w = (s["bbox"][2] - s["bbox"][0]) / max(1, len(s["text"]))
                        for tt in sub:
                            toks.append((round(y), x + w * m.start(), tt))
        rows: dict[int, list[tuple[float, str]]] = collections.OrderedDict()
        for y, x, t in sorted(toks):
            k = next((k for k in rows if abs(k - y) <= 2), y)
            rows.setdefault(k, []).append((x, t))
        for row in rows.values():
            row.sort()
            acc: list[str] = []
            for x, t in row:
                if (_NUM.match(t) and not acc and x < 62) or (_PART.match(t) and x < 130):
                    acc.append(t)
                else:
                    break
            if acc:
                out.append((pno + 1, "".join(acc)))
    return out


def pos_labels(doc: Any, xnum: float, xpart: float, *, with_pos: bool = False) -> list[Any]:
    """Labels read by position on the page (any font): ``(pdf page, label)`` or with ``(y, x)``."""
    out: list[Any] = []
    for pno in range(1, doc.page_count):
        page = doc[pno]
        h = page.rect.height
        rows: dict[float, list[tuple[float, str]]] = {}
        for w in page.get_text("words"):
            x0, _y0, _x1, y1, t = w[:5]
            if _y0 < 45 or y1 > h - 35:
                continue
            k = next((k for k in rows if abs(k - y1) <= 3), y1)
            rows.setdefault(k, []).append((x0, t))
        for k in sorted(rows):
            acc: list[str] = []
            x_first = 0.0
            for x, t in sorted(rows[k]):
                parts = re.findall(r"\(\w{1,4}\)|\d{1,2}(?=\(|$)|.+", t)
                stop = False
                for tt in parts:
                    if _NUM.match(tt) and not acc and x < xnum:
                        acc.append(tt)
                        x_first = x
                    elif _PART.match(tt) and x < xpart:
                        acc.append(tt)
                        x_first = x_first or x
                    else:
                        stop = True
                        break
                if stop:
                    break
            if acc:
                lab = "".join(acc)
                out.append((pno + 1, lab, k, x_first) if with_pos else (pno + 1, lab))
    return out


def leaves_of(scheme: MarkScheme) -> list[str]:
    return [q.id for q in scheme.all_questions_flat() if not q.parts and q.marks > 0]


def attempt(
    labs: Sequence[tuple[int, str]], scheme: MarkScheme, leaves: list[str]
) -> tuple[bool, int, dict[str, int], Any]:
    """Bind the printed labels as if they were a read; a leaf's page is where its label sits."""
    items: list[Any] = []
    for i, (pg, t) in enumerate(labs):
        items += [
            SeenLabel(page=pg, text=t, kind="printed"),
            SeenWriting(page=pg, answer=f"w{i}", confidence=1.0),
        ]
    b = bind_stream(items, scheme)
    pages = {leaf.question_id: leaf.writings[0].page for leaf in b.leaves if leaf.writings}
    hit = [q for q in leaves if q in pages]
    order = [pages[q] for q in hit]
    ok = len(hit) == len(leaves) and order == sorted(order) and not b.unplaced_labels
    return ok, len(hit), pages, b


def map_one(path: str) -> dict[str, Any]:
    """The published mapper (``yield3``): bold labels, then two position settings; keep exact maps."""
    p = Path(path)
    rec: dict[str, Any] = {
        "p": p.stem,
        "shape": p.stem[:4] + "/" + p.stem.split("_")[-1][0],
        "path": str(p),
    }
    ms = SCHEMES / (p.stem.replace("_qp_", "_ms_") + ".json")
    if not ms.exists():
        return {**rec, "st": "no_scheme"}
    scheme = MarkScheme.model_validate_json(ms.read_text())
    doc = fitz.open(p)
    leaves = leaves_of(scheme)
    best = -1
    for name, labs in (
        ("bold", bold_labels(doc)),
        ("pos", pos_labels(doc, 56, 100)),
        ("pos2", pos_labels(doc, *POS_ARGS)),
    ):
        ok, hit, pages, _b = attempt([(a, b) for a, b, *_ in labs], scheme, leaves)
        if ok:
            return {
                **rec,
                "st": "exact",
                "how": name,
                "n": len(leaves),
                "hit": hit,
                "pages": pages,
                "total": doc.page_count,
            }
        best = max(best, hit)
    return {**rec, "st": "partial", "n": len(leaves), "hit": best, "total": doc.page_count}


def build_all_maps(qp_root: Path = QP_ROOT, workers: int = 8) -> list[dict[str, Any]]:
    paths = sorted(str(p) for p in qp_root.glob("*_qp_*.pdf"))
    if not paths:
        raise FileNotFoundError(
            f"no *_qp_*.pdf under {qp_root}: the repository commits no question papers, "
            "so set MPS_QP_ROOT to a folder that has them"
        )
    with ProcessPoolExecutor(workers) as ex:
        return list(ex.map(map_one, paths))


def is_mcq(scheme: MarkScheme) -> bool:
    return bool(all_multiple_choice(scheme))


# --------------------------------------------------------------------------- the script under test

RawItem = tuple[Any, ...]  # ("L", page, text, kind) or ("W", page, answer, working, placed_by)


def load_proto(path: Path) -> list[RawItem]:
    """The prototype's loader: text labels and answers only, confidence fixed at 0.9."""
    d = json.loads(path.read_text())
    out: list[RawItem] = []
    for x in d["items"]:
        if x["type"] == "label" and (x.get("text") or "").strip():
            out.append(("L", x["page"], x["text"], x.get("kind") or "printed"))
        elif x["type"] == "answer":
            pb = x.get("placed_by") or "position"
            out.append(
                (
                    "W",
                    x["page"],
                    x.get("answer") or x.get("text") or "",
                    x.get("working_out"),
                    pb if pb in ("position", "arrow", "uncertain") else "uncertain",
                )
            )
    return out


def load_production(path: Path, page_count: int) -> list[RawItem]:
    """The production parser (``parse_stream_items``): what the gate sees of the stored reply."""
    d = json.loads(path.read_text())
    sr = parse_stream_items(d["items"], page_count=page_count)
    out: list[RawItem] = []
    for it in sr.items:
        if isinstance(it, SeenLabel):
            out.append(("L", it.page, it.text, it.kind))
        else:
            out.append(("W", it.page, it.answer, it.working_out, it.placed_by))
    return out


class _T(str):
    """A label text that remembers the scan page it was read on (R3 reads it back from the binder)."""

    page: int | None = None


@dataclass
class Script:
    key: str
    scheme: MarkScheme
    leaves: list[str]
    page_of: dict[str, int]  # leaf -> printed page it starts on
    total: int  # printed pages in the question paper
    n: int  # pages in the scan
    printed: Callable[[int], int]  # scan page index -> printed page number
    reads: dict[str, list[RawItem]]
    map_source: str = "question paper"
    bearing: set[int] = field(default_factory=set)
    first: dict[int, str] = field(default_factory=dict)
    full: dict[str, dict[str, list[tuple[Any, Any]]]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.bearing = set(self.page_of.values())
        for q in self.leaves:
            self.first.setdefault(self.page_of[q], q)
        for r in self.reads:
            it, n = self.items_for(
                r, (), {p: self.printed(p) for p in range(self.n)}, (), False, tag=False
            )
            b = bind_stream(it, self.scheme)
            self.full[r] = {
                leaf.question_id: [(w.answer, w.working_out) for w in leaf.writings]
                for leaf in b.leaves
            }

    # ---- stream plumbing (as the prototype)
    def context(self, printed: int) -> str | None:
        """Labels open at the top of this printed page: the path above its first leaf's own label."""
        q = self.first.get(printed)
        if q is None:
            return None
        i = self.leaves.index(q)
        if i == 0:
            return None
        num = re.match(r"\d+", q).group()  # type: ignore[union-attr]
        prev = self.leaves[i - 1]
        if re.match(r"\d+", prev).group() != num:  # type: ignore[union-attr]
            return None
        m = re.match(r"(\d+)([a-z])?(?:_(\w+))?$", q)
        pm = re.match(r"(\d+)([a-z])?(?:_(\w+))?$", prev)
        if m and pm and m.group(3) and pm.group(2) == m.group(2):
            return f"{num}({m.group(2)})"
        return num

    def prune(self, keep: set[str]) -> MarkScheme:
        s = self.scheme
        d = s.model_dump()

        def go(qs: list[dict[str, Any]]) -> list[dict[str, Any]]:
            out = []
            for q in qs:
                if q["parts"]:
                    q["parts"] = go(q["parts"])
                    if q["parts"]:
                        out.append(q)
                elif q["id"] in keep or q["marks"] <= 0:
                    out.append(q)
            return out

        d["questions"] = go(d["questions"])
        return MarkScheme.model_construct(
            **{
                **s.__dict__,
                "questions": [type(s.questions[0]).model_validate(q) for q in d["questions"]],
            }
        )

    def _label(self, page: int, it: RawItem, *, tag: bool) -> SeenLabel:
        if not tag:
            return SeenLabel(page=page, text=it[2], kind=it[3])
        t = _T(it[2])
        t.page = page
        return SeenLabel.model_construct(page=page, text=t, kind=it[3], box=None)

    def items_for(
        self,
        run: str,
        drop: Iterable[int],
        ident: dict[int, int],
        lab: Iterable[int] = (),
        ctx: bool = True,
        *,
        tag: bool = False,
    ) -> tuple[list[Any], int]:
        """Items of ``run`` with the ``drop`` scan pages deleted; ``ident``: scan page -> claimed printed page."""
        drop = set(drop)
        lab = set(lab)
        kept = [p for p in range(self.n) if p not in drop]
        new = {p: i for i, p in enumerate(kept)}
        out: list[Any] = []
        entered: set[int] = set()
        bearing_pages = set(self.page_of.values())
        for it in self.reads[run]:
            if it[1] not in new:
                continue
            s = it[1]
            if s not in entered:
                entered.add(s)
                k = kept.index(s)
                before = ident[kept[k - 1]] if k else 0
                lost_between = [p for p in range(before + 1, ident[s]) if p in bearing_pages]
                if ctx and lost_between:
                    c = self.context(ident[s])
                    if c:
                        out.append(SeenLabel(page=new[s], text=c, kind="printed"))
            if it[0] == "L":
                if s not in lab:
                    out.append(self._label(new[s], it, tag=tag))
            else:
                out.append(
                    SeenWriting(
                        page=new[s],
                        answer=it[2],
                        working_out=it[3],
                        confidence=0.9,
                        placed_by=it[4],
                    )
                )
        return out, len(kept)

    def read(self, items: list[Any], n: int, scheme: MarkScheme) -> tuple[_Read, Any]:
        b = bind_stream(items, scheme)
        r = _Read(
            bound=to_bound_read(b, page_count=n, drops={}),
            writings={leaf.question_id: list(leaf.writings) for leaf in b.leaves},
            doubts={},
            stream=b,
        )
        return r, b

    def wrong(self, b: Any, run: str) -> list[str]:
        return [
            leaf.question_id
            for leaf in b.leaves
            if leaf.writings
            and any(
                (w.answer, w.working_out) not in self.full[run].get(leaf.question_id, [])
                for w in leaf.writings
            )
        ]


def verdict(ra: _Read, rb: _Read, scheme: MarkScheme) -> tuple[str, _Read | None, list[str]]:
    """The gate's decision as ``run_binding`` takes it from two reads (no stub path here)."""
    ca = _label_checks(ra.bound, scheme, TH, _skipped(ra, rb, scheme))
    cb = _label_checks(rb.bound, scheme, TH, _skipped(rb, ra, scheme))
    one = ExtractedAnswers(paper_id="", source_scan="", answers=ra.bound.answers)
    two = ExtractedAnswers(paper_id="", source_scan="", answers=rb.bound.answers)
    g9 = check_second_read(
        one,
        two,
        scheme,
        TH,
        first_unaligned=ra.bound.unaligned_ids,
        second_unaligned=rb.bound.unaligned_ids,
    )

    def pf(cs: Sequence[Any]) -> list[str]:
        return [c.id for c in cs if not c.passed and c.scope == "paper"]

    if pf([g9]):
        return "hold", None, ["G9"]
    if not pf(ca):
        return "pass", ra, []
    if not pf(cb):
        return "pass", rb, []
    return "hold", None, pf(ca)


# --------------------------------------------------------------------------- the rules


def label_anchors(
    sc: Script, run: str, drop: Iterable[int], lab: Iterable[int]
) -> dict[int, int] | None:
    """Pass 1 of R3: bind one read against the full scheme; each aligned label names a printed page."""
    drop = set(drop)
    it, n = sc.items_for(
        run, drop, {p: sc.printed(p) for p in range(sc.n) if p not in drop}, lab, False, tag=True
    )
    b = bind_stream(it, sc.scheme)
    a: dict[int, int] = {}
    for leaf in b.leaves:
        pg = getattr(leaf.label_seen, "page", None)
        if pg is None:
            continue
        if a.setdefault(pg, sc.page_of[leaf.question_id]) != sc.page_of[leaf.question_id]:
            return None
    ks = sorted(a)
    if any(a[y] - a[x] < y - x for x, y in itertools.pairwise(ks)):
        return None
    if ks and (a[ks[0]] - 1 < ks[0] or sc.total - a[ks[-1]] < n - 1 - ks[-1]):
        return None
    return a


def consistent(sc: Script, a: dict[int, int], n: int) -> bool:
    ks = sorted(a)
    if any(a[y] - a[x] < y - x for x, y in itertools.pairwise(ks)):
        return False
    return not (ks and (a[ks[0]] - 1 < ks[0] or sc.total - a[ks[-1]] < n - 1 - ks[-1]))


def solve(sc: Script, a: dict[int, int], n: int) -> tuple[set[int], dict[int, int]]:
    """Known index -> printed; returns (printed pages proven absent, full identity where forced)."""
    gone: set[int] = set()
    full = dict(a)
    pts = [(-1, 0), *sorted(a.items()), (n, sc.total + 1)]
    for (s1, p1), (s2, p2) in itertools.pairwise(pts):
        free = s2 - s1 - 1
        pr = list(range(p1 + 1, p2))
        if free == 0:
            gone.update(pr)
        elif free == len(pr):
            for k in range(free):
                full[s1 + 1 + k] = pr[k]
    return gone, full


@dataclass
class Outcome:
    verdict: str  # pass | hold
    wrong: list[
        str
    ]  # leaves on a released read whose text differs from the same read's full binding
    present_dropped: list[str]  # leaves on a present page that the pruned scheme left out
    why: list[str]
    edge_unbound: int = 0  # answered leaves R4 sent to review
    answered: int = 0
    abstained_pages: int = 0
    chosen: str = ""  # which read the answers go on from
    answer_ids: tuple[str, ...] = ()

    @property
    def released(self) -> bool:
        return self.verdict == "pass"

    @property
    def false_release(self) -> bool:
        return self.released and bool(self.wrong or self.present_dropped)


def hold(why: str) -> Outcome:
    return Outcome("hold", [], [], [why])


def run_rule(
    sc: Script,
    i: str,
    j: str,
    drop: Iterable[int],
    lab: Iterable[int],
    a: dict[int, int] | None,
    *,
    r7: bool,
) -> Outcome:
    """The recommended rule on two reads: prune what is proven absent, rebind, gate unchanged (R2-R5)."""
    drop = set(drop)
    lab = set(lab)
    kept = [p for p in range(sc.n) if p not in drop]
    n = len(kept)
    if a is None or not consistent(sc, a, n):
        return hold("identity")
    gone, full = solve(sc, a, n)
    bearing = sc.bearing
    sch = (
        sc.prune({q for q in sc.leaves if sc.page_of[q] not in gone})
        if gone & bearing
        else sc.scheme
    )
    if not sch.questions:
        return hold("empty")
    ident = {kept[k]: full[k] for k in full}

    def mk(run: str) -> list[Any]:
        new = {p: k for k, p in enumerate(kept)}
        out: list[Any] = []
        seen: set[int] = set()
        for it in sc.reads[run]:
            if it[1] not in new:
                continue
            s = it[1]
            if s not in seen:
                seen.add(s)
                p = ident.get(s)
                if p and p - 1 >= 1:
                    q = p - 1
                    while q in gone and q not in bearing:
                        q -= 1
                    if q in gone and (c := sc.context(p)):
                        out.append(SeenLabel(page=new[s], text=c, kind="printed"))
            if it[0] == "L":
                if s not in lab:
                    out.append(sc._label(new[s], it, tag=True))
            else:
                out.append(
                    SeenWriting(
                        page=new[s],
                        answer=it[2],
                        working_out=it[3],
                        confidence=0.9,
                        placed_by=it[4],
                    )
                )
        return out

    (ra, ba), (rb, bb) = sc.read(mk(i), n, sch), sc.read(mk(j), n, sch)
    v, r, why = verdict(ra, rb, sch)
    b, run = (bb, j) if r is rb else (ba, i)
    # R7: a page bordering a missing question page must show one of its own questions, at its own page, in BOTH reads.
    if r7 and v == "pass" and gone & bearing:
        for k, p in full.items():
            if p not in bearing:
                continue
            near = False
            for st in (-1, 1):
                q = p + st
                while q in gone and q not in bearing:
                    q += st
                near |= q in gone and q in bearing
            if near and not all(
                any(
                    sc.page_of[leaf.question_id] == p
                    and getattr(leaf.label_seen, "page", None) == k
                    for leaf in bx.leaves
                )
                for bx in (ba, bb)
            ):
                return hold("edge")
    # R4: writing that cannot be tied to the leaf's own page goes to review, unbound.
    w = sc.wrong(b, run)
    un = set(b.unaligned_ids)
    wr = {leaf.question_id for leaf in b.leaves if leaf.writings}
    edge: set[str] = set()
    for x, q in enumerate(sc.leaves):
        if (
            sc.page_of[q] in gone
            and x
            and sc.page_of[sc.leaves[x - 1]] not in gone
            and sc.leaves[x - 1] in un
        ):
            y = x - 1
            while y >= 0 and (
                sc.leaves[y] in un or sc.leaves[y] not in wr or sc.page_of[sc.leaves[y]] in gone
            ):
                y -= 1
            if y >= 0:
                edge.add(sc.leaves[y])
    for leaf in b.leaves:
        if not leaf.writings:
            continue
        home = sc.page_of[leaf.question_id]
        for w_ in leaf.writings:
            pp = full.get(w_.page)
            if not gone & bearing:
                continue
            if (
                pp is None
                or (
                    pp != home
                    and (
                        w_.placed_by != "position"
                        or any(
                            g in gone and g in bearing
                            for g in range(min(pp, home) + 1, max(pp, home))
                        )
                    )
                )
                or (pp != home and pp not in bearing)
                or w_.placed_by == "arrow"
            ):
                edge.add(leaf.question_id)
    if not RULES["r4"]:
        edge = set()
    answered = sum(bool(leaf.writings) for leaf in b.leaves)
    un |= edge
    present_dropped = [
        q
        for q in sc.leaves
        if sc.page_of[q] in gone and any(sc.printed(k) == sc.page_of[q] for k in kept)
    ]
    return Outcome(
        v,
        [x for x in w if x not in un],
        present_dropped,
        why,
        len(edge),
        answered,
        chosen="second" if r is rb else "first" if r is ra else "",
        answer_ids=tuple(sorted(a_.question_id for a_ in (r.bound.answers if r else ()))),
    )


def run_today(sc: Script, i: str, j: str, drop: Iterable[int], lab: Iterable[int]) -> Outcome:
    """The gate as it is: the full scheme, pages deleted, nothing else changed."""
    drop = set(drop)
    kept = [p for p in range(sc.n) if p not in drop]
    ident = {p: sc.printed(p) for p in kept}
    ia, n = sc.items_for(i, drop, ident, lab, False)
    ja, _ = sc.items_for(j, drop, ident, lab, False)
    (ra, ba), (rb, bb) = sc.read(ia, n, sc.scheme), sc.read(ja, n, sc.scheme)
    v, r, why = verdict(ra, rb, sc.scheme)
    b, run = (bb, j) if r is rb else (ba, i)
    return Outcome(v, sc.wrong(b, run), [], why)


def trial(
    sc: Script,
    i: str,
    j: str,
    drop: tuple[int, ...],
    lab: tuple[int, ...],
    mode: str,
    r7: bool,
    rng: random.Random,
    **kw: Any,
) -> Outcome:
    """One trial: one deleted-page set, one ordered pair of reads, one page-number fault mode."""
    kept = [p for p in range(sc.n) if p not in drop]
    n = len(kept)
    truth = {k: sc.printed(p) for k, p in enumerate(kept)}
    if mode == "today":
        return run_today(sc, i, j, drop, lab)
    if mode == "num+x":  # page numbers all correct, R3 cross-check against both reads
        for r_ in (i, j):
            a = label_anchors(sc, r_, drop, lab)
            if a is None or any(truth[q] != a[q] for q in a):
                return hold("cross")
        return run_rule(sc, i, j, drop, lab, truth, r7=r7)
    if mode in ("bad1+x", "badrun+x"):  # a wrong number, then R3 as the prototype ran it
        if mode == "bad1+x":
            k = rng.randrange(n)
            t = dict(truth)
            t[k] = max(1, min(sc.total, t[k] + rng.choice([-2, -1, 1, 2])))
        else:
            k = rng.randrange(1, n)
            d = rng.choice([-1, 1])
            t = {x: (v + d if x >= k else v) for x, v in truth.items()}
            if max(t.values()) > sc.total:
                return hold("identity")
        for r_ in (i, j):
            a = label_anchors(sc, r_, drop, lab)
            if a and any(t[q] != a[q] for q in a):
                return hold("cross")
        return run_rule(sc, i, j, drop, lab, t, r7=r7)
    if mode == "r1":
        return trial_r1(sc, i, j, drop, lab, truth, r7, rng, **kw)
    raise ValueError(mode)


def trial_r1(
    sc: Script,
    i: str,
    j: str,
    drop: tuple[int, ...],
    lab: tuple[int, ...],
    truth: dict[int, int],
    r7: bool,
    rng: random.Random,
    *,
    p_err: float,
    p_abs: float,
    rho: float,
    floor: float = 0.8,
) -> Outcome:
    """R1 under injected page-number faults: two passes, a page is KNOWN only if both agree.

    Each pass, on each page, abstains with ``p_abs``, reads a wrong number with ``p_err``
    (truth +-1 or +-2), else reads the truth. With probability ``rho`` the second pass
    repeats the first pass's output on that page (a correlated error); otherwise it draws
    independently. The agreed numbers then go through the rest of the rule unchanged,
    including the R3 cross-check (strict: labels that cannot be anchored hold) and the
    80% coverage floor.
    """
    n = len(truth)

    def draw(k: int) -> int | None:
        u = rng.random()
        if u < p_abs:
            return None
        if u < p_abs + p_err:
            while True:
                v = truth[k] + rng.choice([-2, -1, 1, 2])
                if 1 <= v <= sc.total:
                    return v
        return truth[k]

    p1 = {k: draw(k) for k in truth}
    p2 = {k: (p1[k] if rng.random() < rho else draw(k)) for k in truth}
    known: dict[int, int] = {}
    for k in truth:
        v1 = p1[k]
        if v1 is not None and v1 == p2[k]:
            known[k] = v1
    abstained = n - len(known)
    out = _r1_rest(sc, i, j, drop, lab, known, truth, n, floor, r7)
    out.abstained_pages = abstained
    return out


def _r1_rest(
    sc: Script,
    i: str,
    j: str,
    drop: tuple[int, ...],
    lab: tuple[int, ...],
    known: dict[int, int],
    truth: dict[int, int],
    n: int,
    floor: float,
    r7: bool,
) -> Outcome:
    if len(known) < floor * n:
        return hold("unknown(coverage)")
    if not consistent(sc, {k: v for k, v in known.items() if v is not None}, n):
        return hold("unknown(order)")
    for r_ in (i, j):
        a = label_anchors(sc, r_, drop, lab)
        if a is None or any(known[q] != a[q] for q in a if q in known):
            return hold("cross")
    return run_rule(sc, i, j, drop, lab, known, r7=r7)


# --------------------------------------------------------------------------- families and cells

SCRIPTS: dict[str, Script] = {}


@dataclass(frozen=True)
class Cell:
    script: str
    name: str
    drops: tuple[tuple[int, ...], ...]
    mode: str
    lost: int
    r7: bool
    pairs: tuple[tuple[str, str], ...]
    draws: int = 1
    r4: bool = True
    params: tuple[tuple[str, float], ...] = ()


def lost_labels(sc: Script, d: tuple[int, ...], k: int) -> tuple[int, ...]:
    """Scan pages whose labels vanish from both reads (k present pages that carry questions)."""
    if not k:
        return ()
    cand = [p for p in range(sc.n) if sc.printed(p) in sc.bearing and p not in d]
    z = (sum(d) * 5) % max(1, len(cand) - k)
    return tuple(cand[z : z + k])


def _seed(*parts: Any) -> int:
    return int(hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:12], 16)


def run_cell(cell: Cell) -> dict[str, Any]:
    sc = SCRIPTS[cell.script]
    RULES["r4"] = cell.r4
    c: collections.Counter[str] = collections.Counter()
    whys: collections.Counter[str] = collections.Counter()
    ex: list[Any] = []
    stat = collections.Counter()
    false_placements: set[tuple[int, ...]] = set()
    for x, d in enumerate(cell.drops):
        lab = lost_labels(sc, d, cell.lost)
        for i, j in cell.pairs:
            for draw in range(cell.draws):
                rng = random.Random(_seed(SEED, cell.script, cell.name, cell.mode, x, i, j, draw))
                o = trial(sc, i, j, d, lab, cell.mode, cell.r7, rng, **dict(cell.params))
                c["n"] += 1
                c["pass" if o.released else "hold"] += 1
                if o.released:
                    stat["answered"] += o.answered
                    stat["edge"] += o.edge_unbound
                    if o.wrong:
                        c["wrong_text"] += 1
                    if o.present_dropped:
                        c["present_dropped"] += 1
                    if o.false_release:
                        c["false_release"] += 1
                        false_placements.add(d)
                        ex.append((d, i[:6], j[:6], o.wrong[:2], o.present_dropped[:2]))
                else:
                    whys[str(o.why[0]) if o.why else "?"] += 1
                c["abstained_pages"] += o.abstained_pages
    return {
        "script": cell.script,
        "name": cell.name,
        "mode": cell.mode,
        "lost": cell.lost,
        "r7": cell.r7,
        "r4": cell.r4,
        "params": dict(cell.params),
        "placements": len(set(cell.drops)),
        "false_placements": len(false_placements),
        "pairs": len(cell.pairs),
        "counts": dict(c),
        "holds": dict(whys),
        "answered_on_released": stat["answered"],
        "r4_to_review": stat["edge"],
        "examples": ex[:3],
    }


def fmt_cell(r: dict[str, Any]) -> str:
    c = r["counts"]
    n = c["n"]
    rel = c.get("pass", 0)
    fr = c.get("false_release", 0)
    pl = r["placements"]
    ub_t = upper_bound(fr, n)
    fp = r.get("false_placements")
    placement_bound = (
        f"<= {upper_bound(fp, pl):.1%} ({fp}/{pl} placements)"
        if fp is not None
        else "unavailable (placement events not recorded)"
    )
    lo, hi = wilson(rel, n)
    per = r["r4_to_review"] / rel if rel else float("nan")
    p = ",".join(f"{k}={v}" for k, v in r["params"].items())
    return (
        f"| {r['script']} | {r['name']} | {r['mode']}{(' ' + p) if p else ''} | lost={r['lost']} | R4={'on' if r['r4'] else 'OFF'} R7={'on' if r['r7'] else 'off'} "
        f"| {n} | {rel} ({rel / n:.1%}; W {lo:.1%}-{hi:.1%}) | {n - rel} {dict(r['holds'])} "
        f"| {c.get('wrong_text', 0)} | {c.get('present_dropped', 0)} | {fr} "
        f"| <= {ub_t:.2%} (n={n}); {placement_bound} | {per:.2f} | {c.get('abstained_pages', 0)} |"
    )


HEADER = (
    "| script | rows | mode | labels | R4/R7 | n trials | released (rate; Wilson) | held (by gate) | wrong text | "
    "present leaf dropped | false release | one-sided 95% bound on false release | R4 to review per released paper | pages abstained |\n"
    "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"
)


def run_cells(cells: list[Cell], workers: int = 12) -> list[dict[str, Any]]:
    with ProcessPoolExecutor(workers) as ex:
        return list(ex.map(run_cell, cells))


def drop_sets(n: int, seed: int = SEED) -> dict[str, list[tuple[int, ...]]]:
    """The design's families: contiguous runs, 3 and 5 scattered. Page 0 (cover) is never deleted."""
    random.seed(seed)
    d: dict[str, list[tuple[int, ...]]] = {
        f"run of {k}": [tuple(range(s, s + k)) for s in range(1, n - k + 1)]
        for k in (1, 2, 3, 4, 6, 8)
        if n - k >= 1
    }
    out: dict[str, list[tuple[int, ...]]] = {"none missing": [()], **d}
    out["3 scattered"] = [tuple(sorted(random.sample(range(1, n), 3))) for _ in range(30)]
    out["5 scattered"] = [tuple(sorted(random.sample(range(1, n), 5))) for _ in range(30)]
    return out


# --------------------------------------------------------------------------- loading scripts


def load_w24_41(loader: str = "proto") -> Script:
    scheme = MarkScheme.model_validate_json((SCHEMES / "0625_w24_ms_41.json").read_text())
    leaves = leaves_of(scheme)
    doc = fitz.open(QP_ROOT / "0625_w24_qp_41.pdf")
    _ok, _hit, pages, _b = attempt(
        [(a, b) for a, b, *_ in pos_labels(doc, *POS_ARGS)], scheme, leaves
    )
    page_of = {**pages, **HAND_FILLED}
    if any(q not in page_of for q in leaves):
        raise RuntimeError("0625/41 map incomplete after the hand fills")
    n = 19
    reads = {}
    for i in range(1, 6):
        p = FIXTURES / f"A_run{i}.json"
        reads[f"A_run{i}"] = load_proto(p) if loader == "proto" else load_production(p, n)
    return Script("0625_w24_41", scheme, leaves, page_of, 20, n, W24_41_PRINT, reads)


# --------------------------------------------------------------------------- M0


def families_for(
    sc: Script,
    r7: bool,
    mode: str,
    fams: Iterable[str] | None = None,
    lost: int = 0,
    draws: int = 1,
    params: tuple[tuple[str, float], ...] = (),
    pairs: tuple[tuple[str, str], ...] | None = None,
    r4: bool = True,
) -> list[Cell]:
    ds = drop_sets(sc.n)
    pr = pairs if pairs is not None else tuple(itertools.permutations(sc.reads, 2))
    names = list(fams) if fams is not None else list(ds)
    return [
        Cell(sc.key, k, tuple(ds[k]), mode, lost, r7, pr, draws, r4, params)
        for k in names
        if k in ds
    ]


def cmd_table(args: argparse.Namespace) -> list[dict[str, Any]]:
    sc = SCRIPTS[args.script]
    cells: list[Cell] = []
    cells += families_for(sc, False, "today")
    cells += families_for(sc, False, "num+x")
    cells += families_for(sc, True, "num+x")
    for lost in (1, 3):
        for r7 in (False, True):
            cells += families_for(sc, r7, "num+x", ("none missing", "run of 1", "run of 3"), lost)
    return run_cells(cells, args.workers)


# --------------------------------------------------------------------------- M0 missing cells


def cmd_cells(args: argparse.Namespace) -> list[dict[str, Any]]:
    sc = SCRIPTS[args.script]
    cells: list[Cell] = []
    fam = ("run of 1", "run of 2", "run of 3", "3 scattered")
    # R4 on, one present page of labels lost (R7 off and on)
    for r7 in (False, True):
        cells += families_for(
            sc, r7, "num+x", ("none missing", "run of 1", "run of 2", "run of 3", "3 scattered"), 1
        )
    # R4 off (the rule as it stood before R4), to check the design's "1 to 4% wrong text" claim
    for lost in (0, 1):
        cells += families_for(
            sc,
            False,
            "num+x",
            ("run of 1", "run of 2", "run of 3", "run of 4", "3 scattered", "5 scattered"),
            lost,
            r4=False,
        )
    # Wrong page numbers as the prototype injected them, R7 off and on
    for r7 in (False, True):
        for mode in ("bad1+x", "badrun+x"):
            cells += families_for(sc, r7, mode, fam, 0, args.draws)
    # R1: two-pass agreement, independent and correlated errors, R7 off and on
    for r7 in (False, True):
        for p_abs in (0.0, 0.1):
            for rho in (0.0, 0.5, 1.0):
                for p_err in (0.05, 0.10):
                    cells += families_for(
                        sc,
                        r7,
                        "r1",
                        ("none missing", "run of 1", "run of 2", "run of 3", "3 scattered"),
                        0,
                        args.draws,
                        (("p_err", p_err), ("p_abs", p_abs), ("rho", rho)),
                    )
    if args.chunk:
        k, n_chunks = (int(x) for x in args.chunk.split("/"))
        cells = cells[k::n_chunks]
    return run_cells(cells, args.workers)


def exhaustive_single(sc: Script, r7: bool, strict: bool) -> dict[str, Any]:
    """Every run of 2 deleted, every kept page's number off by 1 or 2 either way, reads 1 and 2 only."""
    first, second = list(sc.reads)[:2]
    c: collections.Counter[str] = collections.Counter()
    for d in [tuple(range(s, s + 2)) for s in range(1, sc.n - 1)]:
        kept = [p for p in range(sc.n) if p not in d]
        truth = {k: sc.printed(p) for k, p in enumerate(kept)}
        for k in range(len(kept)):
            for delta in (-2, -1, 1, 2):
                t = dict(truth)
                t[k] = max(1, min(sc.total, t[k] + delta))
                if t[k] == truth[k]:
                    continue
                c["n"] += 1
                held = False
                for r_ in (first, second):
                    a = label_anchors(sc, r_, d, ())
                    if (a is None and strict) or (a and any(t[q] != a[q] for q in a)):
                        held = True
                if held:
                    c["cross_hold"] += 1
                    continue
                o = run_rule(sc, first, second, d, (), t, r7=r7)
                if o.released:
                    c["released"] += 1
                    if o.false_release:
                        c["false_release"] += 1
                else:
                    c["rule_hold"] += 1
    return dict(c)


# --------------------------------------------------------------------------- M1 / M2


def full_stream_files(cache_root: Path) -> list[Path]:
    """Cached replies that are whole-script binder reads: an ``items`` list over 8 or more pages."""
    res = subprocess.run(
        ["grep", "-rlE", "placed_by", str(cache_root)], capture_output=True, text=True, check=False
    )
    out = []
    for f in sorted(res.stdout.split()):
        try:
            d = json.loads(Path(f).read_text())
        except (OSError, ValueError):
            continue
        it = d.get("items") if isinstance(d, dict) else None
        if not isinstance(it, list) or not it or not isinstance(it[0], dict) or "type" not in it[0]:
            continue
        if (
            len({x.get("page") for x in it if isinstance(x, dict) and x.get("page") is not None})
            >= 8
        ):
            out.append(Path(f))
    return out


def reference_scripts() -> dict[str, dict[str, Any]]:
    man = json.loads((REFERENCE / "manifest.json").read_text())
    return {s["key"]: s for s in man["scripts"]}


def classify_reads(cache_root: Path = CACHE_ROOT) -> dict[str, dict[str, Any]]:
    """Every distinct cached whole-script read, assigned to the reference script it aligns best with."""
    refs = reference_scripts()
    schemes = {
        k: MarkScheme.model_validate_json(Path(r["scheme_path"]).read_text())
        for k, r in refs.items()
    }
    scans = {
        k: fitz.open(r["scan_path"]).page_count if Path(r["scan_path"]).exists() else None
        for k, r in refs.items()
    }
    seen: dict[str, dict[str, Any]] = {}
    for f in full_stream_files(cache_root):
        d = json.loads(f.read_text())
        h = hashlib.sha256(json.dumps(d["items"], sort_keys=True).encode()).hexdigest()
        if h in seen:
            seen[h]["files"].append(str(f.relative_to(cache_root)))
            continue
        best: tuple[str, int, int] | None = None
        for k, sch in schemes.items():
            n_pages = (
                scans[k] or max(x.get("page", 0) for x in d["items"] if isinstance(x, dict)) + 1
            )
            b = bind_stream(parse_stream_items(d["items"], page_count=n_pages).items, sch)
            aligned = sum(1 for leaf in b.leaves if getattr(leaf, "label_seen", None) is not None)
            if best is None or aligned > best[1]:
                best = (k, aligned, len(leaves_of(sch)))
        assert best is not None
        pages = sorted(
            {x["page"] for x in d["items"] if isinstance(x, dict) and x.get("page") is not None}
        )
        seen[h] = {
            "hash": h,
            "script": best[0],
            "aligned": best[1],
            "leaves": best[2],
            "first_page": pages[0],
            "last_page": pages[-1],
            "path": str(f),
            "files": [str(f.relative_to(cache_root))],
        }
    return seen


def decide_current(
    ra: _Read | None, rb: _Read | None, scheme: MarkScheme, *, single: bool
) -> tuple[Any, ...]:
    """The decision ``run_binding`` takes from the reads, as a tuple.

    A hand port of the block of ``orchestrate.run_binding`` from ``stubbed = ...`` to
    ``if stubbed: decided, retried = ...``; ``test_missing_pages_sweep_drift`` pins that block.
    """
    assert ra is not None
    stubbed = _label_coverage_read(ra) < _MIN_READ_LABEL_COVERAGE or (
        rb is not None and _label_coverage_read(rb) < _MIN_READ_LABEL_COVERAGE
    )
    second = None if single else rb
    if stubbed and second is not None:
        assert rb is not None
        if _label_coverage_read(ra) < _MIN_READ_LABEL_COVERAGE and not (
            _label_coverage_read(rb) < _MIN_READ_LABEL_COVERAGE
        ):
            ra = rb
        second = None
    first = ra.bound
    skipped = _skipped(ra, second, scheme)
    first_checks = _label_checks(first, scheme, TH, skipped)

    def failed(cs: Sequence[Any]) -> list[str]:
        return [c.id for c in cs if not c.passed and c.scope == "paper"]

    compared: list[Any] = []
    second_checks = None
    if second is not None:
        s_skipped = _skipped(second, ra, scheme)
        second_checks = _label_checks(second.bound, scheme, TH, s_skipped)
        compared = [
            check_second_read(
                ExtractedAnswers(paper_id="", source_scan="", answers=first.answers),
                ExtractedAnswers(paper_id="", source_scan="", answers=second.bound.answers),
                scheme,
                TH,
                first_unaligned=first.unaligned_ids,
                second_unaligned=second.bound.unaligned_ids,
            )
        ]
    chosen = "first"
    if failed(compared):
        decided = "hold"
    elif not failed(first_checks):
        decided = "pass"
    elif second is not None and second_checks is not None and not failed(second_checks):
        chosen, decided = "second", "pass"
    else:
        decided = "hold"
    if stubbed:
        decided = "hold"
    if decided != "pass":
        chosen = ""
    bound = second.bound if chosen == "second" and second is not None else first
    return (
        decided,
        chosen,
        tuple(sorted(a.question_id for a in bound.answers)) if decided == "pass" else (),
    )


def _label_coverage_read(r: _Read) -> float:
    return _label_coverage(r.stream)  # type: ignore[arg-type]


def rule_empty_absent(sc: Script, i: str, j: str) -> Outcome:
    """The rule path with no absent leaves and every page number known (what ``absent_leaves=frozenset()`` takes)."""
    kept = list(range(sc.n))
    truth = {k: sc.printed(p) for k, p in enumerate(kept)}
    return run_rule(sc, i, j, (), (), truth, r7=False)


def rule_decision(o: Outcome) -> tuple[Any, ...]:
    return (o.verdict, o.chosen if o.released else "", o.answer_ids if o.released else ())


def complete_reads(classified: dict[str, dict[str, Any]], key: str) -> list[dict[str, Any]]:
    """Distinct cached reads of one script in which every scoring leaf is aligned to a label."""
    return sorted(
        (v for v in classified.values() if v["script"] == key and v["aligned"] == v["leaves"]),
        key=lambda v: v["hash"],
    )


def derive_map(
    sc_scheme: MarkScheme, reads: list[list[RawItem]], n: int
) -> tuple[dict[str, int], float, list[str]]:
    """A map from the reads themselves, for a paper with no question PDF: scan page of a leaf's label + 1.

    Circular for the page-identity test (the identity under test is read off the same
    reads), so a script mapped this way is weaker evidence than one mapped from a paper.
    Returns the map, the share of (read, leaf) votes that agree with the winning page, and
    the leaves with no clear winner.
    """
    votes: dict[str, collections.Counter[int]] = collections.defaultdict(collections.Counter)
    for raw in reads:
        items = []
        for it in raw:
            if it[0] == "L":
                t = _T(it[2])
                t.page = it[1]
                items.append(SeenLabel.model_construct(page=it[1], text=t, kind=it[3], box=None))
            else:
                items.append(
                    SeenWriting(
                        page=it[1], answer=it[2], working_out=it[3], confidence=0.9, placed_by=it[4]
                    )
                )
        b = bind_stream(items, sc_scheme)
        for leaf in b.leaves:
            pg = getattr(leaf.label_seen, "page", None)
            if pg is not None:
                votes[leaf.question_id][pg] += 1
    page_of: dict[str, int] = {}
    agree = total = 0
    shaky: list[str] = []
    for q, c in votes.items():
        page, k = c.most_common(1)[0]
        page_of[q] = page + 1
        agree += k
        total += sum(c.values())
        if k < 0.9 * sum(c.values()):
            shaky.append(q)
    return page_of, (agree / total if total else float("nan")), shaky


def load_cached_script(
    key: str, classified: dict[str, dict[str, Any]], max_reads: int, loader: str = "production"
) -> tuple[Script | None, dict[str, Any]]:
    """A held-out script: its complete cached reads, scheme, and a page map. ``None`` when there is nothing to run."""
    refs = reference_scripts()
    ref = refs[key]
    info: dict[str, Any] = {
        "script": key,
        "scan": Path(ref["scan_path"]).name if key != "0625_w24_41" else "(withheld)",
    }
    reads_meta = complete_reads(classified, key)
    info["complete_reads"] = len(reads_meta)
    info["all_reads"] = sum(1 for v in classified.values() if v["script"] == key)
    if not reads_meta:
        return None, info
    scheme = MarkScheme.model_validate_json(Path(ref["scheme_path"]).read_text())
    leaves = leaves_of(scheme)
    scan = Path(ref["scan_path"])
    n = fitz.open(scan).page_count if scan.exists() else max(v["last_page"] for v in reads_meta) + 1
    chosen = reads_meta[:max_reads]
    raws = {
        v["hash"][:10]: (
            load_production(Path(v["path"]), n)
            if loader == "production"
            else load_proto_items(Path(v["path"]))
        )
        for v in chosen
    }
    qp = QP_ROOT / f"{key.split('_')[0]}_{key.split('_')[1]}_qp_{key.split('_')[2]}.pdf"
    info["reads_used"] = len(raws)
    if (
        qp.exists()
        and (SCHEMES / qp.name.replace("_qp_", "_ms_").replace(".pdf", ".json")).exists()
    ):
        m = map_one(str(qp))
        ref_leaves = set(leaves)
        if m["st"] == "exact" and set(m["pages"]) == ref_leaves:
            sc = Script(
                key,
                scheme,
                leaves,
                m["pages"],
                m["total"],
                n,
                lambda s: s + 1,
                raws,
                "question paper",
            )
            info.update(map_source="question paper", total=m["total"], scan_pages=n)
            return sc, info
        info["qp_map"] = (
            f"{m['st']}, leaves equal to reference scheme: {set(m.get('pages', {})) == ref_leaves}"
        )
    page_of, agree, shaky = derive_map(scheme, list(raws.values()), n)
    info.update(
        map_source="derived from the reads (circular)",
        vote_agreement=agree,
        shaky=shaky,
        scan_pages=n,
    )
    if shaky or any(q not in page_of for q in leaves):
        info["unusable"] = (
            f"no map: {len(shaky)} leaves with split votes, {sum(q not in page_of for q in leaves)} unmapped"
        )
        return None, info
    return Script(
        key, scheme, leaves, page_of, n, n, lambda s: s + 1, raws, "derived from the reads"
    ), info


def load_proto_items(path: Path) -> list[RawItem]:
    return load_proto(path)


def heldout_cells(sc: Script, max_pairs: int) -> list[Cell]:
    ids = sorted(sc.reads)
    pairs = tuple(itertools.permutations(ids, 2))
    pairs = tuple(
        random.Random(_seed(SEED, sc.key, "pairs")).sample(pairs, min(max_pairs, len(pairs)))
    )
    cells = families_for(sc, False, "today", pairs=pairs)
    cells += families_for(sc, False, "num+x", pairs=pairs)
    cells += families_for(sc, True, "num+x", pairs=pairs)
    for r7 in (False, True):
        cells += families_for(sc, r7, "num+x", ("run of 1", "run of 3"), 1, pairs=pairs)
        cells += families_for(sc, r7, "num+x", ("run of 1", "run of 3"), 3, pairs=pairs)
    return cells


def identity_check(sc: Script) -> dict[str, Any]:
    """Share of aligned leaves whose label page, read off a full-length read, is the map's page for the leaf."""
    ok = tot = 0
    for raw in sc.reads.values():
        it, _n = sc.items_for(
            next(k for k, v in sc.reads.items() if v is raw),
            (),
            {p: sc.printed(p) for p in range(sc.n)},
            (),
            False,
            tag=True,
        )
        b = bind_stream(it, sc.scheme)
        for leaf in b.leaves:
            pg = getattr(leaf.label_seen, "page", None)
            if pg is None:
                continue
            tot += 1
            ok += sc.printed(pg) == sc.page_of[leaf.question_id]
    return {"aligned_leaf_votes": tot, "page_agrees_with_map": ok}


def cmd_heldout(args: argparse.Namespace) -> list[dict[str, Any]]:
    classified = classify_reads()
    _write(
        args.out,
        "reads_classified",
        [
            {k: v for k, v in c.items() if k != "files"} | {"copies": len(c["files"])}
            for c in classified.values()
        ],
    )
    allrows: list[dict[str, Any]] = []
    infos = []
    for key in ("0625_s25_42", "0625_w24_42", "0625_w25_42", "0625_s23_22"):
        sc, info = load_cached_script(key, classified, args.max_reads)
        if sc is not None:
            SCRIPTS[key] = sc
            info["identity"] = identity_check(sc)
        infos.append(info)
        print(json.dumps(info, default=str))
        if sc is None:
            continue
        rows = run_cells(heldout_cells(sc, args.max_pairs), args.workers)
        allrows += rows
        print(HEADER)
        print("\n".join(fmt_cell(r) for r in rows))
    _write(args.out, "heldout_info", infos)
    _write(args.out, "heldout", allrows)
    return allrows


def regress_one(job: tuple[str, str, str]) -> dict[str, Any]:
    key, i, j = job
    sc = SCRIPTS[key]
    ident = {p: sc.printed(p) for p in range(sc.n)}
    ra, _ = sc.read(*sc.items_for(i, (), ident, (), False, tag=True), sc.scheme)
    rb, _ = sc.read(*sc.items_for(j, (), ident, (), False, tag=True), sc.scheme)
    cur = decide_current(ra, rb, sc.scheme, single=False)
    stub = (
        _label_coverage_read(ra) < _MIN_READ_LABEL_COVERAGE
        or _label_coverage_read(rb) < _MIN_READ_LABEL_COVERAGE
    )
    return {
        "job": job,
        "current": cur,
        "rule": rule_decision(rule_empty_absent(sc, i, j)),
        "stub": stub,
    }


def cmd_regress(args: argparse.Namespace) -> list[dict[str, Any]]:
    classified = classify_reads()
    jobs: list[tuple[str, str, str]] = []
    per: dict[str, int] = {}
    for key in sorted({v["script"] for v in classified.values()}):
        refs = reference_scripts()[key]
        scheme = MarkScheme.model_validate_json(Path(refs["scheme_path"]).read_text())
        scan = Path(refs["scan_path"])
        metas = sorted(
            (v for v in classified.values() if v["script"] == key), key=lambda v: v["hash"]
        )
        complete = [v for v in metas if v["aligned"] == v["leaves"]]
        n = fitz.open(scan).page_count if scan.exists() else max(v["last_page"] for v in metas) + 1
        raws = {v["hash"][:10]: load_production(Path(v["path"]), n) for v in metas}
        if (
            key == "0625_w24_41"
        ):  # the five recorded reads join the cached ones (they are the design's own set)
            raws.update(
                {
                    f"fixture{i}": load_production(FIXTURES / f"A_run{i}.json", n)
                    for i in range(1, 6)
                }
            )
        leaves = leaves_of(scheme)
        if complete:
            page_of, _a, _s = derive_map(scheme, [raws[v["hash"][:10]] for v in complete], n)
            page_of = {q: page_of.get(q, 1) for q in leaves}
        else:
            page_of = {q: 1 for q in leaves}
        sc = Script(key, scheme, leaves, page_of, n, n, lambda s: s + 1, raws, "derived")
        SCRIPTS[key] = sc
        ids = sorted(raws)
        for i, j in itertools.permutations(ids, 2):
            jobs.append((key, i, j))
        per[key] = len(ids)
    with ProcessPoolExecutor(args.workers) as ex:
        res = list(ex.map(regress_one, jobs, chunksize=8))

    def _cls(cur: tuple[Any, ...], new: tuple[Any, ...]) -> str:
        if cur == new:
            return "identical"
        if cur[0] == "hold" and new[0] == "pass":
            return "hold_to_pass"
        if cur[0] == "pass" and new[0] == "hold":
            return "pass_to_hold"
        return "other"

    held = ("hold", "", ())
    table = {
        "before_stub_hold": dict(collections.Counter(_cls(r["current"], r["rule"]) for r in res)),
        "after_stub_hold": dict(
            collections.Counter(_cls(r["current"], held if r["stub"] else r["rule"]) for r in res)
        ),
    }
    diff = [r for r in res if r["current"] != r["rule"]]
    diff_nonstub = [r for r in diff if not r["stub"]]
    summary = collections.Counter()
    for r in res:
        summary[(r["job"][0], r["current"][0])] += 1
    out = {
        "reads_per_script": per,
        "ordered_pairs": len(res),
        "verdict_counts": {f"{k[0]}:{k[1]}": v for k, v in summary.items()},
        "stub_pairs": sum(r["stub"] for r in res),
        "mutually_exclusive_counts": table,
        "differences": len(diff),
        "differences_excluding_stub_pairs": len(diff_nonstub),
        "first_differences": [
            {"job": d["job"], "stub": d["stub"], "current": d["current"][:2], "rule": d["rule"][:2]}
            for d in diff[:5]
        ],
    }
    print(json.dumps(out, indent=1, default=str))
    _write(args.out, "regress", [out])
    return [out]


# --------------------------------------------------------------------------- M3


def header_number(page: Any) -> int | None:
    """The printed page number: a lone integer at the top centre of the page, if there is one.

    CAIE papers print it there (the foot carries the syllabus code and no number).
    """
    nums = [
        w[4]
        for w in page.get_text("words")
        if w[1] < 50 and 270 < w[0] < 320 and re.fullmatch(r"\d{1,2}", w[4])
    ]
    return int(nums[0]) if nums else None


def bracket_marks(doc: Any) -> list[tuple[int, int]]:
    """``[n]`` mark brackets in reading order: (pdf page, n)."""
    out: list[tuple[int, int, float]] = []
    for pno in range(1, doc.page_count):
        page = doc[pno]
        for w in page.get_text("words"):
            m = re.fullmatch(r"\[(\d{1,2})\]", w[4])
            if m and w[1] > 40:
                out.append((pno + 1, int(m.group(1)), w[1]))
    out.sort(key=lambda t: (t[0], t[2]))
    return [(a, b) for a, b, _ in out]


def label_on_page(doc: Any, page_no: int, leaf: str) -> bool:
    """The leaf's deepest label token is at the left margin of the page it is mapped to (a necessary check)."""
    toks = leaf.split("_")
    m = re.match(r"(\d+)([a-z])?", toks[0])
    assert m
    if len(toks) > 1:
        want = f"({toks[-1]})"
    elif m.group(2):
        want = f"({m.group(2)})"
    else:
        want = m.group(1)
    for w in doc[page_no - 1].get_text("words"):
        if w[0] < 140 and (w[4] == want or (want.startswith("(") and want in w[4])):
            return True
    return False


def check_map(rec: dict[str, Any]) -> dict[str, Any]:
    doc = fitz.open(rec["path"])
    scheme = MarkScheme.model_validate_json(
        (SCHEMES / (rec["p"].replace("_qp_", "_ms_") + ".json")).read_text()
    )
    leaves = [q for q in leaves_of(scheme)]
    marks = {q.id: q.marks for q in scheme.all_questions_flat() if not q.parts and q.marks > 0}
    pages = rec["pages"]
    foot = {pno + 1: header_number(doc[pno]) for pno in range(doc.page_count)}
    foot_bad = [p for p, f in foot.items() if p > 1 and f is not None and f != p]
    not_on_page = [q for q in leaves if not label_on_page(doc, pages[q], q)]
    br = bracket_marks(doc)
    marks_ok = [m for _, m in br] == [marks[q] for q in leaves]
    spans: list[tuple[str, int, int]] = []
    order_bad = 0
    if marks_ok:
        for q, (bp, _m) in zip(leaves, br, strict=True):
            if bp > pages[q]:
                spans.append((q, pages[q], bp))
            if bp < pages[q]:
                order_bad += 1
    return {
        "p": rec["p"],
        "leaves": len(leaves),
        "printed_number_mismatch_pages": foot_bad,
        "unnumbered_pages": [p for p, f in foot.items() if p > 1 and f is None],
        "label_not_on_mapped_page": not_on_page,
        "marks_sequence_matches": marks_ok,
        "bracket_before_map_page": order_bad,
        "spans": spans,
    }


def auto_fill_for_hand_entries() -> list[dict[str, Any]]:
    """What an automatic rule gives for the six hand-filled 0625/41 leaves."""
    scheme = MarkScheme.model_validate_json((SCHEMES / "0625_w24_ms_41.json").read_text())
    leaves = leaves_of(scheme)
    doc = fitz.open(QP_ROOT / "0625_w24_qp_41.pdf")
    _ok, _hit, pages, _b = attempt(
        [(a, b) for a, b, *_ in pos_labels(doc, *POS_ARGS)], scheme, leaves
    )
    marks = {q.id: q.marks for q in scheme.all_questions_flat() if not q.parts and q.marks > 0}
    br = bracket_marks(doc)
    marks_ok = [m for _, m in br] == [marks[q] for q in leaves]
    bracket_page = {q: bp for q, (bp, _m) in zip(leaves, br, strict=False)} if marks_ok else {}
    out = []
    for q in HAND_FILLED:
        i = leaves.index(q)
        prev = next((pages[x] for x in reversed(leaves[:i]) if x in pages), None)
        nxt = next((pages[x] for x in leaves[i + 1 :] if x in pages), None)
        out.append(
            {
                "leaf": q,
                "hand": HAND_FILLED[q],
                "auto_mapped": pages.get(q),
                "rule_forward_fill(previous leaf's page)": prev,
                "rule_between(previous..next mapped leaf)": (prev, nxt),
                "rule_mark_bracket_page": bracket_page.get(q),
            }
        )
    return out


def render_papers(recs: list[dict[str, Any]], out: Path, k: int = 20) -> list[str]:
    """One PNG per paper: its pages tiled, each leaf id drawn at its label's position. Question papers only."""
    from PIL import Image

    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(_seed(SEED, "render"))
    pick = rng.sample(recs, min(k, len(recs)))
    written = []
    for rec in pick:
        doc = fitz.open(rec["path"])
        scheme = MarkScheme.model_validate_json(
            (SCHEMES / (rec["p"].replace("_qp_", "_ms_") + ".json")).read_text()
        )
        leaves = leaves_of(scheme)
        pos = {}
        labs = (
            bold_labels(doc)
            if rec.get("how") == "bold"
            else pos_labels(doc, 56, 100, with_pos=True)
            if rec.get("how") == "pos"
            else pos_labels(doc, *POS_ARGS, with_pos=True)
        )
        by_page: dict[int, list[str]] = collections.defaultdict(list)
        for q in leaves:
            by_page[rec["pages"][q]].append(q)
        tiles = []
        for pno in range(1, doc.page_count):
            page = doc[pno]
            ids = by_page.get(pno + 1, [])
            y = 40.0
            for q in ids:
                page.insert_text((4, y), q, fontsize=9, color=(1, 0, 0))
                page.draw_rect(fitz.Rect(0, y - 10, 70, y + 2), color=(1, 0, 0), width=0.5)
                y += 12
            pix = page.get_pixmap(matrix=fitz.Matrix(0.55, 0.55))
            tiles.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
        cols = 6
        w, h = tiles[0].size
        rows_ = math.ceil(len(tiles) / cols)
        sheet = Image.new("RGB", (cols * w, rows_ * h), "white")
        for idx, t in enumerate(tiles):
            sheet.paste(t, ((idx % cols) * w, (idx // cols) * h))
        f = out / f"{rec['p']}.png"
        sheet.save(f)
        written.append(str(f))
        del pos, labs
    return written


def cmd_map(args: argparse.Namespace) -> list[dict[str, Any]]:
    res = build_all_maps(workers=args.workers)
    by_shape: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    mcq: dict[str, bool] = {}
    for r in res:
        sch = SCHEMES / (r["p"].replace("_qp_", "_ms_") + ".json")
        mcq[r["p"]] = sch.exists() and is_mcq(MarkScheme.model_validate_json(sch.read_text()))
        by_shape[r["shape"]][r["st"]] += 1
    exact = [r for r in res if r["st"] == "exact"]
    theory = [r for r in res if not mcq[r["p"]]]
    print(
        "maps: exact",
        len(exact),
        "of",
        len(res),
        "| MCQ papers",
        sum(mcq.values()),
        "| theory exact",
        sum(r["st"] == "exact" for r in theory),
        "of",
        len(theory),
    )
    for k in sorted(by_shape):
        print(" ", k, dict(by_shape[k]))
    checks = [check_map(r) for r in exact if not mcq[r["p"]]]
    print("theory papers checked:", len(checks), "| leaves:", sum(c["leaves"] for c in checks))
    print(
        "papers where the printed (top-centre) page number differs from the PDF page ordinal:",
        [
            (c["p"], c["printed_number_mismatch_pages"])
            for c in checks
            if c["printed_number_mismatch_pages"]
        ][:15],
        "count",
        sum(bool(c["printed_number_mismatch_pages"]) for c in checks),
    )
    print(
        "pages (past the cover) with no readable printed number:",
        sum(len(c["unnumbered_pages"]) for c in checks),
        "in",
        sum(bool(c["unnumbered_pages"]) for c in checks),
        "papers",
    )
    print(
        "leaves whose label is not at the left margin of the mapped page:",
        sum(len(c["label_not_on_mapped_page"]) for c in checks),
        "in",
        sum(bool(c["label_not_on_mapped_page"]) for c in checks),
        "papers",
    )
    print(
        "marks sequence matches leaves:",
        sum(c["marks_sequence_matches"] for c in checks),
        "of",
        len(checks),
        "| bracket before mapped page:",
        sum(c["bracket_before_map_page"] for c in checks),
    )
    spans = [(c["p"], *s) for c in checks for s in c["spans"]]
    print("leaves that end on a later page than they start (where marks verify):", len(spans))
    for s in spans:
        print("  span", s)
    print("hand-filled entries (0625/41):")
    hand = auto_fill_for_hand_entries()
    for h in hand:
        print(" ", h)
    files = render_papers([r for r in exact if not mcq[r["p"]]], args.out / "render")
    print("rendered:", len(files), "->", args.out / "render")
    _write(args.out, "map_checks", checks)
    _write(args.out, "map_hand", hand)
    return checks


# --------------------------------------------------------------------------- CLI


def _write(out: Path, name: str, rows: list[dict[str, Any]]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{name}.json").write_text(json.dumps(rows, indent=1, sort_keys=True))


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("stage", choices=["table", "cells", "heldout", "regress", "map", "all"])
    ap.add_argument("--max-reads", type=int, default=8)
    ap.add_argument("--max-pairs", type=int, default=30)
    ap.add_argument("--script", default="0625_w24_41")
    ap.add_argument("--loader", choices=["proto", "production"], default="proto")
    ap.add_argument("--draws", type=int, default=3)
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument(
        "--chunk", default="", help="k/N: run every Nth cell starting at k (cells stage)"
    )
    ap.add_argument(
        "--out",
        type=Path,
        default=Path(
            os.environ.get("MPS_OUT", str(Path(tempfile.gettempdir()) / "missing_pages_sweep"))
        ),
    )
    args = ap.parse_args(argv)
    SCRIPTS["0625_w24_41"] = load_w24_41(args.loader)
    if args.stage in ("table", "all"):
        rows = cmd_table(args)
        _write(args.out, "table", rows)
        print(HEADER)
        print("\n".join(fmt_cell(r) for r in rows))
    if args.stage in ("cells", "all"):
        rows = cmd_cells(args)
        _write(
            args.out,
            "cells" + (f"_{args.chunk.split('/')[0]}" if args.chunk else ""),
            rows,
        )
        print(HEADER)
        print("\n".join(fmt_cell(r) for r in rows))
        sc = SCRIPTS[args.script]
        for r7, strict in [] if args.chunk else itertools.product((False, True), (False, True)):
            print(
                "exhaustive single wrong number",
                f"R7={r7}",
                f"strict_anchor={strict}",
                exhaustive_single(sc, r7, strict),
            )
    if args.stage in ("heldout", "all"):
        cmd_heldout(args)
    if args.stage in ("regress", "all"):
        cmd_regress(args)
    if args.stage in ("map", "all"):
        cmd_map(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
