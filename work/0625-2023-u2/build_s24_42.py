"""Overlay entries for 0625_s24_ms_42 (IGCSE Physics Paper 42, May/June 2024), checked against the
printed page images (pages 6-12) and pdftotext -layout.
"""

import sys

sys.path.insert(0, "/tmp/u2/scripts")
sys.path.insert(0, "/tmp/pipe/tools/scheme_pipeline")
import ovl
from ovl import U, entry, point

STEM = "0625_s24_ms_42"
E = []


def P(i):
    return {"kind": "point", "point_id": i}


def S(*c, cap=None):
    n = {"kind": "sum", "children": list(c)}
    if cap is not None:
        n["cap"] = cap
    return n


def BEST(*c):
    return {"kind": "best", "children": list(c)}


def R(root):
    return {"version": 1, "root": root}


def T(aw, n):
    return {"awarded": list(aw), "expect": n}


def pts(qid, spec):
    """spec: list of (pid, text, marks, template_pid). Copies the det point as template; clears
    is_alternative (the scoring rule now carries the structure, as in the house pattern).
    """
    leaf = ovl.det_leaf(STEM, qid)
    by = {p["id"]: p for p in leaf["answer_points"]}
    out = []
    for pid, text, marks, tpl in spec:
        out.append(point(pid, text, marks, template=by[tpl], is_alternative=False))
    return out


def calc(qid, page, texts, rule, tests, cls="C11"):
    """A/C calculation: keep the det points (ids, marks, mark letters), fix texts, add the rule."""
    leaf = ovl.det_leaf(STEM, qid)
    spec = [
        (p["id"], texts.get(p["id"], p["point"]), p["marks"], p["id"])
        for p in leaf["answer_points"]
    ]
    E.append(
        entry(
            STEM, qid, cls, page, {"answer_points": pts(qid, spec), "scoring_rule": R(rule)}, tests
        )
    )


def pool(qid, page, fixed, bullets, cap, notes, extra_tests=()):
    """fixed: list of (pid, text, marks, tpl) independent points; bullets: texts of an 'any N from' pool,
    each worth 1, summed with a cap.
    """
    leaf = ovl.det_leaf(STEM, qid)
    pool_tpl = leaf["answer_points"][-1]["id"]
    spec = list(fixed)
    start = len(fixed) + 1
    ids = [f"p{start + i}" for i in range(len(bullets))]
    spec += [(pid, b, 1, pool_tpl) for pid, b in zip(ids, bullets)]
    children = [P(p[0]) for p in fixed] + [S(*[P(i) for i in ids], cap=cap)]
    root = children[0] if len(children) == 1 else S(*children)
    if len(children) == 1:
        root = S(*[P(i) for i in ids], cap=cap)
    fixed_ids = [p[0] for p in fixed]
    tests = [
        T(fixed_ids + ids, leaf["marks"]),
        T(fixed_ids + ids[:1], len(fixed_ids) + 1),
        T(ids[-2:], cap),
    ] + list(extra_tests)
    rep = {"answer_points": pts(qid, spec), "scoring_rule": R(root)}
    if notes:
        rep["notes"] = notes
    E.append(entry(STEM, qid, "C10", page, rep, tests))


ANY2 = "Printed lead-in: ‘any two from:’ (one mark per bullet, two marks in total)."

# ---------------- page 6
calc("1a", 6, {}, BEST(P("p1"), P("p2")), [T(["p1"], 2), T(["p2"], 1), T(["p1", "p2"], 2)])

E.append(
    entry(
        STEM,
        "1b",
        "C11",
        6,
        {
            "answer_points": pts(
                "1b",
                [
                    (
                        "p1",
                        "2 vectors at right angles OR use of Pythagoras’ theorem e.g. a² + b² = c² OR (force =) √(1.2² + 0.75²)",
                        1,
                        "p1",
                    ),
                    ("p2", "1.4 (N)", 1, "p2"),
                    ("p3", "58(°)", 2, "p3"),
                    (
                        "p4",
                        "resultant force including correct direction of arrow OR use of trigonometry to find angle e.g. tanθ = 1.2 / 0.75",
                        1,
                        "p4",
                    ),
                ],
            ),
            "scoring_rule": R(S(P("p1"), P("p2"), BEST(P("p3"), P("p4")))),
            "notes": U("vectors"),
        },
        [
            T(["p1", "p2", "p3", "p4"], 4),
            T(["p1", "p2", "p3"], 4),
            T(["p1", "p2", "p4"], 3),
            T(["p4"], 1),
        ],
    )
)

