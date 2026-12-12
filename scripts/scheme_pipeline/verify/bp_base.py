#!/usr/bin/env python
"""Verifier packet builder (L8 repair plan, section 3.2). One packet directory per scheme.

    python -I build_packets.py --schemes DIR --pdfs DIR --out DIR [--stems a,b | --stems-file F]
                               [--ai-cells FILE] [--overlays FILE] [--scan-script PATH] [--dpi 110]

--schemes   directory of <stem>.json (the repaired schemes to verify)
--pdfs      directory holding <stem>.pdf (the mark scheme) and <series>_qp_<pv>.pdf (the question paper),
            e.g. l8/splice/pdfs
--ai-cells  corpus/ai-read-cells.json (leaves that came from the AI read: always checked in full)
--overlays  JSON {stem: [qid, ...]} of hand-overlaid leaves (always checked in full)

Per scheme it writes <out>/<stem>/:
  packet.md    one section per leaf: coverage class and reasons, scan flags, points (flags), the scoring rule
               in review-477/mytools/sr.py notation with a legend, notes / guidance / accept / reject / ignore,
               and the crops of the mark-scheme page(s) (and the question-paper page for table/diagram leaves)
  packet.json  the same, machine readable (what the verdict file must cover)
  crops/       <qid>.<n>.png  mark-scheme page strips for the leaf
  qp/          <qno>.<n>.png  question-paper pages for leaves that refer to a figure or table
  verdicts.template.jsonl  one line per leaf to check, to fill in (ok / blocking / should-fix / nit)
and <out>/index.json (per scheme: leaves, full-check count, sampled plain count, flags) plus
<out>/VERIFIER-INSTRUCTIONS.md (the checklist, copied into every verifier brief).

Coverage (plan 3.2): 100 % of leaves that hold a table / tick / diagram, carry a rule / pool / route /
penalty / alternative, carry any guidance, came from the AI read or an overlay, were flagged by the scan,
or are multi-mark single points; of the remaining plain leaves a deterministic 25 % (sha1 of stem+qid),
and the verifier raises that scheme to 100 % when it finds a defect in any of them.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

DEFAULT_SCAN = str(
    Path(__file__).resolve().parents[2] / "scheme_defect_scan.py"
)  # <repo>/scripts/...
TICKS = "✓✗✔✘Π"

INSTRUCTIONS = """# Verifier instructions (plan 3.2)

You verify ONE scheme against its mark-scheme PDF. You are independent: you did not repair it. Opus only.

Inputs in the packet: packet.md (read it first), crops/ (strips of the mark-scheme PDF for each leaf), qp/ (question
paper pages where the answer refers to a figure or table), packet.json. The PDF itself is at the path in the header.

For every leaf marked CHECK in packet.md compare the JSON with the printed scheme and decide, in this order:
1. points vs printed rows (one creditable idea per row; nothing merged, split or invented)
2. row and column labels of tables (a swapped-label answer must not match)
3. marks and caps vs the scoring rule (render it with the legend: pN are the points; check each cap and route)
4. I / R / A / ALLOW / REJECT / IGNORE lines in the guidance column are all present (notes, accept, rejected, ignored)
5. "not in combination", "only once", "R each additional", penalties
6. underlined and bold words are flagged underlined_required
7. subscripts, superscripts, powers of ten ("CO2", "10^21", "Fe3+")
8. the general-points box for the question, if the PDF prints one
For leaves marked sample, check the same list; one defect found in a sample leaf means check the whole scheme.

Verdict per leaf (one JSON object per line in verdicts.jsonl, one file per scheme):
  {"qid": "3a_i", "verdict": "ok|blocking|should-fix|nit", "note": "...", "misgraded": "plausible answer that is misgraded"}
