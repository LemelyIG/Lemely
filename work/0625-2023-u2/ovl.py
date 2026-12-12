"""Helpers for writing l8r-overlay-1 entries for unit 0625 2023+ u2 (read-only pipeline at /tmp/pipe)."""

import copy
import json
import sys
from pathlib import Path

sys.path.insert(0, "/tmp/pipe/tools/scheme_pipeline")
import splicelib as sl

DET = Path("/tmp/u2/det")
PDF = Path("/tmp/u2/pdf")
OUT = Path("/tmp/u2/work/overlays")
URL = "https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/{}.pdf"
SUB = (
    "Subscripts: digits and lower-case letters as Unicode subscripts (d₁, hₒ); capital-letter "
    "subscripts written straight after the symbol (θA, RB, hO)."
)
CLASSES = {
    "C3": "emphasis recorded in notes",
    "C4": "lead-in header repeated on every row",
    "C5": "lost subscript / superscript / spacing restored",
    "C10": "multi-mark single point split per mark",
    "C11": "scoring rule added or corrected (cap / best / OR routes)",
    "C12": "leaf structure restored (det merged printed parts)",
}


def U(*ph):
    return "Underlined in the printed scheme: " + "; ".join(f"‘{p}’" for p in ph) + "."


def B(*ph):
    return "Bold in the printed scheme: " + "; ".join(f"‘{p}’" for p in ph) + "."


def det_leaf(stem, qid):
    det = json.loads((DET / f"{stem}.json").read_text())
    for q in sl.walk(det["questions"]):
        if q["id"] == qid and sl.is_leaf(q):
            return q
    raise KeyError((stem, qid))


def point(pid, text, marks=1, template=None, **kw):
    """A full answer point dict (copied from a det point so every field is present)."""
    p = (
        copy.deepcopy(template)
        if template
        else {
            "marks_defaulted": False,
            "math_mark_type": None,
            "is_alternative": False,
            "is_optional": False,
            "owtte": False,
            "avp": False,
            "accept": [],
            "required_with": None,
            "underlined_required": [],
            "tolerance": None,
            "condition": None,
            "is_correct": None,
            "calculated_answer": None,
        }
    )
    p.update(id=pid, point=text, marks=marks)
    p.update(kw)
    return p


def entry(stem, qid, cls, page, replace, tests=(), doubts=(), status="ok"):
    """replace: dict of leaf fields to replace (answer_points, scoring_rule, notes, marking_guidance...)."""
    leaf = det_leaf(stem, qid)
    new = copy.deepcopy(leaf)
    new.update(copy.deepcopy(replace))
    sys.path.insert(0, "/tmp/devw")
    import importlib

    asm = importlib.import_module("assemble")
    err = asm.validate_leaf(new, list(tests))
    assert err is None, (stem, qid, err)
    return {
        "question_id": qid,
        "class": cls,
        "mode": "replace_leaf",
        "base_source": f"work/0625-2023-u2/det-run/{stem}.json",
        "base_leaf_sha256": sl.canon_sha(leaf),
        "base_state": "det parsed (DeterministicMarkSchemeParser, develop 82b808d7; det code unchanged at d3672d2e)",
        "parent_id": leaf["parent_id"],
        "leaf_marks": leaf["marks"],
        "pdf_page": page,
        "printed_text": None,
        "replace": replace,
        "doubts": list(doubts),
        "status": status,
        "tests": list(tests),
        "checked": "printed page image + pdftotext -layout",
    }


def write(stem, entries):
    doc = {
        "format": "l8r-overlay-1",
        "stem": stem,
        "ms_pdf": URL.format(stem),
        "ms_pdf_sha256": sl.sha_file(PDF / f"{stem}.pdf"),
        "conventions": SUB,
        "classes": CLASSES,
        "entries": entries,
    }
    (OUT / f"{stem}.json").write_text(
        json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(stem, len(entries), "entries")