pool(
    "1c",
    6,
    [],
    ["velocity", "speed", "direction", "acceleration / deceleration", "moment"],
    2,
    ANY2,
)

# ---------------- page 7
calc("2b_i", 7, {}, BEST(P("p1"), P("p2")), [T(["p1"], 2), T(["p2"], 1), T(["p1", "p2"], 2)])
calc("2b_ii", 7, {}, BEST(P("p1"), P("p2")), [T(["p1"], 2), T(["p2"], 1), T(["p1", "p2"], 2)])

E.append(entry(STEM, "3a", "C3", 7, {"notes": U("gravitational", "increases")}))

calc(
    "3b",
    7,
    {
        "p2": "(Δ)Eₚ = (Δ)Eₖ OR Eₚ lost = Eₖ gained OR gravitational potential energy lost = kinetic energy gained OR mg(Δ)h = ½mv²",
        "p3": "v² = 2g(Δ)h OR v² = 2 × 9.8 × 1.8 OR v² = 35(.28)",
    },
    BEST(P("p1"), S(P("p2"), P("p3"))),
    [T(["p1"], 3), T(["p2", "p3"], 2), T(["p3"], 1), T(["p1", "p2", "p3"], 3)],
)

# ---------------- page 9
pool(
    "5c",
    9,
    [],
    [
        "high rates (of data transmission) / fast (data transmission)",
        "carry large amounts (of data / information)",
        "secure",
        "little signal / data loss",
        "glass is transparent to (some) infrared",
    ],
    2,
    ANY2,
)

calc(
    "6b",
    9,
    {"p3": "1500 / 13 000 OR 1.2 × 10ᴺ"},
    BEST(P("p1"), S(P("p2"), P("p3"))),
    [T(["p1"], 3), T(["p2", "p3"], 2), T(["p2"], 1), T(["p1", "p2", "p3"], 3)],
)

# ---------------- page 10
pool(
    "7a",
    10,
    [
        (
            "p1",
            "(end of) one piece of steel brought close to (the end of) another piece owtte",
            1,
            "p1",
        ),
        (
            "p2",
            "look to see if there is repulsion/attraction AND test between different ends/poles owtte",
            1,
            "p2",
        ),
    ],
    [
        "repeat a valid test between the other pieces",
        "only magnets repel each other OR the pieces that repel are magnets",
        "attractions at both ends indicates one of them is unmagnetised\nOR the piece that only attracts is unmagnetised\n"
        "OR the piece that does not repel (at both ends) is unmagnetised",
    ],
    2,
    "Printed lead-in to the third row (B2): ‘any two from:’ (one mark per bullet, two marks in total).",
    extra_tests=[T(["p1", "p2", "p3", "p4"], 4), T(["p3", "p4", "p5"], 2)],
)

calc(
    "7b_i",
    10,
    {
        "p2": "Iₚ Vₚ = Iₛ Vₛ OR (Iₚ =) Iₛ Vₛ / Vₚ OR (Iₚ =) 45 / 240 OR Iₚ Vₚ = 45 OR power in primary = power in secondary",
        "p3": "(Iₚ = ) 45 / 240",
    },
    BEST(P("p1"), S(P("p2"), P("p3"))),
    [T(["p1"], 3), T(["p2", "p3"], 2), T(["p2"], 1), T(["p1", "p2", "p3"], 3)],
)

E.append(
    entry(
        STEM,
        "7b_ii",
        "C10",
        10,
        {
            "answer_points": pts(
                "7b_ii",
                [
                    ("p1", "labelled diagram showing: (soft) iron core", 1, "p1"),
                    ("p2", "labelled diagram showing: copper (coils)", 1, "p1"),
                    (
                        "p3",
                        "labelled diagram showing: primary and secondary (coils) labelled AND fewer coils on secondary than on primary",
                        1,
                        "p1",
                    ),
                ],
            ),
            "notes": U("iron", "copper"),
        },
    )
)

