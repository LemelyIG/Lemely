"""Build l8r-overlay-1 entries for 0625_s24_ms_32 (checked against printed pages 6-13)."""

import sys

sys.path.insert(0, "/tmp/u2/scripts")
sys.path.insert(0, "/tmp/pipe/tools/scheme_pipeline")
import ovl
from ovl import U, det_leaf, entry, point

STEM = "0625_s24_ms_32"
P = lambda pid: {"kind": "point", "point_id": pid}


def S(ids, cap=None):
    return {"kind": "sum", "children": [P(i) if isinstance(i, str) else i for i in ids], "cap": cap}


def BEST(ids):
    return {"kind": "best", "children": [P(i) if isinstance(i, str) else i for i in ids]}


def R(root):
    return {"version": 1, "root": root}


T = lambda ids, n: {"awarded": list(ids), "expect": n}


def pts_with(qid, texts):
    """Copy det points, replacing text by id."""
    out = []
    for p in det_leaf(STEM, qid)["answer_points"]:
        q = dict(p)
        if p["id"] in texts:
            q["point"] = texts[p["id"]]
        out.append(q)
    assert set(texts) <= {p["id"] for p in out}
    return out


def pool(qid, src_pid, bullets, start=1):
    """Split a printed 'any N from' bullet list (one det point) into one 1-mark point per bullet."""
    tmpl = next(p for p in det_leaf(STEM, qid)["answer_points"] if p["id"] == src_pid)
    return [point(f"p{start + i}", b, 1, template=tmpl) for i, b in enumerate(bullets)]


E = []

# 2(a) p6: 'any three from:' four bullets (B3) + B1 row
b2a = [
    "measuring cylinder (part) filled with water",
    "volume of water measured or recorded/noted/read",
    "metal submerged / placed in water owtte",
    "new volume read / noted / measured / recorded",
]
row = next(p for p in det_leaf(STEM, "2a")["answer_points"] if p["id"] == "p2")
pts = pool("2a", "p1", b2a) + [point("p5", row["point"], 1, template=row)]
E.append(
    entry(
        STEM,
        "2a",
        "C10",
        6,
        {
            "answer_points": pts,
            "scoring_rule": R(S([S(["p1", "p2", "p3", "p4"], 3), "p5"])),
            "notes": "Printed as one B3 row ‘any three from:’ with four bullets (p1–p4), one mark per bullet, maximum 3; "
            "then a separate B1 row (p5).",
        },
        tests=[
            T(["p1", "p2", "p3", "p4", "p5"], 4),
            T(["p1", "p2", "p3", "p4"], 3),
            T(["p2", "p5"], 2),
            T(["p5"], 1),
        ],
    )
)

# 2(b) p6: unit superscript
E.append(
    entry(
        STEM,
        "2b",
        "C5",
        6,
        {"answer_points": pts_with("2b", {"p4": "g / cm³"})},
        tests=[T(["p1", "p4"], 4), T(["p2", "p3", "p4"], 3), T(["p3"], 1)],
    )
)

# 3(b) p7: A2 / (C1) with no rule (points add to 3 > 2)
E.append(
    entry(
        STEM,
        "3b",
        "C11",
        7,
        {"scoring_rule": R(BEST(["p1", "p2"]))},
        tests=[T(["p1"], 2), T(["p2"], 1), T(["p1", "p2"], 2)],
    )
)

# 3(c)(i), 3(c)(ii) p7: unit printed 'N cm'
E.append(
    entry(
        STEM,
        "3c_i",
        "C5",
        7,
        {"answer_points": pts_with("3c_i", {"p1": "(moment =) 66 (N cm)"})},
        tests=[T(["p1"], 3), T(["p2", "p3"], 2), T(["p3"], 1)],
    )
)
E.append(
    entry(
        STEM,
        "3c_ii",
        "C5",
        7,
        {
            "answer_points": pts_with(
                "3c_ii", {"p1": "(moment of weight =) answer to (c)(i) OR 66 (N cm)"}
            )
        },
    )
)

