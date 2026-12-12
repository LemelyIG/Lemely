# ruff: noqa
# mypy: ignore-errors
# Overlay builder for this unit; strings are verbatim mark-scheme text.
"""Tiny builder for l8r-overlay-1 entries (0580 2023+ u2). Offline; no model calls.

Usage in a per-stem builder:
    from ovhelp import Stem, P, best, tot, pt
    S = Stem("0580_m23_ms_42")
    S.leaf("1a_i", marks=1, page=3, printed="...", points=[P("Answer text", 1, "B")])
    S.leaf("1c", marks=3, page=3, printed="...",
           points=[P("56000 nfww", 3), P("method row", 2, "M"), P("first step", 1, "M")],
           rule=best("p1", "p2", "p3"),            # ids are p1.. in the order given
           tests=[(["p2"], 2)])
    S.leaf("12a", marks=2, page=15, parent="12", create=True, ...)   # leaf the det run lost
    S.write()
A leaf with one point and marks == point marks needs no rule. Every leaf gets the test
"all points awarded -> marks"; add your own for the partial routes.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
UNIT = HERE.parent
DET = UNIT / "det-run"
OUT = UNIT / "overlays"
PDF_DIR = Path("/tmp/pdfs2")
PARTIAL = UNIT / "det-partial"
REPO = Path("/tmp/w0580b")

_CLEAR = {
    "rejected_answers": [],
    "ignored_answers": [],
    "notes": None,
    "scoring_rule": None,
    "plot_requirements": None,
    "drawing_criteria": None,
    "select_count": None,
    "penalty_rules": None,
}


def canon_sha(obj) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def _walk(qs):
    for q in qs:
        yield q
        yield from _walk(q.get("parts") or [])


def P(text, marks, mt=None, *, accept=None, condition=None, alt=False, tolerance=None):
    d = {"point": text, "marks": marks}
    if mt:
        d["math_mark_type"] = mt
    if accept:
        d["accept"] = list(accept)
    if condition:
        d["condition"] = condition
    if alt:
        d["is_alternative"] = True
    if tolerance:
        d["tolerance"] = tolerance
    return d


def pt(pid):
    return {"kind": "point", "point_id": pid}


def _n(x):
    return pt(x) if isinstance(x, str) else x


def tot(*kids, cap=None):
    d = {"kind": "sum", "children": [_n(k) for k in kids]}
    if cap is not None:
        d["cap"] = cap
    return d


def best(*kids):
    return {"kind": "best", "children": [_n(k) for k in kids]}


class Stem:
    def __init__(self, stem):
        self.stem = stem
        self.det_path = DET / f"{stem}.json"
        if not self.det_path.exists():  # det parse failed: partial tree from parse_with_refusals
            self.det_path = PARTIAL / f"{stem}.json"
        self.det = json.loads(self.det_path.read_text())
        self.leaf_list = [q for q in _walk(self.det["questions"]) if not q.get("parts")]
        self.leaves = {q["id"]: q for q in self.leaf_list}
        self.used = set()
        self.entries = []
        self.seen = set()

    def leaf(
        self,
        qid,
        marks,
        page,
        printed,
        points,
        rule=None,
        notes=None,
        tests=(),
        parent=None,
        create=False,
        status="ok",
        doubts=(),
        rejected=(),
        ignored=(),
        cls="hand-rewrite",
        selector=None,
    ):
        assert qid not in self.seen, qid
        self.seen.add(qid)
        aps = []
        for i, p in enumerate(points, 1):
            ap = {"id": f"p{i}"}
            ap.update(p)
            aps.append(ap)
        rep = dict(_CLEAR)
        rep.update({"answer_points": aps, "marks": marks})
        if rule is not None:
            rep["scoring_rule"] = {"version": 1, "root": rule}
        elif len(aps) > 1 or aps[0]["marks"] != marks:
            # several points without a rule: a capped sum
            rep["scoring_rule"] = {"version": 1, "root": tot(*[a["id"] for a in aps], cap=marks)}
        if notes:
            rep["notes"] = notes
        rep["rejected_answers"] = list(rejected)
        rep["ignored_answers"] = list(ignored)
        cands = [q for q in self.leaf_list if q["id"] == qid]
        if selector:
            cands = [
                q
                for q in cands
                if ("marks" not in selector or q["marks"] == selector["marks"])
                and (
                    "text_startswith" not in selector
                    or (q["answer_points"] or [{}])[0]
                    .get("point", "")
                    .startswith(selector["text_startswith"])
                )
            ]
        assert len(cands) <= 1, f"{qid}: {len(cands)} det leaves match; give selector="
        base = cands[0] if cands else None
        if base is not None:
            self.used.add(id(base))
        if create:
            assert base is None, f"{qid} exists in det; use replace"
            assert parent, "create needs parent"
        else:
            assert base is not None, f"{qid} not a det leaf"
            parent = base["parent_id"]
        tl = [{"awarded": [a["id"] for a in aps], "expect": marks}]
        tl += [{"awarded": list(a), "expect": e} for a, e in tests]
        self.entries.append(
            {
                "question_id": qid,
                "class": cls,
                "mode": "replace_leaf",
                "base_source": None if create else str(self.det_path.relative_to(REPO)),
                "base_leaf_sha256": None if create else canon_sha(base),
                "base_state": "det leaf missing (lost into a neighbour)"
                if create
                else "det leaf rewritten from the printed page",
                "parent_id": parent,
                "leaf_marks": marks,
                "pdf_page": page,
                "printed_text": printed,
                "replace": rep,
                "doubts": list(doubts),
                "status": status,
                "tests": tl,
            }
        )
        if selector:
            self.entries[-1]["selector"] = dict(selector)

    def write(self):
        missing = [f"{q['id']}({q['marks']})" for q in self.leaf_list if id(q) not in self.used]
        pdf = PDF_DIR / f"{self.stem}.pdf"
        doc = {
            "format": "l8r-overlay-1",
            "stem": self.stem,
            "ms_pdf": f"{self.stem}.pdf",
            "ms_pdf_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
            "entries": self.entries,
        }
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / f"{self.stem}.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
        tot_marks = sum(e["leaf_marks"] for e in self.entries)
        print(
            f"{self.stem}: {len(self.entries)} entries, {tot_marks} marks; det leaves not overlaid: {missing}"
        )
        # validate each entry like assemble.validate_leaf
        sys.path.insert(0, str(REPO))
        from lemely.core.loose_schemas import Question
        from lemely.core.scoring_rules import attainable, evaluate_scoring_rule

        bad = 0
        for e in self.entries:
            base = self.leaves.get(e["question_id"]) or {
                "id": e["question_id"],
                "parent_id": e["parent_id"],
                "marks": e["leaf_marks"],
                "type": "recall",
            }
            new = json.loads(json.dumps(base))
            new.update(json.loads(json.dumps(e["replace"])))
            try:
                m = Question.model_validate(new)
                if m.scoring_rule is not None:
                    pm = {p.id: p.marks for p in m.answer_points}
                    att = attainable(m.scoring_rule.root, pm)
                    assert att == m.marks, f"attainable {att} != {m.marks}"
                    for t in e["tests"]:
                        got = evaluate_scoring_rule(
                            m.scoring_rule, pm, set(t["awarded"]), maximum_marks=m.marks
                        )
                        assert got == t["expect"], f"test {t} got {got}"
                else:
                    assert sum(p.marks for p in m.answer_points) >= m.marks
            except Exception as ex:  # noqa: BLE001
                bad += 1
                print("  INVALID", e["question_id"], str(ex)[:300])
        print(f"  validation: {bad} invalid")
