# ruff: noqa
# mypy: ignore-errors
# Overlay builder for this unit; strings are verbatim mark-scheme text.
"""Hand overlay for 0580_s23_ms_41 (0580 May/June 2023 paper 41)."""

from ovhelp import P, Stem, best, tot

S = Stem("0580_s23_ms_41")

# ---------------- Q1 (page 4) ----------------
S.leaf(
    "1a_i",
    2,
    4,
    "600 | M1 for 1250/(12 + 9 + 4) × k where k = 1, 4, 9, 12 oe",
    [P("600", 2), P("1250/(12 + 9 + 4) × k where k = 1, 4, 9, 12 oe", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 for 600; otherwise M1 for the method.",
    tests=[(["p2"], 1)],
)
S.leaf(
    "1a_ii",
    2,
    4,
    "80 | M1 for 1250 × 64 [÷ 1000]",
    [P("80", 2), P("1250 × 64 [÷ 1000]", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 for 80; otherwise M1 for the method.",
    tests=[(["p2"], 1)],
)
S.leaf(
    "1a_iii",
    2,
    4,
    "60 | M1 for x × (1 − 10/100) = 54 oe",
    [P("60", 2), P("x × (1 − 10/100) = 54 oe", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 for 60; otherwise M1 for the equation.",
    tests=[(["p2"], 1)],
)
S.leaf(
    "1a_iv",
    2,
    4,
    "1000 | M1 for 1250 − (1250 ÷ 5) oe or B1 for 250",
    [P("1000", 2), P("1250 − (1250 ÷ 5) oe", 1, "M"), P("250", 1, "B")],
    rule=best("p1", "p2", "p3"),
    notes="2 for 1000; otherwise 1 for the method or for 250 (not both).",
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 1)],
)
S.leaf(
    "1b_i",
    2,
    4,
    "3.52 | M1 for [10 −] 12 × 0.54 or B1 for 6.48",
    [P("3.52", 2), P("[10 −] 12 × 0.54", 1, "M"), P("6.48", 1, "B")],
    rule=best("p1", "p2", "p3"),
    notes="2 for 3.52; otherwise 1 for the method or for 6.48 (not both).",
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 1)],
)
S.leaf(
    "1b_ii",
    3,
    4,
    "0.08 | B2 for 0.077[4...] or M1 for 0.51 ÷ 0.826 | If 0 or 1 scored award instead SC2 for 0.93 final answer "
    "OR If 0 scored SC1 for 0.06 as answer",
    [
        P("0.08", 3),
        P("0.077[4...]", 2, "B"),
        P("0.51 ÷ 0.826", 1, "M"),
        P("0.93 final answer", 2, "SC", condition="If 0 or 1 scored (award instead)"),
        P("0.06 as answer", 1, "SC", condition="If 0 scored"),
    ],
    rule=best("p1", "p2", "p3", "p4", "p5"),
    notes="3 for 0.08; else B2 for 0.077[4...] or M1 for 0.51 ÷ 0.826. If 0 or 1 scored, award instead SC2 "
    "for 0.93 final answer, or if 0 scored SC1 for 0.06 as answer. One route only.",
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 2), (["p3", "p4"], 2), (["p5"], 1)],
)