# ---------------- page 11
calc(
    "8b",
    11,
    {"p1": "960 Ω"},
    BEST(P("p1"), S(P("p2"), P("p3"))),
    [T(["p1"], 3), T(["p2", "p3"], 2), T(["p3"], 1), T(["p1", "p2", "p3"], 3)],
)

pool(
    "9a_i",
    11,
    [],
    [
        "reduce exposure time AND low(er) amount of radiation absorbed",
        "increase distance between source and hospital staff AND lower amount of radiation reaches staff",
        "use of shielding (e.g. walls, lead etc.) AND radiation absorbed by shielding / cannot penetrate through shielding",
        "use isotopes with short half-life AND lower amount of radiation emitted from patient / radiation (above background)\nemitted for a shorter period of time",
        "use of film badge / dosimeter AND manage individuals exposure owtte",
        "restrict pregnant staff / patient in hospital AND radiation may harm foetus owtte",
    ],
    2,
    ANY2,
)

E.append(
    entry(
        STEM,
        "9b",
        "C5",
        11,
        {
            "answer_points": pts(
                "9b",
                [
                    ("p1", "²⁴₁₁Na on LHS", 1, "p1"),
                    ("p2", "⁰₋₁β on RHS", 1, "p2"),
                    ("p3", "²⁴₁₂Mg on RHS", 1, "p3"),
                ],
            ),
            "notes": "²⁴₁₁Na → ²⁴₁₂Mg + ⁰₋₁β",
        },
    )
)

# ---------------- page 12
pool("10a", 12, [], ["minor planets OR dwarf planets", "comets", "asteroids"], 2, ANY2)

calc(
    "10d",
    12,
    {
        "p1": "2.6 × 10³ s",
        "p2": "v = s / t OR (t =) s / v OR 7.8 × 10¹¹ / 3.0 × 10⁸",
    },
    BEST(P("p1"), P("p2")),
    [T(["p1"], 2), T(["p2"], 1), T(["p1", "p2"], 2)],
)

# ---------------- page 10: 8(a) — the det merged 8(a)(i), 8(a)(ii)1 and 8(a)(ii)2 into one 4-mark leaf 8a_i.
# Restore the printed structure: 8a_i [1] (replace) and a new leaf 8a_ii [3] under 8a (create) whose points carry
# the printed item numbers 1. / 2. as lead-ins. Question paper: (i) [1]; (ii) 1. and 2. (4 marks in all for 8(a)).
_l = ovl.det_leaf(STEM, "8a_i")
_t = _l["answer_points"][0]
E.append(
    entry(
        STEM,
        "8a_i",
        "C12",
        10,
        {
            "marks": 1,
            "answer_points": [
                ovl.point("p1", "correct voltmeter symbol connected across LDR", 1, _t)
            ],
        },
    )
)
_new = {"id": "8a_ii", "parent_id": "8a", "marks": 3, "type": "recall"}
_rep = {
    "answer_points": [
        ovl.point("p1", "1. (resistance) increases", 1, _t),
        ovl.point(
            "p2",
            "2. (p.d.) increases because resistance of parallel combination of LDR and LED increases",
            1,
            _t,
        ),
        ovl.point(
            "p3",
            "2. greater proportion of (total) p.d. across LDR / LED / parallel combination of LDR and LED",
            1,
            _t,
        ),
    ],
    "notes": "Printed as 8(a)(ii)1 (B1) and 8(a)(ii)2 (B1, B1); the item number of each row is kept at the start of its point.",
}
import copy as _c
import importlib as _il

_asm = _il.import_module("assemble")
_chk = _c.deepcopy(_new)
_chk.update(_c.deepcopy(_rep))
assert _asm.validate_leaf(_chk, []) is None
E.append(
    {
        "question_id": "8a_ii",
        "class": "C12",
        "mode": "replace_leaf",
        "base_source": None,
        "base_leaf_sha256": None,
        "base_state": "not in the det tree: the det merged 8(a)(ii)1 and 8(a)(ii)2 into 8a_i (overlay creates the leaf)",
        "parent_id": "8a",
        "leaf_marks": 3,
        "pdf_page": 10,
        "printed_text": None,
        "replace": _rep,
        "doubts": [],
        "status": "ok",
        "tests": [],
        "checked": "printed page image + pdftotext -layout",
    }
)

ovl.write(STEM, E)