# 4(b)(i) p7: 'any three from:' four bullets (B3); 'water' underlined in bullet 3
b4 = [
    "water (behind dam) has gravitational OR potential energy",
    "water flows down / moves in / goes through pipe OR through (HEP) station OR through turbine",
    "water turns / moves / rotates / spins turbine",
    "(turbine) turns / moves / rotates / spins generator",
]
E.append(
    entry(
        STEM,
        "4b_i",
        "C10",
        7,
        {
            "answer_points": pool("4b_i", "p1", b4),
            "scoring_rule": R(S(["p1", "p2", "p3", "p4"], 3)),
            "notes": "Printed as one B3 row ‘any three from:’ with four bullets (p1–p4), one mark per bullet, maximum 3.\n"
            + U("water").rstrip(".")
            + " (p3).",
        },
        tests=[
            T(["p1", "p2", "p3", "p4"], 3),
            T(["p1", "p2", "p3"], 3),
            T(["p2", "p4"], 2),
            T(["p4"], 1),
        ],
    )
)

# 4(b)(ii) p8: CO2 subscript
p = det_leaf(STEM, "4b_ii")["answer_points"][0]["point"]
assert "no CO\n2" in p
E.append(
    entry(
        STEM,
        "4b_ii",
        "C5",
        8,
        {"answer_points": pts_with("4b_ii", {"p1": p.replace("no CO\n2", "no CO₂")})},
    )
)

# 5(c) p9: unit superscript
E.append(
    entry(
        STEM,
        "5c",
        "C5",
        9,
        {"answer_points": pts_with("5c", {"p1": "(P =) 0.62 (N / cm²)"})},
        tests=[T(["p1"], 3), T(["p2", "p3"], 2), T(["p3"], 1)],
    )
)

# 6(b) p10: 'any three from:' five bullets (B3)
b6 = [
    "refraction",
    "direction of waves / wavefronts changes",
    "(due to) change in speed",
    "wavelength changes",
    "as depth of water changes",
]
E.append(
    entry(
        STEM,
        "6b",
        "C10",
        10,
        {
            "answer_points": pool("6b", "p1", b6),
            "scoring_rule": R(S(["p1", "p2", "p3", "p4", "p5"], 3)),
            "notes": "Printed as one B3 row ‘any three from:’ with five bullets (p1–p5), one mark per bullet, maximum 3.",
        },
        tests=[
            T(["p1", "p2", "p3", "p4", "p5"], 3),
            T(["p1", "p3", "p5"], 3),
            T(["p2", "p4"], 2),
            T(["p1"], 1),
        ],
    )
)

# 8(a) p11: A4 / (C3) / (C2) / (C1) / (C1) with no rule (points add to 11)
E.append(
    entry(
        STEM,
        "8a",
        "C11",
        11,
        {"scoring_rule": R(BEST(["p1", "p2", "p3", S(["p4", "p5"])]))},
        tests=[T(["p1"], 4), T(["p2", "p4", "p5"], 3), T(["p3", "p4"], 2), T(["p4", "p5"], 2)],
    )
)

# 8(b)(ii) p11: subscripts s / p
E.append(
    entry(
        STEM,
        "8b_ii",
        "C5",
        11,
        {
            "answer_points": pts_with(
                "8b_ii",
                {
                    "p2": "16 / 240 = Nₛ / 4800 OR 240 / 16 = 4800 / Nₛ OR Nₛ = 4800 × {16 / 240}",
                    "p3": "(Vₛ / Vₚ) = (Nₛ / Nₚ) in any form",
                },
            )
        },
        tests=[T(["p1"], 3), T(["p2", "p3"], 2), T(["p3"], 1)],
    )
)

# 9(a) p12: 'insulation' underlined
E.append(entry(STEM, "9a", "C3", 12, {"notes": U("insulation").rstrip(".") + " (p1)."}))

# 11(a)(iii) p13: powers of ten lost + A4 / (C3) / (C1) / (C1) with no rule
E.append(
    entry(
        STEM,
        "11a_iii",
        "C11",
        13,
        {
            "answer_points": pts_with("11a_iii", {"p2": "108.2 × 10⁹ ÷ 3.0 × 10⁸"}),
            "scoring_rule": R(BEST(["p1", "p2", S(["p3", "p4"])])),
        },
        tests=[T(["p1"], 4), T(["p2", "p3", "p4"], 3), T(["p3", "p4"], 2), T(["p4"], 1)],
    )
)

ovl.write(STEM, E)
