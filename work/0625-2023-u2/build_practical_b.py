"""Overlay entries for four IGCSE Physics practical (Paper 5 / 6) mark schemes:
0625_w24_ms_61, 0625_w24_ms_63, 0625_m25_ms_52, 0625_m25_ms_62.
Each entry was checked against the rendered printed page (pdftoppm -r 110, zoomed at 300 dpi where a
subscript was in doubt) and pdftotext -layout. Pattern: /tmp/u625/scripts/build_overlays.py.
"""

import copy
import sys

sys.path.insert(0, "/tmp/u2/scripts")
sys.path.insert(0, "/tmp/pipe/tools/scheme_pipeline")
import ovl
from ovl import B, U, entry, point


def P(i):
    return {"kind": "point", "point_id": i}


def S(*c, cap=None):
    n = {"kind": "sum", "children": list(c)}
    if cap is not None:
        n["cap"] = cap
    return n


def R(root):
    return {"version": 1, "root": root}


def T(aw, n):
    return {"awarded": list(aw), "expect": n}


def Up(*pairs):
    """Underlines tied to point ids: Up(('and', 'p3'), ('and', 'p4'))."""
    return (
        "Underlined in the printed scheme: " + "; ".join(f"‘{t}’ ({pid})" for t, pid in pairs) + "."
    )


def fix(stem, qid, page, cls, text=None, leadin=None, notes=None, doubts=()):
    """Text fixes / lead-in repetition / notes on the det points (ids and marks unchanged)."""
    leaf = ovl.det_leaf(stem, qid)
    pts = copy.deepcopy(leaf["answer_points"])
    for pid, t in (text or {}).items():
        hit = [p for p in pts if p["id"] == pid]
        assert len(hit) == 1, (stem, qid, pid)
        hit[0]["point"] = t
    old_notes = leaf.get("notes")
    if leadin:
        head = leadin.strip()
        for p in pts:
            t = p["point"]
            if t.lower().startswith(head.lower()):
                t = t[len(head) :].lstrip()
            t = t.lstrip("•").strip()
            p["point"] = leadin + t
        if old_notes and old_notes.strip().rstrip(":").lower() == head.rstrip(":").lower():
            old_notes = None
    new_notes = old_notes
    if notes:
        new_notes = ((old_notes + "\n") if old_notes else "") + notes
    rep = {}
    if pts != leaf["answer_points"]:
        rep["answer_points"] = pts
    if new_notes != leaf.get("notes"):
        rep["notes"] = new_notes
    assert rep, (stem, qid, "no change")
    assert sum(p["marks"] for p in pts) == leaf["marks"], (stem, qid)
    return entry(stem, qid, cls, page, rep, doubts=doubts)


def pool(stem, qid, page, items, cap, notes):
    """A multi-mark single point listing separately creditable items: one 1-mark point per item,
    summed with a cap (printed 'Two ... from:').
    """
    leaf = ovl.det_leaf(stem, qid)
    assert (
        len(leaf["answer_points"]) == 1
        and leaf["answer_points"][0]["marks"] == cap == leaf["marks"]
    )
    tpl = leaf["answer_points"][0]
    ids = [f"p{i + 1}" for i in range(len(items))]
    pts = [point(pid, t, 1, template=tpl, is_alternative=False) for pid, t in zip(ids, items)]
    rule = R(S(*[P(i) for i in ids], cap=cap))
    tests = [T([], 0), T(ids[:1], 1), T(ids[-1:], 1), T(ids[:2], 2), T(ids[-2:], 2), T(ids, cap)]
    rep = {"answer_points": pts, "scoring_rule": rule, "notes": notes}
    return entry(stem, qid, "C10", page, rep, tests)


# ------------------------------------------------------------------ 0625_w24_ms_61
def w24_61():
    s = "0625_w24_ms_61"
    return [
        fix(s, "1a", 5, "C5", text={"p2": "T² = 3.65 (3.6481)"}),
        fix(
            s,
            "1b",
            5,
            "C5",
            text={
                "p1": "T and T² values present for 45cm, AND T² both quoted to 3 OR both quoted to 4 significant figures"
            },
        ),
        fix(s, "1c", 5, "C5", text={"p2": "T² in s²"}),
        fix(s, "2c", 6, "C4", leadin="Graph: "),
        fix(s, "3b", 7, "C3", notes=Up(("screen", "p1"))),
    ]


# ------------------------------------------------------------------ 0625_w24_ms_63
def w24_63():
    s = "0625_w24_ms_63"
    return [
        fix(s, "1a_i", 5, "C5", text={"p1": "θR = 22(°C )"}),
        fix(
            s,
            "1b",
            5,
            "C5",
            text={
                "p1": "source of inaccuracy e.g:\n75 cm³ difficult to estimate with large graduations on beakers"
            },
        ),
        fix(s, "1d", 5, "C3", notes=B("one")),
        fix(s, "1e", 5, "C3", notes=Up(("with", "p2"))),
        fix(s, "2b", 6, "C5", text={"p1": "V₀ = 3.2(V)"}),
        fix(s, "2d", 6, "C4", leadin="graph: ", notes=Up(("and", "p3"), ("and", "p4"))),
        fix(s, "2e_i", 6, "C3", notes=U("and", "on graph")),
        fix(s, "3a_ii", 7, "C5", text={"p1": "θ₁ = 15°±1°"}),
        fix(
            s,
            "3b_ii",
            7,
            "C5",
            text={
                "p1": "separation not suitable\nand pin separation should be as large as possible / pin separation is too small / owtte"
            },
            notes=U("and"),
        ),
        fix(s, "3d_i", 7, "C3", notes=U("and")),
        fix(s, "3d_ii", 7, "C3", notes=U("and")),
        fix(s, "3e_ii", 7, "C3", notes=Up(("with", "p2"))),
        fix(s, "3f", 7, "C3", notes=B("one")),
        fix(
            s,
            "4",
            8,
            "C3",
            notes="Underlined in the printed scheme: MP1 ‘and’ (both, ‘stopwatch and metre ruler and protractor’); "
            "MP7 ‘and’ (‘repeat each measurement and take average’).",
        ),
    ]


