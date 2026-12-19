#!/usr/bin/env python
"""Shared pieces of the lane V verifier packets (plan 3.2). Used by make_packets.py and make_calibration.py.

Needs the repo venv python (pdfplumber, pymupdf):
    .venv/bin/python -I scripts/scheme_pipeline/verify/make_packets.py ...
Reuses the PDF locator of lane D's builder (bp_base.py, a frozen copy of l8r/tools/build_packets.py) and the
repo's scripts/scheme_defect_scan.py (the raw import carried a byte-identical copy of it next to this file).
No model calls, no network, no database.
"""

from __future__ import annotations

import json
import math
import random
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bp_base as B  # noqa: E402  (frozen copy of lane D's builder)
import fitz  # noqa: E402  (pymupdf)

SCAN_PATH = HERE.parents[1] / "scheme_defect_scan.py"  # <repo>/scripts/scheme_defect_scan.py
GUIDE = ("notes", "marking_guidance", "rejected_answers", "ignored_answers")
TICKS = "✓✗✔✘Π"  # tick, cross, heavy tick, heavy cross, Pi (the soup glyph)
TABLEISH = re.compile(
    r"(?i)\b(table|tick(?:s|ed)?|columns?|rows?|diagram|fig(?:ure)?\.?|letter in|matching)\b"
)
VERDICTS = ("ok", "blocking", "should-fix", "nit")
RISK_ORDER = (
    "tables/ticks/diagrams",
    "rule/pool/route/penalty",
    "guidance",
    "ai_read",
    "overlay",
    "scan-flagged",
    "multi-mark single point",
)

INSTRUCTIONS = """\
## What you are doing

You verify mark-scheme leaves against the printed Cambridge mark scheme. You did not repair them. The JSON below
is what a marker would be given to grade real students; a leaf that is wrong misgrades students, so this is a
critical, independent check. Read only. No commits, no model calls, no web, no database.

For EVERY leaf in the "Leaves to check" section, look at the crop image(s) of the printed mark scheme (and the
question-paper pages where shown) and compare them with the leaf as given (points, scoring rule, guidance).
Open the images with the Read tool. Decide, in this order:

1. points vs printed rows: one creditable idea per printed row; nothing merged, split or invented
2. row and column labels of tables and tick grids; a swapped-label answer must NOT match; a tick table must show
   which column each tick is in
3. marks and caps vs the scoring rule (render with the legend below: check every cap, route, pool and total)
4. I / R / A / ALLOW / REJECT / IGNORE / DO NOT ALLOW lines of the guidance column are all present in the notes,
   accept, rejected or ignored fields
5. "not in combination", "only once", "R each additional", "max", "any N from", penalties
6. underlined and bold words are flagged underlined_required (the emphasis hints under the crops are
   auto-detected and noisy; trust the picture)
7. subscripts, superscripts, powers of ten and charges ("CO2", "10^21", "Fe3+") stay in their own point and
   keep their digits
8. the question's general-points box, if the PDF prints one, is encoded

## Verdicts

One of: ok, blocking, should-fix, nit.

- blocking: a plausible student answer would be misgraded (too many or too few marks), or the leaf cannot be
  marked at all (empty, ";;;" only, glyph soup, labels lost so no answer can be matched). A blocking verdict
  MUST name that student answer in `answer_misgraded` and say what mark it gets vs what it should.
- should-fix: wrong or missing wording, label or underline where the caps and marks still hold, a readability
  defect that does not change any plausible score.
- nit: no effect on any mark.
- ok: matches the PDF.

Do not give "ok" because the leaf looks tidy: compare it with the picture. Do not edit the scheme.
Sample leaves are checked with the same list. If you find a defect in a sample leaf, say so in `reason` and
add the line `{{"stem": "<stem>", "question_id": "*", "verdict": "should-fix", "reason": "defect in a sample leaf: check
the whole scheme", "answer_misgraded": ""}}`.

## Where to write

Append ONE JSON object per leaf, one per line, to
`{verdict_file}`
(create it if missing; write each line as soon as you have it, not at the end):

```
{{"stem": "0610_s24_ms_42", "question_id": "3a_i", "verdict": "ok|blocking|should-fix|nit", "reason": "one or two sentences naming what the PDF prints and what the JSON has", "answer_misgraded": "plausible student answer and its wrong mark, or empty string"}}
```

`expected.json` in this packet lists the (stem, question_id) pairs that need a line. When done, run
`python -I {packet_dir}/check_verdicts.py {packet_dir} {verdict_file}` (the repo venv python) and fix what it reports.

## Scoring-rule legend (as printed under each leaf)

- `pN` is answer point N of the leaf. The leaf `marks` is what the leaf is worth.
- `sum(a, b, c){{cap C}}`: the points awarded add up, at most C marks.
- `best(x, y)`: the candidate gets the better of the alternative routes x and y (not both).
- `cover each=E extra=X (a, b)`: E marks from every section first, then X more from what is left over.
- `penalty(base=..; extras=..; allowed=A per=P)`: the base marks, less P for each answer given beyond A.
- no RULE line: the points simply add up, capped at the leaf marks.
"""