# ---------------- Q2 (pages 4-5) ----------------
S.leaf(
    "2a",
    3,
    4,
    "[sin =] 145/(½ × 6.4 × 5.7 × 15) M2 | M1 for 145 = ½ × 6.4 × 5.7 × sin x × 15 oe or for "
    "½ × 6.4 × h × 15 = 145 and sin x = h/5.7 || 32.0[0] A1 | If M0, SC1 for 145 = 0.5 × 6.4 × 5.7 × sin32 × 15 oe",
    [
        P("[sin =] 145/(½ × 6.4 × 5.7 × 15)", 2, "M"),
        P(
            "145 = ½ × 6.4 × 5.7 × sin x × 15 oe or ½ × 6.4 × h × 15 = 145 and sin x = h/5.7",
            1,
            "M",
        ),
        P("32.0[0]", 1, "A"),
        P("145 = 0.5 × 6.4 × 5.7 × sin32 × 15 oe", 1, "SC", condition="If M0"),
    ],
    rule=best(tot(best("p1", "p2"), "p3"), "p4"),
    notes="Show that: M2 for [sin =] 145/(½ × 6.4 × 5.7 × 15) (or M1 for the printed partial methods), then A1 "
    "for 32.0[0]. If no method mark, SC1 for verifying 145 = 0.5 × 6.4 × 5.7 × sin32 × 15.",
    tests=[(["p1"], 2), (["p2"], 1), (["p2", "p3"], 2), (["p4"], 1), (["p1", "p3"], 3)],
)
S.leaf(
    "2b",
    3,
    4,
    "3.4[0] or 3.402 to 3.403 nfww | M2 for √(6.4² + 5.7² − 2 × 6.4 × 5.7 × cos(32)) OR "
    "M1 for 6.4² + 5.7² − 2 × 6.4 × 5.7 × cos(32) A1 for 11.6 or 11.57 to 11.58",
    [
        P("3.4[0] or 3.402 to 3.403 nfww", 3),
        P("√(6.4² + 5.7² − 2 × 6.4 × 5.7 × cos(32))", 2, "M"),
        P("6.4² + 5.7² − 2 × 6.4 × 5.7 × cos(32)", 1, "M"),
        P("11.6 or 11.57 to 11.58", 1, "A"),
    ],
    rule=best("p1", "p2", tot("p3", "p4")),
    notes="3 for the answer; else M2 for the square-root expression, OR M1 for the expression for EA² plus A1 "
    "for 11.6 or 11.57 to 11.58.",
    tests=[(["p2"], 2), (["p3"], 1), (["p3", "p4"], 2), (["p2", "p3", "p4"], 2)],
)
S.leaf(
    "2c",
    3,
    4,
    "3.02 or 3.020 to 3.021 | M2 for sin(32) = x/5.7 [printed beneath: √(80² + 50² − 2 × 80 × 50 × cos 75)] "
    "or M1 for recognition that the line from E is perpendicular to AB e.g. right angle seen or ½ × 6.4 × h",
    [
        P("3.02 or 3.020 to 3.021", 3),
        P("sin(32) = x/5.7", 2, "M"),
        P(
            "recognition that the line from E is perpendicular to AB e.g. right angle seen or ½ × 6.4 × h",
            1,
            "M",
        ),
    ],
    rule=best("p1", "p2", "p3"),
    notes="3 for the answer; else M2 for sin(32) = x/5.7 or M1 for recognising the perpendicular from E to AB. "
    "The M2 cell also prints √(80² + 50² − 2 × 80 × 50 × cos 75), which belongs to no part of this question "
    "(checked on page 4); it is a printing artefact and is not a mark point.",
    tests=[(["p2"], 2), (["p3"], 1)],
)
S.leaf(
    "2d",
    4,
    5,
    "10.8 or 10.9 or 10.84 to 10.85... | M3 for [sin =] their (c)/√(15² + 5.7²) or "
    "[tan =] their (c)/√((5.7 × cos32)² + 15²) or M2 for 15² + 5.7² or (5.7 × cos32)² + 15² oe "
    "or M1 for recognition of correct angle",
    [
        P("10.8 or 10.9 or 10.84 to 10.85...", 4),
        P("[sin =] their (c)/√(15² + 5.7²) or [tan =] their (c)/√((5.7 × cos32)² + 15²)", 3, "M"),
        P("15² + 5.7² or (5.7 × cos32)² + 15² oe", 2, "M"),
        P("recognition of correct angle", 1, "M"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    notes="4 for the answer; else the best one of M3, M2 or M1 as printed.",
    tests=[(["p2"], 3), (["p3"], 2), (["p4"], 1)],
)
S.leaf(
    "2e",
    3,
    5,
    "136 or 136.0... | M2 for 938 × 145 × 1000/1000000 oe or M1 for figs 136 or 13601",
    [
        P("136 or 136.0...", 3),
        P("938 × 145 × 1000/1000000 oe", 2, "M"),
        P("figs 136 or 13601", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    notes="3 for the answer; else M2 for the method or M1 for figs 136 or 13601.",
    tests=[(["p2"], 2), (["p3"], 1)],
)

# ---------------- Q3 (page 5) ----------------
S.leaf(
    "3a_i",
    4,
    5,
    "55.87 | M1 for midpoints soi M1 for use of Σfm where m is in the correct interval including boundaries "
    "M1 (dep on 2nd M1) for Σfm ÷ 1000",
    [
        P("55.87", 4),
        P("midpoints soi", 1, "M"),
        P("use of Σfm where m is in the correct interval including boundaries", 1, "M"),
        P("Σfm ÷ 1000", 1, "M", condition="dep on p3 (2nd M1)"),
    ],
    rule=best("p1", tot("p2", "p3", "p4", cap=3)),
    notes="4 for 55.87; otherwise M1 for midpoints, M1 for Σfm, and M1 (dep on the 2nd M1) for Σfm ÷ 1000.",
    tests=[(["p2"], 1), (["p2", "p3"], 2), (["p3", "p4"], 2), (["p2", "p3", "p4"], 3)],
)
S.leaf(
    "3a_ii",
    2,
    5,
    "177/500 cao | M1 for (154 + 200)/1000 oe",
    [P("177/500 cao", 2), P("(154 + 200)/1000 oe", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 for 177/500 only; otherwise M1 for (154 + 200)/1000 oe.",
    tests=[(["p2"], 1)],
)
S.leaf("3b_i", 1, 5, "25000", [P("25000", 1)])
S.leaf("3b_ii", 1, 5, "2.473 × 10⁴", [P("2.473 × 10⁴", 1)])
S.leaf(
    "3c_i",
    3,
    5,
    "166 650 or 165816 nfww | M2 for (500 + 5) × '320 to 340' or '500 to 510' × (320 + 10) "
    "or M1 for 500 − 5 or 500 + 5 or 320 − 10 or 320 + 10 | Alternative method M2 for 504 × '320 to 340' "
    "or '500 to 510' × 329 or M1 for 504 or 329",
    [
        P("166 650 or 165816 nfww", 3),
        P("(500 + 5) × '320 to 340' or '500 to 510' × (320 + 10)", 2, "M"),
        P("500 − 5 or 500 + 5 or 320 − 10 or 320 + 10", 1, "M"),
        P("Alternative method: 504 × '320 to 340' or '500 to 510' × 329", 2, "M"),
        P("Alternative method: 504 or 329", 1, "M"),
    ],
    rule=best("p1", "p2", "p3", "p4", "p5"),
    notes="3 for the answer; else the best one of M2 or M1 from either the main or the alternative method.",
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 2), (["p5"], 1), (["p3", "p5"], 1)],
)
S.leaf(
    "3c_ii",
    2,
    5,
    "285 or 286 nfww | M1 for 800 − 10",
    [P("285 or 286 nfww", 2), P("800 − 10", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 for the answer; otherwise M1 for 800 − 10.",
    tests=[(["p2"], 1)],
)

# ---------------- Q4 (pages 5-6) ----------------
S.leaf(
    "4a_i",
    2,
    5,
    "96 | M1 for ½ × 24 × 8",
    [P("96", 2), P("½ × 24 × 8", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 for 96; otherwise M1 for ½ × 24 × 8.",
    tests=[(["p2"], 1)],
)
S.leaf(
    "4a_ii",
    2,
    5,
    "18.4 or 18.43... | M1 for tan[x] = 8/24 oe",
    [P("18.4 or 18.43...", 2), P("tan[x] = 8/24 oe", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 for the angle; otherwise M1 for tan[x] = 8/24 oe.",
    tests=[(["p2"], 1)],
)
S.leaf(
    "4b",
    2,
    6,
    "622 or 622.0 to 622.1.... | M1 for [½ ×] π × 6² × 11 or ½ × π × 6² [× 11]",
    [P("622 or 622.0 to 622.1....", 2), P("[½ ×] π × 6² × 11 or ½ × π × 6² [× 11]", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 for the volume; otherwise M1 for the method.",
    tests=[(["p2"], 1)],
)
S.leaf(
    "4c_i",
    5,
    6,
    "246 or 246.2 to 246.3... | M4 for 15 × 20 − 4 × 4 − (270/360) × π × 4² oe OR M2 for (270/360) × π × 4² oe "
    "or M1 for k × π × 4², where k ≤ 1 | M1 for 15 × 20 or 4 × 4 oe",
    [
        P("246 or 246.2 to 246.3...", 5),
        P("15 × 20 − 4 × 4 − (270/360) × π × 4² oe", 4, "M"),
        P("(270/360) × π × 4² oe", 2, "M"),
        P("k × π × 4², where k ≤ 1", 1, "M"),
        P("15 × 20 or 4 × 4 oe", 1, "M"),
    ],
    rule=best("p1", "p2", tot(best("p3", "p4"), "p5")),
    notes="5 for the area; else M4 for the full method, OR (M2 for (270/360) × π × 4² or M1 for k × π × 4², k ≤ 1) "
    "plus M1 for 15 × 20 or 4 × 4.",
    tests=[
        (["p2"], 4),
        (["p3"], 2),
        (["p4"], 1),
        (["p3", "p5"], 3),
        (["p4", "p5"], 2),
        (["p5"], 1),
    ],
)
S.leaf(
    "4c_ii",
    3,
    6,
    "80.8 or 80.9 or 80.84 to 80.85... | M1 for 15 + 20 + 11 + 16 oe M1 for (3/4) × 2 × π × 4 oe",
    [
        P("80.8 or 80.9 or 80.84 to 80.85...", 3),
        P("15 + 20 + 11 + 16 oe", 1, "M"),
        P("(3/4) × 2 × π × 4 oe", 1, "M"),
    ],
    rule=best("p1", tot("p2", "p3", cap=2)),
    notes="3 for the perimeter; otherwise M1 for the straight edges and M1 for the arc.",
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 2)],
)

# ---------------- Q5 (page 6) ----------------
S.leaf("5a_i_a", 1, 6, "25", [P("25", 1)])
S.leaf("5a_i_b", 1, 6, "17 to 18", [P("17 to 18", 1)])
S.leaf(
    "5a_i_c",
    2,
    6,
    "12 | B1 for 148 seen",
    [P("12", 2), P("148 seen", 1, "B")],
    rule=best("p1", "p2"),
    notes="2 for 12; otherwise B1 for 148 seen.",
    tests=[(["p2"], 1)],
)
S.leaf(
    "5a_i_d",
    2,
    6,
    "30 | B1 for 104 seen",
    [P("30", 2), P("104 seen", 1, "B")],
    rule=best("p1", "p2"),
    notes="2 for 30; otherwise B1 for 104 seen.",
    tests=[(["p2"], 1)],
)
S.leaf(
    "5a_ii_a",
    3,
    6,
    "correct diagram or correct for their median and LQ | B1 for whiskers at 1 and at 70 "
    "B1 for with median and LQ at their (a)(i)(a) and (a)(i)(b) B1 for UQ at 34 "
    "Maximum 2 marks if diagram incorrect If 0 scored SC1 for their 5 correct ages plotted",
    [
        P(
            "correct diagram or correct for their median and LQ (box-and-whisker plot: whiskers at 1 and 70, "
            "LQ at their (a)(i)(b) [17 to 18], median at their (a)(i)(a) [25], UQ at 34)",
            3,
        ),
        P("whiskers at 1 and at 70", 1, "B"),
        P("median and LQ at their (a)(i)(a) and (a)(i)(b)", 1, "B"),
        P("UQ at 34", 1, "B"),
        P("their 5 correct ages plotted", 1, "SC", condition="If 0 scored"),
    ],
    rule=best("p1", tot("p2", "p3", "p4", cap=2), "p5"),
    notes="Drawn box-and-whisker plot. 3 for a correct diagram (or correct for their median and LQ); otherwise "
    "B1 each for whiskers at 1 and 70, median and LQ at their values, UQ at 34, maximum 2 marks if the "
    "diagram is incorrect. If 0 scored, SC1 for their 5 correct ages plotted.",
    tests=[(["p2"], 1), (["p2", "p3"], 2), (["p2", "p3", "p4"], 2), (["p5"], 1)],
)
S.leaf("5a_ii_b", 1, 6, "50", [P("50", 1)])
S.leaf(
    "5b",
    3,
    6,
    "correct histogram | B1 for each correct block width 10 height 3.7 width 20 height 1.2 width 30 height 2 "
    "If 0 scored SC1 for correct frequency densities 3.7, 1.2, 2 oe",
    [
        P(
            "correct histogram: blocks 20 < n ≤ 30 (width 10) height 3.7, 30 < n ≤ 50 (width 20) height 1.2, "
            "50 < n ≤ 80 (width 30) height 2",
            3,
        ),
        P("correct block width 10 height 3.7", 1, "B"),
        P("correct block width 20 height 1.2", 1, "B"),
        P("correct block width 30 height 2", 1, "B"),
        P("correct frequency densities 3.7, 1.2, 2 oe", 1, "SC", condition="If 0 scored"),
    ],
    rule=best("p1", tot("p2", "p3", "p4"), "p5"),
    notes="Drawn histogram: B1 for each correct block (widths 10, 20, 30 with heights 3.7, 1.2, 2). "
    "If 0 scored, SC1 for the correct frequency densities 3.7, 1.2, 2 oe.",
    tests=[(["p2"], 1), (["p2", "p3"], 2), (["p5"], 1)],
)

# ---------------- Q6 (page 7) ----------------
S.leaf(
    "6a",
    4,
    7,
    "(5, 2) (2, −2) | B3 for 3 correct values or answers for C and D reversed or correct coordinates given on "
    "diagram wrongly labelled or B2 for one correct coordinate pair correctly labelled or M2 for A, B, C and D "
    "correctly plotted or M1 for A and B correctly plotted | If 0 or 1 scored instead award SC2 for answers "
    "(−3, 8) and (−6, 4) or answers (1.5, 1.5) and (−2.5, 4.5)",
    [
        P("C (5, 2) and D (2, −2)", 4),
        P(
            "3 correct values or answers for C and D reversed or correct coordinates given on diagram wrongly labelled",
            3,
            "B",
        ),
        P("one correct coordinate pair correctly labelled", 2, "B"),
        P("A, B, C and D correctly plotted", 2, "M"),
        P("A and B correctly plotted", 1, "M"),
        P(
            "answers (−3, 8) and (−6, 4) or answers (1.5, 1.5) and (−2.5, 4.5)",
            2,
            "SC",
            condition="If 0 or 1 scored (award instead)",
        ),
    ],
    rule=best("p1", "p2", "p3", "p4", "p5", "p6"),
    notes="4 for C (5, 2) and D (2, −2); otherwise the best one of B3, B2, M2, M1. If 0 or 1 scored, award "
    "instead SC2 for (−3, 8) and (−6, 4) or (1.5, 1.5) and (−2.5, 4.5).",
    tests=[(["p2"], 3), (["p3"], 2), (["p4"], 2), (["p5"], 1), (["p6"], 2), (["p5", "p6"], 2)],
)
S.leaf(
    "6b_i",
    2,
    7,
    "(2.5, 3.5) oe | B1 for each",
    [P("(2.5, 3.5) oe", 2), P("x-coordinate 2.5", 1, "B"), P("y-coordinate 3.5", 1, "B")],
    rule=best("p1", tot("p2", "p3")),
    notes="B1 for each coordinate of the midpoint.",
    tests=[(["p2"], 1), (["p3"], 1)],
)
S.leaf(
    "6b_ii",
    3,
    7,
    "7.07 or 7.071... | M2 for (6 − −1)² + (4 − 3)² oe or M1 for (6 − −1) or (4 − 3) oe",
    [
        P("7.07 or 7.071...", 3),
        P("(6 − −1)² + (4 − 3)² oe", 2, "M"),
        P("(6 − −1) or (4 − 3) oe", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    notes="3 for the length; else M2 or M1 as printed.",
    tests=[(["p2"], 2), (["p3"], 1)],
)
S.leaf(
    "6b_iii",
    2,
    7,
    "1/7 | M1 for (4 − 3)/(6 − −1) oe",
    [P("1/7", 2), P("(4 − 3)/(6 − −1) oe", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 for 1/7; otherwise M1 for the gradient calculation.",
    tests=[(["p2"], 1)],
)
S.leaf(
    "6b_iv",
    3,
    7,
    "y = (1/7)x − 2/7 or 7y = x − 2 oe final answer | M1 for gradient = their (iii) M1dep for substituting "
    "(2, 0) in a linear equation with their m allow if (2,0) satisfies y = (their (b)(iii) gradient)x + c",
    [
        P("y = (1/7)x − 2/7 or 7y = x − 2 oe final answer", 3),
        P("gradient = their (iii)", 1, "M"),
        P(
            "substituting (2, 0) in a linear equation with their m; allow if (2, 0) satisfies "
            "y = (their (b)(iii) gradient)x + c",
            1,
            "M",
            condition="dep on p2",
        ),
    ],
    rule=best("p1", tot("p2", "p3", cap=2)),
    notes="3 for the final equation; otherwise M1 for gradient = their (iii) and M1dep for substituting (2, 0).",
    tests=[(["p2"], 1), (["p2", "p3"], 2)],
)

# ---------------- Q7 (pages 7-8) ----------------
S.leaf(
    "7a_i",
    3,
    7,
    "3(3y − 1)(3y + 1) final answer | B2 for (9y − 3)(3y + 1) or (3y − 1)(9y + 3) or or M1 for 3(9y² − 1) or "
    "[...](3y − 1)(3y + 1) | if 0 scored SC1 for an otherwise correctly completely factorised expression but "
    "with fractions within the brackets",
    [
        P("3(3y − 1)(3y + 1) final answer", 3),
        P("(9y − 3)(3y + 1) or (3y − 1)(9y + 3)", 2, "B"),
        P("3(9y² − 1) or [...](3y − 1)(3y + 1)", 1, "M"),
        P(
            "an otherwise correctly completely factorised expression but with fractions within the brackets",
            1,
            "SC",
            condition="If 0 scored",
        ),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    notes="3 for the final answer; else B2 or M1 as printed. If 0 scored, SC1 for a complete factorisation with "
    "fractions inside the brackets.",
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1)],
)
S.leaf(
    "7a_ii",
    2,
    7,
    "(2 − p)(m + k) final answer | M1 for 2(m + k) − p(m + k) or m(2 − p) + k(2 − p)",
    [P("(2 − p)(m + k) final answer", 2), P("2(m + k) − p(m + k) or m(2 − p) + k(2 − p)", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 for the final answer; otherwise M1 for a correct partial factorisation.",
    tests=[(["p2"], 1)],
)
S.leaf(
    "7b",
    5,
    7,
    "−1/2 oe nfww | B4 −8x = +4 oe nfww or B3 for (x² − 8x − 5)/((x − 1)(x + 1)) = 1 or better OR "
    "B2 x² − 8x − 5 or M1 for (x − 1)(x − 1) − 6(x + 1) or better B1 (x − 1)(x + 1) as full denominator or on "
    "the right hand side",
    [
        P("−1/2 oe nfww", 5),
        P("−8x = +4 oe nfww", 4, "B"),
        P("(x² − 8x − 5)/((x − 1)(x + 1)) = 1 or better", 3, "B"),
        P("x² − 8x − 5", 2, "B"),
        P("(x − 1)(x − 1) − 6(x + 1) or better", 1, "M"),
        P("(x − 1)(x + 1) as full denominator or on the right hand side", 1, "B"),
    ],
    rule=best("p1", "p2", "p3", tot(best("p4", "p5"), "p6")),
    notes="5 for −1/2; else B4 or B3 as printed, OR (B2 for x² − 8x − 5 or M1 for the numerator) plus B1 for "
    "(x − 1)(x + 1) as the full denominator or on the right hand side.",
    tests=[
        (["p2"], 4),
        (["p3"], 3),
        (["p4", "p6"], 3),
        (["p5", "p6"], 2),
        (["p4"], 2),
        (["p6"], 1),
    ],
)
S.leaf(
    "7c",
    4,
    8,
    "(−(−3) ± √((−3)² − 4(4)(−2)))/(2 × 4) oe or 3/8 ± √((3/8)² + 2/4) oe M2 | M1 for √((−3)² − 4(4)(−2)) "
    "or for (−(−3) + √q)/(2(4)) or (−(−3) − √q)/(2(4)) or for [4](x − 3/8)² || −0.43 and 1.18 final ans cao A2 | "
    "B1 for each SC1 for −0.4, −0.42 or −0.425.... and 1.2 or 1.17 or 1.175.... or answers 0.43 and −1.18 or "
    "−0.43 and 1.18 seen in working",
    [
        P("(−(−3) ± √((−3)² − 4(4)(−2)))/(2 × 4) oe or 3/8 ± √((3/8)² + 2/4) oe", 2, "M"),
        P(
            "√((−3)² − 4(4)(−2)) or (−(−3) + √q)/(2(4)) or (−(−3) − √q)/(2(4)) or [4](x − 3/8)²",
            1,
            "M",
        ),
        P("−0.43 and 1.18 final ans cao", 2, "A"),
        P("−0.43", 1, "B"),
        P("1.18", 1, "B"),
        P(
            "−0.4, −0.42 or −0.425.... and 1.2 or 1.17 or 1.175.... or answers 0.43 and −1.18 or −0.43 and 1.18 "
            "seen in working",
            1,
            "SC",
        ),
    ],
    rule=tot(best("p1", "p2"), best("p3", tot("p4", "p5"), "p6")),
    notes="Working must be shown. M2 for the formula or completing the square (or M1 for a partial form), plus "
    "A2 for −0.43 and 1.18 (B1 for each); otherwise SC1 for the printed wrong-accuracy or sign answers or "
    "−0.43 and 1.18 seen in working.",
    tests=[
        (["p1"], 2),
        (["p2"], 1),
        (["p1", "p4"], 3),
        (["p2", "p3"], 3),
        (["p1", "p6"], 3),
        (["p6"], 1),
    ],
)
S.leaf(
    "7d",
    4,
    8,
    "k = 4m/(1 − pm) or k = −4m/(pm − 1) final answer | M1 for clearing fractions M1 for collecting terms in k "
    "M1 for factorising M1 for dividing by bracket Maximum 3 marks if answer incorrect",
    [
        P("k = 4m/(1 − pm) or k = −4m/(pm − 1) final answer", 4),
        P("clearing fractions", 1, "M"),
        P("collecting terms in k", 1, "M"),
        P("factorising", 1, "M"),
        P("dividing by bracket", 1, "M"),
    ],
    rule=best("p1", tot("p2", "p3", "p4", "p5", cap=3)),
    notes="4 for the final answer; otherwise M1 for each correct step, maximum 3 marks if the answer is incorrect.",
    tests=[(["p2"], 1), (["p2", "p3"], 2), (["p2", "p3", "p4", "p5"], 3)],
)

# ---------------- Q8 (pages 8-9) ----------------
S.leaf(
    "8a",
    3,
    8,
    "y ≤ 7 oe x + y < 14 oe y > (2/3)x oe | B1 for each",
    [
        P("y ≤ 7 oe, x + y < 14 oe, y > (2/3)x oe", 3),
        P("y ≤ 7 oe", 1, "B"),
        P("x + y < 14 oe", 1, "B"),
        P("y > (2/3)x oe", 1, "B"),
    ],
    rule=best("p1", tot("p2", "p3", "p4")),
    notes="B1 for each correct inequality.",
    tests=[(["p2"], 1), (["p2", "p4"], 2)],
)
S.leaf(
    "8b",
    6,
    8,
    "x = 4 solid y = 7 solid x + y = 14 dashed y = (2/3)x dashed M4 | B1 for each || correct shading everywhere "
    "but region R [diagram: the four lines with R labelled in the region right of x = 4, below y = 7, below "
    "x + y = 14 and above y = (2/3)x] A2 | M1dep (dependent on M4 or B1B1B1B0 where the only error is wrong use "
    "of solid/dashed lines) for shading the correct side of 3 of the 4 lines.",
    [
        P("x = 4 solid", 1, "B"),
        P("y = 7 solid", 1, "B"),
        P("x + y = 14 dashed", 1, "B"),
        P("y = (2/3)x dashed", 1, "B"),
        P(
            "correct shading everywhere but region R (R: x ≥ 4, y ≤ 7, x + y < 14, y > (2/3)x, left unshaded and "
            "labelled R)",
            2,
            "A",
            condition="dep on M4 or B1B1B1B0 where the only error is wrong use of solid/dashed lines",
        ),
        P(
            "shading the correct side of 3 of the 4 lines",
            1,
            "M",
            condition="dep on M4 or B1B1B1B0 where the only error is wrong use of solid/dashed lines",
        ),
    ],
    rule=tot("p1", "p2", "p3", "p4", best("p5", "p6")),
    notes="Drawn lines and shading. M4: B1 for each line x = 4 solid, y = 7 solid, x + y = 14 dashed, "
    "y = (2/3)x dashed. Then A2 for correct shading everywhere but R, or M1dep for the correct side of 3 of "
    "the 4 lines; both only with M4 or B1B1B1B0 where the only error is solid/dashed.",
    tests=[
        (["p1", "p2", "p3", "p4"], 4),
        (["p1", "p2", "p3", "p4", "p6"], 5),
        (["p1", "p2"], 2),
        (["p1", "p2", "p3", "p6"], 4),
    ],
)
S.leaf("8c", 1, 9, "4 dresses and 3 shirts", [P("4 dresses and 3 shirts", 1)])
S.leaf(
    "8d",
    2,
    9,
    "106 | M1 for 10x + 6y evaluated for (x, y) in their region R or B1 for (7, 6) | After 0 scored, SC1 for "
    "answer 112 or 116",
    [
        P("106", 2),
        P("10x + 6y evaluated for (x, y) in their region R", 1, "M"),
        P("(7, 6)", 1, "B"),
        P("answer 112 or 116", 1, "SC", condition="If 0 scored"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    notes="2 for 106; otherwise M1 for 10x + 6y evaluated in their R or B1 for (7, 6). After 0 scored, SC1 for "
    "answer 112 or 116.",
    tests=[(["p2"], 1), (["p3"], 1), (["p4"], 1), (["p2", "p3"], 1)],
)

# ---------------- Q9 (page 9) ----------------
S.leaf("9a_i", 1, 9, "r, l, t, e, a", [P("r, l, t, e, a", 1)])
S.leaf("9a_ii", 1, 9, "2", [P("2", 1)])
S.leaf(
    "9b",
    2,
    9,
    "[diagram 1, P ∪ Q: both circles P and Q shaded, including their overlap] 1 "
    "[diagram 2, P′ ∩ Q: only the part of Q outside P shaded] 1",
    [
        P(
            "P ∪ Q: all of circle P and all of circle Q shaded (overlap included), nothing outside the circles",
            1,
            "B",
        ),
        P("P′ ∩ Q: only the part of circle Q that is outside circle P shaded", 1, "B"),
    ],
    rule=tot("p1", "p2"),
    notes="Drawn Venn shading, 1 mark for each diagram.",
    tests=[(["p1"], 1), (["p2"], 1)],
)
S.leaf(
    "9c_i",
    3,
    9,
    "Fully correct [Venn diagram: A only 1, 5, 7; A ∩ B only 2, 4, 8; A ∩ C only 3; A ∩ B ∩ C 6; B only 10; "
    "B ∩ C only 12; C only 9; outside 11] | B2 for 7, 6, or 5 sections correct or B1 for 4, 3 or 2 sections "
    "correct",
    [
        P(
            "Fully correct: A only {1, 5, 7}; A ∩ B only {2, 4, 8}; A ∩ C only {3}; A ∩ B ∩ C {6}; B only {10}; "
            "B ∩ C only {12}; C only {9}; outside all circles {11}",
            3,
        ),
        P("7, 6, or 5 of the 8 sections of the fully correct Venn diagram correct", 2, "B"),
        P("4, 3 or 2 of the 8 sections of the fully correct Venn diagram correct", 1, "B"),
    ],
    rule=best("p1", "p2", "p3"),
    notes="Drawn Venn diagram with 8 sections. 3 fully correct; B2 for 7, 6 or 5 sections correct; B1 for 4, 3 "
    "or 2 sections correct.",
    tests=[(["p2"], 2), (["p3"], 1)],
)
S.leaf(
    "9c_ii",
    1,
    9,
    "5 | 1FT strict FT from their diagram",
    [P("5", 1, condition="strict FT from their diagram")],
    notes="1 mark, strict FT from their Venn diagram in (c)(i).",
)

# ---------------- Q10 (pages 9-10) ----------------
S.leaf("10a_i", 1, 9, "−7", [P("−7", 1)])
S.leaf(
    "10a_ii",
    2,
    9,
    "(x − 5)/2 oe final answer | M1 for correct first step e.g. x = 2y + 5 or 2x = y − 5 or y/2 = x + 5/2",
    [
        P("(x − 5)/2 oe final answer", 2),
        P("correct first step e.g. x = 2y + 5 or 2x = y − 5 or y/2 = x + 5/2", 1, "M"),
    ],
    rule=best("p1", "p2"),
    notes="2 for the final answer; otherwise M1 for a correct first step.",
    tests=[(["p2"], 1)],
)
S.leaf(
    "10a_iii",
    4,
    9,
    "2x³ − 11x² − 8x + 80 final answer | M1 for (x − 4)(2x + 5)(x − 4) oe B2 for "
    "2x³ − 8x² − 8x² + 5x² − 20x − 20x + 32x + 80 or for simplified 4 term expression of the correct form with "
    "3 terms correct in final answer or B1 for 3 terms correct out of 4 from x² − 4x − 4x + 16 or "
    "2x² − 8x + 5x − 20",
    [
        P("2x³ − 11x² − 8x + 80 final answer", 4),
        P("(x − 4)(2x + 5)(x − 4) oe", 1, "M"),
        P(
            "2x³ − 8x² − 8x² + 5x² − 20x − 20x + 32x + 80 or simplified 4 term expression of the correct form with "
            "3 terms correct in final answer",
            2,
            "B",
        ),
        P("3 terms correct out of 4 from x² − 4x − 4x + 16 or 2x² − 8x + 5x − 20", 1, "B"),
    ],
    rule=best("p1", tot("p2", best("p3", "p4"), cap=3)),
    notes="4 for the final answer; otherwise M1 for the product plus B2 (or B1) for the expansion as printed.",
    tests=[(["p2"], 1), (["p3"], 2), (["p2", "p3"], 3), (["p2", "p4"], 2), (["p2", "p3", "p4"], 3)],
)
S.leaf(
    "10b",
    2,
    10,
    "0 | M1 for g(−2) or 2(x − 4) + 5 oe or 3ˣ = 1 or g(f(2)) = 1",
    [P("0", 2), P("g(−2) or 2(x − 4) + 5 oe or 3ˣ = 1 or g(f(2)) = 1", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 for 0; otherwise M1 for a correct step.",
    tests=[(["p2"], 1)],
)

S.write()