# ------------------------------------------------------------------ 0625_m25_ms_52
def m25_52():
    s = "0625_m25_ms_52"
    return [
        fix(s, "1b", 6, "C3", notes=B("One")),
        fix(s, "1c", 6, "C4", leadin="graph: ", notes=Up(("and", "p3"), ("and", "p4"))),
        fix(
            s,
            "1e",
            6,
            "C5",
            text={
                "p1": "lX present and lines / mark on graph to show how value used to find mX",
                "p2": "mX in range 295 g to 365 g",
            },
        ),
        fix(s, "2c", 7, "C3", notes=Up(("over 180 s", "p2"), ("values", "p2"))),
        fix(s, "2d_i", 7, "C5", text={"p1": "x₂ < x₁ (from correct calculation)"}),
        fix(s, "2e", 7, "C5", text={"p1": "comparison of their x₁ and x₂"}),
        fix(s, "3b", 7, "C5", text={"p1": "pin separation ⩾ 5.0 cm"}),
        fix(s, "3c_i", 7, "C3", notes=U("and")),
        fix(s, "3e", 8, "C3", notes=B("One")),
        fix(
            s,
            "4",
            9,
            "C3",
            notes="Underlined in the printed scheme: MP6 ‘if’ (‘to see if change in length produces change in resistance’); "
            "MP7 ‘and’ (‘repeat for each length and take average’).",
        ),
    ]


# ------------------------------------------------------------------ 0625_m25_ms_62
def m25_62():
    s = "0625_m25_ms_62"
    return [
        pool(
            s,
            "1a",
            6,
            [
                "reading viewed perpendicularly",
                "ruler close to spring",
                "use of set-square / short ruler to measure length of spring",
                "use of set-square to check ruler is vertical",
                "use of horizontal marker",
            ],
            2,
            "Printed as one 2-mark row ‘Two techniques from:’ followed by the five techniques; one mark per technique, "
            "two marks in total.\n" + B("Two"),
        ),
        fix(s, "1b", 6, "C4", leadin="graph: ", notes=Up(("and", "p3"), ("and", "p4"))),
        fix(
            s,
            "1d_i",
            6,
            "C5",
            text={"p1": "lₓ = 10.0 cm"},
            notes=U("10.0 cm"),
            doubts=[
                "The scheme prints the subscript as a small lower-case x (pdftotext ‘lx’); the question paper "
                "names the quantity lX (object X) and 1(d)(ii) prints mX. Kept as printed."
            ],
        ),
        fix(s, "1d_ii", 6, "C5", text={"p2": "mX in range 180 g to 240 g"}),
        fix(s, "1e", 6, "C3", notes=U("and")),
        fix(s, "2a_i", 7, "C5", text={"p1": "θR = 21(°C)"}),
        fix(s, "2c", 7, "C3", notes=Up(("over 180 s", "p2"), ("values", "p2"))),
        fix(s, "2d_i", 7, "C5", text={"p1": "x₁ = 0.067 and x₂ = 0.044"}),
        fix(
            s, "2e", 7, "C5", text={"p1": "comparison of their x₁ and x₂"}, notes=Up(("and", "p2"))
        ),
        fix(
            s,
            "2f_ii",
            7,
            "C3",
            notes="Underlined in the printed scheme: the ‘s’ of ‘rates’ (plural: both cooling rates).",
        ),
        fix(
            s,
            "3b_ii",
            8,
            "C5",
            text={
                "p1": "not a suitable distance apart / owtte\nand pin separation should be as large as possible / pin separation is too small / owtte"
            },
            notes=U("and"),
        ),
        fix(s, "3d_i", 8, "C3", notes=U("and")),
        pool(
            s,
            "3e",
            8,
            [
                "draw thin rays / draw thin lines / use sharp pencil",
                "look at base of pins / keep pins vertical",
                "use thin pins",
                "ensure pins are as far apart as possible",
            ],
            2,
            "Printed as one 2-mark row ‘Two valid techniques from:’ followed by the four techniques; one mark per "
            "technique, two marks in total.\n" + B("Two"),
        ),
        fix(
            s,
            "4",
            9,
            "C3",
            notes="Underlined in the printed scheme: MP6 ‘if’ (‘to see if change in length produces change in resistance’); "
            "MP7 ‘and’ (‘repeat for each length and take average’).",
        ),
    ]


if __name__ == "__main__":
    for stem, fn in [
        ("0625_w24_ms_61", w24_61),
        ("0625_w24_ms_63", w24_63),
        ("0625_m25_ms_52", m25_52),
        ("0625_m25_ms_62", m25_62),
    ]:
        ovl.write(stem, fn())