# ---------------------------------------------------------------- JSON helpers
def compact(obj):
    """Drop None / empty / False fields recursively (the packet shows only what the leaf carries)."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            v = compact(v)
            if v is None or v == [] or v == {} or v == "" or v is False:
                continue
            out[k] = v
        return out
    if isinstance(obj, list):
        return [compact(v) for v in obj]
    return obj


def walk(questions):
    for q in questions:
        yield q
        yield from walk(q.get("parts") or [])


def leaves(data):
    return [q for q in walk(data.get("questions") or []) if not q.get("parts")]


def fmt_rule(node):
    kind = node["kind"]
    if kind == "point":
        return node["point_id"]
    if kind == "penalty":
        extras = ", ".join(e["point_id"] for e in node.get("extras") or [])
        return f"penalty(base={fmt_rule(node['base'])}; extras=[{extras}]; allowed={node.get('allowed')} per={node.get('per', 1)})"
    extra = "".join(f" {a}={node[a]}" for a in ("cap", "each", "extra") if a in node)
    return (
        f"{kind}{extra} (" + ", ".join(fmt_rule(c) for c in node.get("children") or []) + ")"
        if kind != "sum"
        else (
            "sum("
            + ", ".join(fmt_rule(c) for c in node.get("children") or [])
            + ")"
            + (f"{{cap {node['cap']}}}" if node.get("cap") else "")
        )
    )


def is_mcq(data, qs) -> bool:
    return bool(qs) and all(q.get("mcq_answer") and not q.get("answer_points") for q in qs)


def risk_reasons(q, scan_hits, from_ai, overlaid):
    """Why a leaf is high risk (plan 3.2 coverage list); empty means a plain leaf."""
    pts = q.get("answer_points") or []
    text = "\n".join(p.get("point") or "" for p in pts)
    why = []
    if (
        any(c in text for c in TICKS)
        or text.count("\n") >= 3
        or TABLEISH.search(text[:400] + " " + str(q.get("notes") or ""))
        or q.get("drawing_criteria")
        or q.get("plot_requirements")
        or re.search(r";;", text)
    ):
        why.append("tables/ticks/diagrams")
    if (
        q.get("scoring_rule")
        or q.get("select_count")
        or q.get("penalty_rules")
        or any(p.get("is_optional") or p.get("is_alternative") for p in pts)
    ):
        why.append("rule/pool/route/penalty")
    if any(q.get(k) for k in GUIDE) or any(
        p.get("accept")
        or p.get("underlined_required")
        or p.get("required_with")
        or p.get("condition")
        for p in pts
    ):
        why.append("guidance")
    if from_ai:
        why.append("ai_read")
    if overlaid:
        why.append("overlay")
    if scan_hits:
        why.append("scan-flagged")
    if q.get("marks", 0) >= 2 and len(pts) == 1:
        why.append("multi-mark single point")
    return why


def point_line(p):
    fl = B.point_flags(p)
    return f"- {p['id']} ({p.get('marks')} mk){' [' + '; '.join(fl) + ']' if fl else ''}: {p.get('point')!r}"


# ---------------------------------------------------------------- PDF rendering (pymupdf)
class Doc:
    """MS PDF: text locator (pdfplumber, lane D) + rendering (pymupdf)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.plumber = B.Pdf(self.path)
        self.fitz = fitz.open(str(self.path))

    def render(self, page: int, y0: float | None, y1: float | None, dpi: int, dest: Path):
        pg = self.fitz[page]
        r = pg.rect
        clip = fitz.Rect(
            0,
            0 if y0 is None else max(0, y0),
            r.width,
            r.height if y1 is None else min(r.height, y1),
        )
        pg.get_pixmap(clip=clip, dpi=dpi).save(str(dest))

    def n_pages(self):
        return len(self.fitz)


