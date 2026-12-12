"""Tiny builder for l8r-overlay-1 files (create-mode entries for det-refused cells).

pt(id, text, marks=1, **extra) -> answer point dict
P(id) / S(*children, cap=None) / B(*children) -> scoring nodes
entry(...) -> one overlay entry;  write(stem, entries) -> overlays/<stem>.json
"""
import hashlib, json, os
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
PDF_DIR = Path(os.environ.get("SP_PDFS", "/home/user/work/pdfs"))


def pt(pid, text, marks=1, **extra):
    d = {"id": pid, "point": text, "marks": marks}
    d.update(extra)
    return d


def P(pid):
    return {"kind": "point", "point_id": pid}


def S(*children, cap=None):
    d = {"kind": "sum", "children": list(children)}
    if cap is not None:
        d["cap"] = cap
    return d


def B(*children):
    return {"kind": "best", "children": list(children)}


def entry(qid, parent, marks, page, printed, points, rule=None, notes="", tests=(), status="ok", doubts=(), cls="unmarked_rows", base_sha=None, base_state=None):
    rep = {"answer_points": points, "marks": marks, "notes": notes}
    if rule is not None:
        rep["scoring_rule"] = {"version": 1, "root": rule}
    return {
        "question_id": qid,
        "class": cls,
        "mode": "replace_leaf",
        "base_source": None,
        "base_leaf_sha256": base_sha,
        "base_state": base_state or "det refusal (parse_with_refusals: unmarked_rows); overlay creates the refused leaf",
        "parent_id": parent,
        "leaf_marks": marks,
        "pdf_page": page,
        "printed_text": printed,
        "replace": rep,
        "doubts": list(doubts),
        "status": status,
        "tests": [{"awarded": list(a), "expect": e} for a, e in tests],
    }


def write(stem, entries):
    pdf = PDF_DIR / f"{stem}.pdf"
    doc = {
        "format": "l8r-overlay-1",
        "stem": stem,
        "ms_pdf": f"{stem}.pdf",
        "ms_pdf_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
        "entries": entries,
    }
    out = HERE / "overlays" / f"{stem}.json"
    out.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print("wrote", out, len(entries), "entries")


def rename(qid, new_id, first_point, base_sha, page, printed, why):
    """Fix a misprinted question label: the det leaf `qid` whose first point starts with
    `first_point` (a duplicate id in the printed scheme) gets id `new_id`; nothing else changes."""
    return {
        "question_id": qid,
        "class": "misprinted_label",
        "mode": "replace_leaf",
        "selector": {"is_leaf_without_parts": True, "text_startswith": first_point},
        "base_source": None,
        "base_leaf_sha256": base_sha,
        "base_state": "det leaf parsed under a duplicated printed label",
        "pdf_page": page,
        "printed_text": printed,
        "replace": {"id": new_id},
        "doubts": [],
        "status": "ok",
        "tests": [],
        "why": why,
    }
