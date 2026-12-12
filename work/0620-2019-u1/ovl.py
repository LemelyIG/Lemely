"""Tiny builder for l8r-overlay-1 entries (create-leaf overlays for det-refused cells).

Each stem file in specs/ calls ``cell(...)`` per refused cell; ``write(stem)`` emits
overlays/<stem>.json. Point ids are p1..pn in the order given. A rule is the plain sum of the
points (capped at the leaf's marks when they exceed it) unless ``rule`` is given, built with
pt/S/B. Every leaf is checked later by assemble.py's validate_leaf (Question model,
attainable == marks, the entry's tests).
"""
import hashlib, json, pathlib

HERE = pathlib.Path(__file__).resolve().parent
PDFS = pathlib.Path("/tmp/u4/ws/pdfs")  # scratch copy of the printed MS (never committed)
PARTIAL = pathlib.Path("/tmp/u4/ws/cache/partial")  # det partial trees (scratch)
_ENTRIES: dict[str, list] = {}


def _walk(qs):
    for q in qs:
        yield q
        yield from _walk(q.get("parts") or [])


def pt(i):
    return {"kind": "point", "point_id": f"p{i}"}


def S(*children, cap=None):
    node = {"kind": "sum", "children": [c if isinstance(c, dict) else pt(c) for c in children]}
    if cap is not None:
        node["cap"] = cap
    return node


def B(*children):
    return {"kind": "best", "children": [c if isinstance(c, dict) else pt(c) for c in children]}


def P(text, marks=1, **extra):
    return (text, marks, extra)


def cell(stem, qid, parent, marks, page, printed, points, *, rule=None, notes=None, qtype="recall",
         rejected=(), ignored=(), tests=(), status="ok", doubts=(), cls="C10",
         base_state="det refusal: unmarked_rows (a multi-mark point over printed rows with no mark beside any row)",
         base_leaf=False, **leaf_extra):
    aps = []
    for i, (text, m, extra) in enumerate(points, 1):
        ap = {"id": f"p{i}", "point": text, "marks": m}
        ap.update(extra)
        aps.append(ap)
    if rule is None:
        total = sum(p["marks"] for p in aps)
        rule = S(*range(1, len(aps) + 1), cap=marks if total > marks else None)
    rep = {"type": qtype, "answer_points": aps, "scoring_rule": {"version": 1, "root": rule}, "marks": marks}
    if notes:
        rep["notes"] = notes
    if rejected:
        rep["rejected_answers"] = list(rejected)
    if ignored:
        rep["ignored_answers"] = list(ignored)
    rep.update(leaf_extra)
    full = [{"awarded": [a["id"] for a in aps], "expect": marks}]
    base_source = base_sha = None
    if base_leaf:  # replace a leaf det did emit (e.g. an empty leaf where the answer is a drawing)
        base_source = str(PARTIAL / f"{stem}.json")
        tree = json.loads((PARTIAL / f"{stem}.json").read_text())["questions"]
        hit = [q for q in _walk(tree) if q["id"] == qid and not q.get("parts")]
        base_sha = hashlib.sha256(json.dumps(hit[0], sort_keys=True, separators=(",", ":"),
                                             ensure_ascii=False).encode()).hexdigest()
    _ENTRIES.setdefault(stem, []).append({
        "question_id": qid, "class": cls, "mode": "replace_leaf", "base_source": base_source,
        "base_leaf_sha256": base_sha, "base_state": base_state, "parent_id": parent,
        "leaf_marks": marks, "pdf_page": page, "printed_text": printed, "replace": rep,
        "doubts": list(doubts), "status": status, "tests": full + [dict(awarded=list(a), expect=e) for a, e in tests],
    })


def write(stem):
    pdf = PDFS / f"{stem}.pdf"
    body = {"format": "l8r-overlay-1", "stem": stem, "ms_pdf": f"{stem}.pdf",
            "ms_pdf_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(), "entries": _ENTRIES[stem]}
    (HERE / "overlays" / f"{stem}.json").write_text(json.dumps(body, indent=1, ensure_ascii=False) + "\n")
    print(stem, len(_ENTRIES[stem]), "entries")