def locate_leaves(doc: Doc, qs):
    return B.locate(doc.plumber, qs)


def leaf_crops(doc: Doc, loc, order, stem, qid, out_dir: Path, dpi: int):
    """Strips of the MS page(s) for one leaf. Falls back to whole pages when the leaf is not located.

    Returns [(relpath, page_no, emphasis, whole_page_bool)]
    """
    (out_dir / "crops").mkdir(parents=True, exist_ok=True)
    hits = loc.get(qid) or []
    res = []
    if hits:
        by_page = {}
        for page, top, bottom in hits:
            t, b = by_page.get(page, (top, bottom))
            by_page[page] = (min(t, top), max(b, bottom))
        nxt = {}
        for later in order[order.index(qid) + 1 :]:
            for page, top, _ in loc.get(later) or []:
                nxt.setdefault(page, top)
            if all(pg in nxt for pg in by_page):
                break
        for n, (page, (top, bottom)) in enumerate(sorted(by_page.items())):
            h = doc.fitz[page].rect.height
            y0 = max(0, top - 18)
            stop = nxt.get(page)
            y1 = min(h, (stop - 2) if stop and stop > bottom else h - 30)
            if y1 - y0 < 40:
                y1 = min(h, y0 + 120)
            rel = f"crops/{stem}__{qid}.{n + 1}.png"
            doc.render(page, y0, y1, dpi, out_dir / rel)
            res.append((rel, page + 1, doc.plumber.emphasis(page, y0, y1), False))
        return res
    # not located: whole pages between the previous and the next located leaf (at most 3)
    i = order.index(qid)
    p0 = next((loc[o][-1][0] for o in reversed(order[:i]) if loc.get(o)), 0)
    p1 = next((loc[o][0][0] for o in order[i + 1 :] if loc.get(o)), min(p0 + 1, doc.n_pages() - 1))
    for n, page in enumerate(list(range(p0, max(p0, p1) + 1))[:3]):
        rel = f"crops/{stem}__{qid}.p{page + 1}.png"
        doc.render(page, None, None, dpi, out_dir / rel)
        res.append((rel, page + 1, ([], []), True))
    return res


def mcq_pages(doc: Doc, out_dir: Path, stem: str, dpi: int):
    """Whole MS pages that hold the key (MCQ schemes): pages with at least 6 single capital answers."""
    (out_dir / "crops").mkdir(parents=True, exist_ok=True)
    rels = []
    for i, words in enumerate(doc.plumber.pages):
        singles = sum(1 for t, _ in words if len(t) == 1 and t in "abcd")
        if singles >= 6:
            rel = f"crops/{stem}__key.p{i + 1}.png"
            doc.render(i, None, None, dpi, out_dir / rel)
            rels.append((rel, i + 1))
    return rels