A blocking verdict MUST name a plausible student answer that is misgraded (or say the leaf cannot be marked at all).
should-fix: cosmetic or caps intact. nit: no effect on a mark. Do not edit the scheme. Do not run paid calls.
Finish with `# <stem>: N leaves checked, B blocking, S should-fix, K nits` as the last line of verdicts.md.
"""


def load_scan(path: str):
    spec = importlib.util.spec_from_file_location("scheme_defect_scan", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def walk(questions):
    for q in questions:
        yield q
        yield from walk(q.get("parts") or [])


def leaves(data):
    return [q for q in walk(data.get("questions") or []) if not q.get("parts")]


def fmt_rule(node, ids):
    kind = node["kind"]
    if kind == "point":
        ids.append(node["point_id"])
        return node["point_id"].lstrip("p")
    extra = "".join(
        f" {a}={node[a]}" for a in ("cap", "each", "extra", "allowed", "per") if a in node
    )
    if kind == "penalty":
        base = fmt_rule(node["base"], ids)
        ex = ",".join(fmt_rule(e, ids) for e in node.get("extras") or [])
        return f"penalty{extra}(base={base}; extras={ex})"
    return f"{kind}{extra}(" + ",".join(fmt_rule(c, ids) for c in node.get("children") or []) + ")"


def point_flags(p):
    f = []
    for k in ("is_optional", "is_alternative", "avp", "owtte"):
        if p.get(k):
            f.append(k)
    if p.get("underlined_required"):
        f.append(f"underlined={p['underlined_required']}")
    if p.get("accept"):
        f.append(f"accept={p['accept']}")
    if p.get("required_with"):
        f.append(f"required_with={p['required_with']}")
    if p.get("condition"):
        f.append(f"condition={p['condition']!r}")
    return f


GUIDE = ("notes", "marking_guidance", "rejected_answers", "ignored_answers")
TABLEISH = re.compile(
    r"(?i)\b(table|tick|column|row|diagram|draw|label|fig\.|figure|graph|line|letter in)\b"
)


def reasons(q, flagged, from_ai, overlaid):
    pts = q.get("answer_points") or []
    why = []
    text = "\n".join(p.get("point") or "" for p in pts)
    if (
        any(c in text for c in TICKS)
        or text.count("\n") >= 3
        or TABLEISH.search((q.get("notes") or "") + text[:200])
    ):
        why.append("table/tick/diagram-like")
    if (
        q.get("scoring_rule")
        or any(p.get("is_optional") or p.get("is_alternative") for p in pts)
        or q.get("select_count")
    ):
        why.append("rule/pool/route")
    if any(q.get(k) for k in GUIDE) or any(
        p.get("accept") or p.get("underlined_required") for p in pts
    ):
        why.append("guidance")
    if from_ai:
        why.append("ai_read")
    if overlaid:
        why.append("overlay")
    if flagged:
        why.append("scan-flagged")
    if q.get("marks", 0) >= 2 and len(pts) == 1:
        why.append("multi-mark single point")
    return why


def norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def needle(point):
    for line in (point or "").split("\n"):
        toks = [norm(t) for t in line.split()]
        toks = [t for t in toks if t]
        if toks:
            return toks[:4]
    return []


class Pdf:
    def __init__(self, path):
        import pdfplumber

        self.doc = pdfplumber.open(path)
        self.pages = []
        for pg in self.doc.pages:
            words = [(norm(w["text"]), w) for w in pg.extract_words()]
            self.pages.append([(t, w) for t, w in words if t])

    def emphasis(self, page, y0, y1):
        """Underlined and bold words of a page strip: ({underlined}, {bold}), skipping labels and headers."""
        pg = self.doc.pages[page]
        words = [w for w in pg.extract_words(extra_attrs=["fontname"]) if y0 <= w["top"] <= y1]
        segs = [
            (o["x0"], o["x1"], o["bottom"] if o["bottom"] - o["top"] < 2.5 else o["top"])
            for o in [*pg.lines, *pg.rects]
            if o["x1"] - o["x0"] < 200
            and (o["bottom"] - o["top"] < 2.5 or o.get("height", 9) < 2.5)
        ]
        skip = re.compile(
            r"^(?:M\d*|MP\d*|A\d*|B\d*|\d+|[A-Za-z]|Question|Answer|Marks|Guidance|Total|\(?[a-z]{1,4}\)?)$"
        )
        under, bold = [], []
        for w in words:
            txt = re.sub(r"[^A-Za-z0-9+-]", "", w["text"])
            if len(txt) < 3 or skip.match(txt):
                continue
            width = w["x1"] - w["x0"]
            if any(
                min(s1, w["x1"]) - max(s0, w["x0"]) >= 0.6 * width and -1.5 <= sy - w["bottom"] <= 4
                for s0, s1, sy in segs
            ):
                under.append(txt)
            elif "bold" in w["fontname"].lower():
                bold.append(txt)
        return sorted(set(under)), sorted(set(bold))

    def find(self, nd, start, anywhere=False):
        """First match of needle `nd` at/after (page, idx): within the next page, or anywhere."""
        pi, ti = start
        k = len(nd)
        if k == 0 or (k == 1 and len(nd[0]) < 5):
            return None
        for p in range(pi, len(self.pages) if anywhere else min(pi + 2, len(self.pages))):
            toks = self.pages[p]
            lo = ti if p == pi else 0
            hi = len(toks) - k + 1 if anywhere else min(len(toks) - k + 1, lo + 700)
            for i in range(lo, max(hi, lo)):
                if all(toks[i + j][0] == nd[j] for j in range(k)):
                    ws = [toks[i + j][1] for j in range(k)]
                    return (p, i + k), (p, min(w["top"] for w in ws), max(w["bottom"] for w in ws))
        return None


def locate(pdf, qs):
    """Per leaf: list of (page, top, bottom) matches, walking the leaves in order."""
    cursor = (0, 0)
    out = {}
    for q in qs:
        hits = []
        local = cursor
        for p in q.get("answer_points") or []:
            nd = needle(p.get("point"))
            r = pdf.find(nd, local, anywhere=local == (0, 0))
            if r:
                local, box = r
                hits.append(box)
        if hits:
            cursor = local
        out[q["id"]] = hits
    return out


def crops_for(pdf, loc, order, qid, out_dir, dpi):
    """Write strips of the PDF page(s) of leaf `qid`; return relative paths."""
    hits = loc.get(qid) or []
    paths = []
    by_page = {}
    for page, top, bottom in hits:
        t, b = by_page.get(page, (top, bottom))
        by_page[page] = (min(t, top), max(b, bottom))
    nxt = {}
    idx = order.index(qid)
    for later in order[idx + 1 :]:
        for page, top, _ in loc.get(later) or []:
            nxt.setdefault(page, top)
        if all(pg in nxt for pg in by_page):
            break
    for n, (page, (top, bottom)) in enumerate(sorted(by_page.items())):
        pg = pdf.doc.pages[page]
        y0 = max(0, top - 18)
        stop = nxt.get(page)
        y1 = min(pg.height, (stop - 2) if stop and stop > bottom else pg.height - 30)
        if y1 - y0 < 40:
            y1 = min(pg.height, y0 + 120)
        img = pg.crop((0, y0, pg.width, y1)).to_image(resolution=dpi)
        rel = f"crops/{qid}.{n + 1}.png"
        (out_dir / "crops").mkdir(exist_ok=True)
        img.save(out_dir / rel)
        paths.append((rel, page + 1, pdf.emphasis(page, y0, y1)))
    return paths


TOTAL_RE = re.compile(r"\[Total:\s*\d+\]")


def qp_ranges(qp):
    """Page span (0-based, inclusive) per question number from the "[Total: n]" markers.

    Question n runs from the page holding marker n-1 (or page 1, after the cover) to the page holding marker n.
    """
    ends = []
    for i, pg in enumerate(qp.pages):
        ends += [i] * len(TOTAL_RE.findall(pg.extract_text() or ""))
    spans = {}
    for n, end in enumerate(ends, start=1):
        spans[str(n)] = (max(1, ends[n - 2]) if n > 1 else 1, end)
    return spans


def qp_pages(qp, qno, out_dir, dpi, cache):
    if qno in cache:
        return cache[qno]
    if "spans" not in cache:
        cache["spans"] = qp_ranges(qp)
    span = cache["spans"].get(qno)
    pages = (
        [
            i
            for i in range(span[0], span[1] + 1)
            if "BLANK PAGE" not in (qp.pages[i].extract_text() or "")
        ][:3]
        if span
        else []
    )
    paths = []
    (out_dir / "qp").mkdir(exist_ok=True)
    for n, i in enumerate(pages):
        rel = f"qp/{qno}.{n + 1}.png"
        qp.pages[i].to_image(resolution=dpi).save(out_dir / rel)
        paths.append((rel, i + 1))
    cache[qno] = paths
    return paths


def build_one(stem, data, args, scan, ai_ids, overlay_ids):
    out = args.out / stem
    out.mkdir(parents=True, exist_ok=True)
    qs = leaves(data)
    hits = scan.scan_scheme(stem, data)
    ms_pdf = args.pdfs / f"{stem}.pdf"
    scheme_hits = scan.scan_pdf(stem, data, ms_pdf) if ms_pdf.exists() else []
    by_leaf = {}
    for h in hits:
        by_leaf.setdefault(h.qid, []).append(h)
    pdf = Pdf(ms_pdf) if ms_pdf.exists() else None
    loc = locate(pdf, qs) if pdf else {}
    order = [q["id"] for q in qs]
    m = re.match(r"(\d{4})_([msw]\d\d)_ms_(\d+)", stem)
    qp_path = args.pdfs / f"{m[1]}_{m[2]}_qp_{m[3]}.pdf" if m else None
    qp = None
    if qp_path and qp_path.exists():
        import pdfplumber

        qp = pdfplumber.open(qp_path)
    qp_cache = {}
    rows = []
    md = [f"# Packet {stem}", ""]
    meta = data["metadata"]
    md += [
        f"- scheme JSON: {args.schemes / (stem + '.json')}",
        f"- mark scheme PDF: {ms_pdf}",
        f"- question paper PDF: {qp_path if qp else 'not found'}",
        f"- {meta.get('subject')} paper {meta.get('paper_number')}{meta.get('paper_variant')} "
        f"{meta.get('session_month')} {meta.get('session_year')}, maximum_mark {meta.get('maximum_mark')}, "
        f"{len(qs)} leaves",
    ]
    if data.get("paper_selection"):
        md.append(f"- paper_selection: {json.dumps(data['paper_selection'])}")
    if scheme_hits:
        md += ["", "## Scheme-level scan flags (PDF side)"]
        md += [f"- {h.rule}: {h.detail}" for h in scheme_hits]
    md.append("")
    for q in qs:
        qid = q["id"]
        flags = by_leaf.get(qid, [])
        why = reasons(q, flags, qid in ai_ids, qid in overlay_ids)
        sampled = hashlib.sha1(f"{stem}:{qid}".encode()).digest()[0] % 4 == 0
        mode = "CHECK" if why else ("CHECK (sample 25%)" if sampled else "plain, not sampled")
        pts = q.get("answer_points") or []
        ids = []
        rule = q.get("scoring_rule")
        rendered = fmt_rule(rule["root"], ids) if rule else None
        crops = (
            crops_for(pdf, loc, order, qid, out, args.dpi)
            if pdf and mode.startswith("CHECK")
            else []
        )
        qpp = []
        if (
            qp
            and mode.startswith("CHECK")
            and (
                "table/tick/diagram-like" in why
                or re.search(
                    r"(?i)fig|table|graph|supervisor", " ".join(p.get("point", "") for p in pts)
                )
            )
        ):
            qpp = qp_pages(qp, re.match(r"\d+", qid)[0], out, args.dpi, qp_cache)
        md += [f"## {qid} ({q.get('marks')} marks) [{mode}]", ""]
        md.append(f"- why: {', '.join(why) if why else 'plain leaf'}")
        for h in flags:
            md.append(f"- SCAN {h.rule}: {h.detail}")
        if not pts and not q.get("mcq_answer"):
            md.append("- no answer points")
        for p in pts:
            fl = point_flags(p)
            md.append(
                f"- {p['id']} ({p.get('marks')}){' [' + '; '.join(fl) + ']' if fl else ''}: {p.get('point')!r}"
            )
        if rendered:
            md.append(f"- RULE: {rendered}")
        for k in GUIDE:
            if q.get(k):
                md.append(f"- {k}: {q[k]!r}")
        if q.get("mcq_answer"):
            md.append(f"- mcq_answer: {q['mcq_answer']}")
        required = {norm(w) for p in pts for w in (p.get("underlined_required") or [])}
        for rel, page, (under, bold) in crops:
            md.append(f"- ![PDF p{page}]({rel})")
            if under or bold:
                lost = [w for w in under + bold if norm(w) not in required]
                md.append(
                    f"  - PDF emphasis in this strip (auto-detected, noisy): underlined {under}, bold {bold};"
                    f" not in underlined_required: {lost}"
                )
        if not crops and mode.startswith("CHECK") and pdf:
            md.append("- (leaf not located in the PDF text: open the PDF at the question number)")
        for rel, page in qpp:
            md.append(f"- ![QP p{page}]({rel})")
        md.append("")
        rows.append(
            {
                "qid": qid,
                "marks": q.get("marks"),
                "mode": mode,
                "why": why,
                "scan": [h.rule for h in flags],
                "crops": [c[0] for c in crops],
                "emphasis": [c[2] for c in crops],
                "qp": [c[0] for c in qpp],
            }
        )
    (out / "packet.md").write_text("\n".join(md), encoding="utf-8")
    (out / "packet.json").write_text(
        json.dumps({"stem": stem, "leaves": rows}, indent=1), encoding="utf-8"
    )
    todo = [r["qid"] for r in rows if r["mode"].startswith("CHECK")]
    (out / "verdicts.template.jsonl").write_text(
        "".join(
            json.dumps({"qid": qid, "verdict": "", "note": "", "misgraded": ""}) + "\n"
            for qid in todo
        ),
        encoding="utf-8",
    )
    return {
        "stem": stem,
        "leaves": len(rows),
        "check_full": sum(1 for r in rows if r["why"]),
        "check_sample": sum(1 for r in rows if not r["why"] and r["mode"].startswith("CHECK")),
        "scan_flags": sum(len(r["scan"]) for r in rows) + len(scheme_hits),
        "located": sum(1 for r in rows if r["crops"]),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--schemes", type=Path, required=True)
    ap.add_argument("--pdfs", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--stems")
    ap.add_argument("--stems-file", type=Path)
    ap.add_argument("--ai-cells", type=Path)
    ap.add_argument("--overlays", type=Path)
    ap.add_argument("--scan-script", default=DEFAULT_SCAN)
    ap.add_argument("--dpi", type=int, default=110)
    args = ap.parse_args()
    scan = load_scan(args.scan_script)
    stems = (
        args.stems.split(",")
        if args.stems
        else (
            args.stems_file.read_text().split()
            if args.stems_file
            else sorted(p.stem for p in args.schemes.glob("*.json"))
        )
    )
    ai = json.loads(args.ai_cells.read_text())["schemes"] if args.ai_cells else {}
    ov = json.loads(args.overlays.read_text()) if args.overlays else {}
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "VERIFIER-INSTRUCTIONS.md").write_text(INSTRUCTIONS, encoding="utf-8")
    index = []
    for stem in stems:
        data = json.loads((args.schemes / f"{stem}.json").read_text(encoding="utf-8"))
        ai_ids = {c["question_id"] for c in ai.get(stem, [])}
        index.append(build_one(stem, data, args, scan, ai_ids, set(ov.get(stem, []))))
        print(index[-1], file=sys.stderr)
    (args.out / "index.json").write_text(json.dumps(index, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
