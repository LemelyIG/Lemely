#!/usr/bin/env python
"""Lane V verifier packet for ONE mark scheme (plan 3.2).

    .venv/bin/python -I scripts/scheme_pipeline/verify/make_packets.py <scheme.json> --pdf <ms.pdf> [--qp <qp.pdf>] --out <dir>
        [--verdict-file F] [--ai-cells corpus/ai-read-cells.json] [--overlays overlays.json]
        [--seed 477] [--frac 0.25] [--dpi 110] [--check-all] [--force]

Writes <dir>/packet.md (instructions, selection table, every leaf with its crops), expected.json (the leaves that
need a verdict line), selection.json (why each leaf was included, what was skipped), leaves/<stem>__<qid>.json,
crops/*.png (MS page strips; whole page when the leaf is not located), qp/*.png (question-paper pages where the
leaf refers to a figure or table). Verdicts go to --verdict-file (default <dir>/verdict.jsonl).

Selection (plan 3.2): 100 % of high-risk leaves, a fixed-seed random 25 % of the plain ones (--check-all: 100 %).
No model calls, no network, no database; it never reads environment variables or e-mail addresses.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import packetlib as L  # noqa: E402


def load_scan():
    spec = importlib.util.spec_from_file_location("scheme_defect_scan", L.SCAN_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def scheme_entries(
    stem,
    data,
    doc,
    qpc,
    out_dir,
    dpi,
    scan,
    ai_ids,
    ov_ids,
    seed,
    frac,
    check_all=False,
    only=None,
    locate_data=None,
    mode_override=None,
):
    """Entries (dicts for packetlib.leaf_section) for one scheme.

    only: restrict to these qids (calibration); locate_data: scheme to locate leaves with when `data` carries
    injected text that no longer matches the PDF; mode_override: {qid: mode} forces inclusion.
    Returns (entries, skipped, scheme_flags, key_pages).
    """
    qs = L.leaves(data)
    mcq = L.is_mcq(data, qs)
    by_leaf = {}
    for h in scan.scan_scheme(stem, data, all_subjects=True):
        by_leaf.setdefault(h.qid, []).append((h.rule, h.detail))
    scheme_flags = []
    if doc is not None:
        try:
            scheme_flags = [(h.rule, h.detail) for h in scan.scan_pdf(stem, data, doc.path)]
        except Exception as exc:  # the scan must never block a packet
            scheme_flags = [("scan_pdf", f"failed: {exc!r}")]
    why = {
        q["id"]: (
            []
            if mcq
            else L.risk_reasons(q, by_leaf.get(q["id"]), q["id"] in ai_ids, q["id"] in ov_ids)
        )
        for q in qs
    }
    mode = L.select(stem, qs, why, seed, frac, check_all)
    if mode_override:
        for qid, m in mode_override.items():
            mode[qid] = m
    order = [q["id"] for q in qs]
    loc = {}
    if doc is not None and not mcq:
        loc = L.locate_leaves(doc, L.leaves(locate_data or data))
    entries, skipped = [], []
    for q in qs:
        qid = q["id"]
        if (only is not None and qid not in only) or mode[qid] == "skipped":
            if only is None:
                skipped.append((stem, qid, q.get("marks")))
            continue
        crops = []
        if doc is not None and not mcq:
            crops = L.leaf_crops(doc, loc, order, stem, qid, out_dir, dpi)
        qpp = []
        text = " ".join(p.get("point") or "" for p in q.get("answer_points") or [])
        if (
            qpc is not None
            and not mcq
            and ("tables/ticks/diagrams" in why[qid] or L.QP_WORDS.search(text))
        ):
            qpp = qpc.pages(L.re.match(r"\d+", qid)[0], out_dir, stem, dpi)
        entries.append(
            {
                "stem": stem,
                "leaf": q,
                "mode": mode[qid],
                "why": why[qid],
                "flags": by_leaf.get(qid, []),
                "crops": crops,
                "qp": qpp,
                "leaf_file": f"leaves/{stem}__{qid}.json",
            }
        )
    key_pages = (
        L.mcq_pages(doc, out_dir, stem, dpi) if (mcq and doc is not None and entries) else None
    )
    return entries, skipped, scheme_flags, key_pages


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("scheme", type=Path)
    ap.add_argument("--pdf", type=Path, required=True)
    ap.add_argument("--qp", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--verdict-file", type=Path)
    ap.add_argument(
        "--ai-cells",
        type=Path,
        help='corpus/ai-read-cells.json: {"schemes": {stem: [{"question_id": ..}]}}',
    )
    ap.add_argument("--overlays", type=Path, help="json {stem: [qid, ...]} of hand-overlaid leaves")
    ap.add_argument("--seed", default="lane-v")
    ap.add_argument("--frac", type=float, default=0.25)
    ap.add_argument("--dpi", type=int, default=110)
    ap.add_argument(
        "--check-all",
        action="store_true",
        help="100 %% of plain leaves too (second-tier / full checks)",
    )
    ap.add_argument("--force", action="store_true", help="replace an existing packet directory")
    a = ap.parse_args()

    stem = a.scheme.stem
    data = json.loads(a.scheme.read_text(encoding="utf-8"))
    out = a.out.resolve()
    if (out / "packet.md").exists():
        if not a.force:
            sys.exit(f"{out} already holds a packet; use --force")
        L.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    verdict_file = (a.verdict_file or out / "verdict.jsonl").resolve()

    ai_ids = set()
    if a.ai_cells:
        cells = json.loads(a.ai_cells.read_text(encoding="utf-8")).get("schemes", {})
        ai_ids = {c["question_id"] for c in cells.get(stem, [])}
    ov_ids = set()
    if a.overlays:
        ov_ids = set(json.loads(a.overlays.read_text(encoding="utf-8")).get(stem, []))

    scan = load_scan()
    doc = L.Doc(a.pdf)
    qpc = L.QpCache(a.qp) if a.qp else None
    entries, skipped, scheme_flags, key_pages = scheme_entries(
        stem, data, doc, qpc, out, a.dpi, scan, ai_ids, ov_ids, a.seed, a.frac, a.check_all
    )
    meta = data["metadata"]
    qs = L.leaves(data)
    header = [
        f"- stem: `{stem}`",
        f"- scheme JSON: {a.scheme.resolve()}",
        f"- mark scheme PDF: {a.pdf.resolve()}",
        f"- question paper PDF: {a.qp.resolve() if a.qp else 'not given'}",
        f"- {meta.get('subject')} ({meta.get('subject_code')}) paper {meta.get('paper_number')}{meta.get('paper_variant')} "
        f"{meta.get('session_month')} {meta.get('session_year')}; maximum_mark {meta.get('maximum_mark')}; {len(qs)} leaves",
    ]
    if data.get("paper_selection"):
        header.append(f"- paper_selection: {json.dumps(data['paper_selection'])}")
    if L.is_mcq(data, qs):
        header.append(
            "- MCQ key in the JSON: "
            + " ".join(f"{q['id']}{q['mcq_answer']}" for q in qs)
            + "  (every question key is shown here; the sampled ones are listed below)"
        )
    L.write_packet(
        out,
        stem,
        header,
        entries,
        skipped,
        verdict_file,
        key_pages=key_pages,
        scheme_flags=scheme_flags,
    )
    n, size = L.dir_size(out)
    print(
        f"{stem}: {len(qs)} leaves, {len(entries)} to check "
        f"({sum(e['mode'] == 'high-risk' for e in entries)} high-risk, {sum(e['mode'] == 'sample' for e in entries)} sampled), "
        f"{len(skipped)} skipped; {n} files, {size / 1024:.0f} KiB -> {out}"
    )


if __name__ == "__main__":
    main()