class QpCache:
    def __init__(self, qp_path):
        self.qp = None
        self.cache = {}
        if qp_path:
            import pdfplumber

            self.qp = pdfplumber.open(qp_path)
            self.fz = fitz.open(str(qp_path))

    def pages(self, qno, out_dir: Path, stem: str, dpi: int):
        if not self.qp:
            return []
        if "spans" not in self.cache:
            self.cache["spans"] = B.qp_ranges(self.qp)
        if qno in self.cache:
            return self.cache[qno]
        span = self.cache["spans"].get(qno)
        idx = (
            [
                i
                for i in range(span[0], span[1] + 1)
                if "BLANK PAGE" not in (self.qp.pages[i].extract_text() or "")
            ][:3]
            if span
            else []
        )
        (out_dir / "qp").mkdir(parents=True, exist_ok=True)
        res = []
        for n, i in enumerate(idx):
            rel = f"qp/{stem}__{qno}.{n + 1}.png"
            self.fz[i].get_pixmap(dpi=dpi).save(str(out_dir / rel))
            res.append((rel, i + 1))
        self.cache[qno] = res
        return res


QP_WORDS = re.compile(r"(?i)fig|table|graph|supervisor|diagram|tick|label")


# ---------------------------------------------------------------- selection and writing
def select(stem, qs, why_by_qid, seed, frac, check_all=False):
    """Plan 3.2 coverage: 100 % of high-risk leaves, `frac` of the plain ones (fixed seed, deterministic)."""
    plain = sorted(q["id"] for q in qs if not why_by_qid[q["id"]])
    k = len(plain) if check_all else (math.ceil(len(plain) * frac) if plain else 0)
    sample = set(random.Random(f"{seed}:{stem}").sample(plain, k)) if k else set()
    mode = {}
    for q in qs:
        qid = q["id"]
        if why_by_qid[qid]:
            mode[qid] = "high-risk"
        elif qid in sample:
            mode[qid] = "sample"
        else:
            mode[qid] = "skipped"
    return mode


def leaf_section(e) -> list[str]:
    """Markdown for one entry (dict with stem, leaf, mode, why, flags, crops, qp, mcq_key, leaf_file)."""
    q = e["leaf"]
    md = [f"### {e['stem']} :: {q['id']}  ({q.get('marks')} marks)  [{e['mode'].upper()}]", ""]
    md.append(
        f"- why checked: {', '.join(e['why']) if e['why'] else 'random 25% sample of plain leaves'}"
    )
    for rule, detail in e["flags"]:
        md.append(f"- SCAN FLAG {rule}: {detail}")
    md.append(f"- leaf JSON (compact): {e['leaf_file']}")
    if q.get("mcq_answer"):
        md.append(
            f"- JSON key: **{q['mcq_answer']}**  (compare with the key page image(s) listed under 'Key pages')"
        )
    for p in q.get("answer_points") or []:
        md.append(point_line(p))
    rule = q.get("scoring_rule")
    if rule:
        md.append(f"- RULE: {fmt_rule(rule['root'])}")
    for k in GUIDE:
        if q.get(k):
            md.append(f"- {k}: {q[k]!r}")
    md.append("")
    required = {
        B.norm(w)
        for p in q.get("answer_points") or []
        for w in (p.get("underlined_required") or [])
    }
    for rel, page, (under, bold), whole in e["crops"]:
        md.append(f"![MS p{page}{' whole page (leaf not located)' if whole else ''}]({rel})")
        if under or bold:
            lost = [w for w in under + bold if B.norm(w) not in required]
            md.append(
                f"  - emphasis hint (auto, noisy): underlined {under}, bold {bold}; not in underlined_required: {lost}"
            )
    if e["crops"] == [] and not q.get("mcq_answer"):
        md.append("(no crop: open the PDF at the question number)")
    for rel, page in e["qp"]:
        md.append(f"![QP p{page}]({rel})")
    md.append("")
    return md


def write_packet(
    out_dir: Path,
    title: str,
    header: list[str],
    entries,
    skipped,
    verdict_file: Path,
    key_pages=None,
    scheme_flags=None,
    extra_selection_note="",
):
    """entries: list of dicts as leaf_section expects. skipped: list of (stem, qid, marks)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "leaves").mkdir(exist_ok=True)
    for e in entries:
        (out_dir / e["leaf_file"]).write_text(
            json.dumps(compact(e["leaf"]), indent=1, ensure_ascii=False), encoding="utf-8"
        )
    shutil.copy(HERE / "check_verdicts.py", out_dir / "check_verdicts.py")
    md = [f"# Verification packet: {title}", ""]
    md += INSTRUCTIONS.format(verdict_file=verdict_file, here=HERE, packet_dir=out_dir).split("\n")
    md += ["", "## Header", ""] + header
    md += ["", "## Selection rule applied", ""]
    md += [
        "High-risk leaves are checked 100 %: tables, ticks or diagrams; a scoring rule (pool, route, cap, penalty, "
        "alternative); any guidance (notes, rejected, ignored, accept, underlined); came from the AI read or a hand "
        "overlay; flagged by scripts/scheme_defect_scan.py; multi-mark single point. Plain leaves: a random 25 % "
        "(fixed seed, listed below)."
        + (" " + extra_selection_note if extra_selection_note else ""),
        "",
        "| stem | leaf | marks | mode | why |",
        "|---|---|---|---|---|",
    ]
    for e in entries:
        md.append(
            f"| {e['stem']} | {e['leaf']['id']} | {e['leaf'].get('marks')} | {e['mode']} | "
            f"{', '.join(e['why']) if e['why'] else 'random 25% sample'} |"
        )
    md.append("")
    md.append(
        f"{len(entries)} leaves to check; {sum(1 for e in entries if e['mode'] == 'high-risk')} high-risk, "
        f"{sum(1 for e in entries if e['mode'] == 'sample')} sampled; {len(skipped)} plain leaves not sampled."
    )
    if scheme_flags:
        md += ["", "## Scheme-level scan flags (PDF side)", ""] + [
            f"- {r}: {d}" for r, d in scheme_flags
        ]
    if key_pages:
        md += ["", "## Key pages (MCQ answer key of the PDF)", ""]
        md += [f"![MS p{p}]({rel})" for rel, p in key_pages]
    md += ["", "## Leaves to check", ""]
    for e in entries:
        md += leaf_section(e)
    if skipped:
        md += [
            "## Plain leaves not sampled (no verdict needed)",
            "",
            ", ".join(f"{s}::{q}" for s, q, _ in skipped),
            "",
        ]
    (out_dir / "packet.md").write_text("\n".join(md), encoding="utf-8")
    (out_dir / "expected.json").write_text(
        json.dumps(
            [
                {"stem": e["stem"], "question_id": e["leaf"]["id"], "mode": e["mode"]}
                for e in entries
            ],
            indent=1,
        ),
        encoding="utf-8",
    )
    (out_dir / "selection.json").write_text(
        json.dumps(
            {
                "rule": "100% high-risk; 25% plain, fixed seed",
                "included": [
                    {
                        "stem": e["stem"],
                        "qid": e["leaf"]["id"],
                        "mode": e["mode"],
                        "why": e["why"],
                        "scan": [r for r, _ in e["flags"]],
                    }
                    for e in entries
                ],
                "skipped": [{"stem": s, "qid": q, "marks": m} for s, q, m in skipped],
            },
            indent=1,
        ),
        encoding="utf-8",
    )


def dir_size(path: Path):
    files = [p for p in path.rglob("*") if p.is_file()]
    return len(files), sum(p.stat().st_size for p in files)


def rmtree(path: Path):
    if path.exists():
        shutil.rmtree(path)
