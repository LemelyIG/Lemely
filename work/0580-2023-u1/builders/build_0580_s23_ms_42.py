# ruff: noqa
# mypy: ignore-errors
# Overlay builder for this unit; strings are verbatim mark-scheme text.
"""Hand overlay for 0580_s23_ms_42 (0580 May/June 2023 paper 42), from the printed mark scheme pages."""

from ovhelp import P, Stem, best, tot

S = Stem("0580_s23_ms_42")

# ---------------- Q1 ----------------
S.leaf(
    "1a",
    3,
    4,
    "111 | 3 | M2 for 180 – (180 – 42)/2 oe or 42 + (180 – 42)/2 oe; or M1 for (180 – 42)/2 oe",
    [
        P("111", 3),
        P("180 − (180 − 42)/2 oe or 42 + (180 − 42)/2 oe", 2, "M"),
        P("(180 − 42)/2 oe", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="Full marks for 111; otherwise M2 or M1 for the method rows (levels of one route).",
)

S.leaf(
    "1b",
    3,
    4,
    "150 | 3 | M1 for k ÷ (3 + 4 + 5) [×p] where p = 1, 3, 4 or 5 or 5/12 oe; B1 for 360 used",
    [
        P("150", 3),
        P("k ÷ (3 + 4 + 5) [× p] where p = 1, 3, 4 or 5, or 5/12 oe", 1, "M"),
        P("360 used", 1, "B"),
    ],
    rule=best("p1", tot("p2", "p3", cap=2)),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 2)],
    notes="Full marks for 150; otherwise M1 and B1 are independent and add, up to 2.",
)

S.leaf(
    "1c",
    4,
    4,
    "3/5 cao nfww | 4 | B3 for 72/120; or B2 for [d =] 72 or [h =] 120; or M1 for 360 ÷ 5 oe isw "
    "or 180 – (360 ÷ 6) isw or for (6 – 2) × 180 [÷ 6]",
    [
        P("3/5 cao nfww", 4),
        P("72/120", 3, "B"),
        P("[d =] 72 or [h =] 120", 2, "B"),
        P("360 ÷ 5 oe isw or 180 − (360 ÷ 6) isw or (6 − 2) × 180 [÷ 6]", 1, "M"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 3), (["p3"], 2), (["p4"], 1)],
    notes="Full marks for 3/5 (cao nfww); otherwise the best of B3, B2 or M1.",
)

S.leaf(
    "1d",
    5,
    4,
    "x + 2x – 5 + x + 20 + 3x – 40 = 360 | M1 | Accept equivalent equation e.g. 7x – 25 = 360\n"
    "7x = 360 + 5 – 20 + 40 or better | M1 | FT their equation, accept e.g. 7x = 385\n"
    "x = 55 | B1\n"
    "55 and 125 or 105 and 75 | B1dep | Dep on M1M1B1. Accept 55 + 3 × 55 – 40 = 180 or 2 × 55 – 5 + 55 + 20 = 180. "
    "If B0 scored, SC1 for 55, 75, 105 and 125\n"
    "Opposite angles sum to 180 oe [so PQRS is a cyclic quadrilateral] | A1 | Dep on M1M1B1B1",
    [
        P(
            "x + 2x − 5 + x + 20 + 3x − 40 = 360 (accept equivalent equation, e.g. 7x − 25 = 360)",
            1,
            "M",
        ),
        P(
            "7x = 360 + 5 − 20 + 40 or better (accept e.g. 7x = 385)",
            1,
            "M",
            condition="FT their equation",
        ),
        P("x = 55", 1, "B"),
        P(
            "55 and 125 or 105 and 75 (accept 55 + 3 × 55 − 40 = 180 or 2 × 55 − 5 + 55 + 20 = 180)",
            1,
            "B",
            condition="dep on p1, p2, p3",
        ),
        P("55, 75, 105 and 125", 1, "SC", condition="If B0 scored for p4"),
        P(
            "Opposite angles sum to 180 oe [so PQRS is a cyclic quadrilateral]",
            1,
            "A",
            condition="dep on p1, p2, p3, p4",
        ),
    ],
    rule=tot("p1", "p2", "p3", best("p4", "p5"), "p6"),
    tests=[
        (["p1"], 1),
        (["p1", "p2", "p3"], 3),
        (["p1", "p2", "p3", "p5"], 4),
        (["p1", "p2", "p3", "p4"], 4),
    ],
    notes="Show-that question marked row by row (M1, M1, B1, B1dep, A1). The B1 for the angle pair is dep on M1M1B1; "
    "if that B1 is not scored, SC1 for 55, 75, 105 and 125. The final A1 is dep on M1M1B1B1.",
)

S.leaf(
    "1e",
    3,
    4,
    "48.7 or 48.69 to 48.70… | 3 | M2 for (360 – 50)/360 × 2 × π × 9 oe; or M1 for 50/360 × 2 × π × 9 oe",
    [
        P("48.7 or 48.69 to 48.70…", 3),
        P("(360 − 50)/360 × 2 × π × 9 oe", 2, "M"),
        P("50/360 × 2 × π × 9 oe", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="Full marks for the answer; otherwise M2 or M1.",
)

# ---------------- Q2 ----------------
S.leaf(
    "2a",
    3,
    4,
    "249.98 to 250[.0…] | 3 | M2 for 830 – 500 × 1.16 or M1 for 500 × 1.16 OR M1 for 830 ÷ 1.16, "
    "M1 for (their 715.5… – 500) × 1.16",
    [
        P("249.98 to 250[.0…]", 3),
        P("830 − 500 × 1.16", 2, "M"),
        P("500 × 1.16", 1, "M"),
        P("830 ÷ 1.16", 1, "M", alt=True),
        P("(their 715.5… − 500) × 1.16", 1, "M", alt=True),
    ],
    rule=best("p1", "p2", "p3", tot("p4", "p5", cap=2)),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1), (["p5"], 1), (["p4", "p5"], 2)],
    notes="Full marks for the answer. Route 1: M2 for 830 − 500 × 1.16 or M1 for 500 × 1.16. "
    "OR route 2: M1 for 830 ÷ 1.16 and M1 for (their 715.5… − 500) × 1.16, adding to 2.",
)

S.leaf(
    "2b_i",
    2,
    5,
    "33.5 or 33.51… | 2 | M1 for 12 400/37 000 [×100] oe. If 0 scored, SC1 for answer 66.5 or 66.48 to 66.49",
    [
        P("33.5 or 33.51…", 2),
        P("12 400/37 000 [× 100] oe", 1, "M"),
        P("answer 66.5 or 66.48 to 66.49", 1, "SC", condition="If 0 scored"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 1), (["p3"], 1)],
    notes="Full marks for the answer; otherwise M1; if 0 scored, SC1 for the answer 66.5 or 66.48 to 66.49.",
)

S.leaf(
    "2b_ii",
    2,
    5,
    "38 184 cao | 2 | M1 for 37 000 × (1 + 3.2/100) oe or B1 for 1184",
    [P("38 184 cao", 2), P("37 000 × (1 + 3.2/100) oe", 1, "M"), P("1184", 1, "B")],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 1)],
    notes="Full marks for 38 184 (cao); otherwise M1 or B1 (one mark at most).",
)

S.leaf(
    "2c_i",
    3,
    5,
    "441 or 440.6 or 440.64 to 440.65 | 3 | B2 for answer 3941 or 3940.6 or 3940.64 to 3940.65; "
    "or M2 for 3500 × (1 + 2.4/100)^5 – 3500; or M1 for 3500 × (1 + 2.4/100)^5 oe isw",
    [
        P("441 or 440.6 or 440.64 to 440.65", 3),
        P("answer 3941 or 3940.6 or 3940.64 to 3940.65", 2, "B"),
        P("3500 × (1 + 2.4/100)⁵ − 3500", 2, "M"),
        P("3500 × (1 + 2.4/100)⁵ oe isw", 1, "M"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 2), (["p3"], 2), (["p4"], 1)],
    notes="Full marks for the interest; otherwise the best of B2 (final amount as answer), M2 or M1.",
)

S.leaf(
    "2c_ii",
    3,
    5,
    "16 | 3 | B2 for 15[.0] nfww to 15.1; or M2 for 3500 × (1 + 2.4/100)^15 oe seen or 3500 × (1 + 2.4/100)^16 oe seen; "
    "or M1 for (3500 or their 3941) × (1 + 2.4/100)^n associated with 5000 oe",
    [
        P("16", 3),
        P("15[.0] nfww to 15.1", 2, "B"),
        P("3500 × (1 + 2.4/100)¹⁵ oe seen or 3500 × (1 + 2.4/100)¹⁶ oe seen", 2, "M"),
        P("(3500 or their 3941) × (1 + 2.4/100)ⁿ associated with 5000 oe", 1, "M"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 2), (["p3"], 2), (["p4"], 1)],
    notes="Full marks for 16; otherwise the best of B2, M2 or M1.",
)

# ---------------- Q3 ----------------
S.leaf(
    "3a_i",
    3,
    5,
    "(x + 3)(2x + 5)/2 = 60 | M1 | Accept (x + 3)(2x + 5) = 2 × 60 or 120. Accept e.g. (x + 3)(x + 2.5) = 60 "
    "without division by 2 shown for M1 (but not A1)\n"
    "2x² + 6x + 5x + 15 seen | B1 | Accept 2x² + 11x + 15 seen\n"
    "2x² + 11x – 105 = 0 | A1 | Correct completion after M1B1 with the fraction seen removed with no errors or omissions seen",
    [
        P(
            "(x + 3)(2x + 5)/2 = 60 (accept (x + 3)(2x + 5) = 2 × 60 or 120; accept e.g. (x + 3)(x + 2.5) = 60 "
            "without division by 2 shown for M1 but not A1)",
            1,
            "M",
        ),
        P("2x² + 6x + 5x + 15 seen (accept 2x² + 11x + 15 seen)", 1, "B"),
        P(
            "2x² + 11x − 105 = 0: correct completion after M1B1 with the fraction seen removed with no errors or "
            "omissions seen",
            1,
            "A",
            condition="dep on p1, p2",
        ),
    ],
    rule=tot("p1", "p2", "p3"),
    tests=[(["p1"], 1), (["p2"], 1), (["p1", "p2"], 2)],
    notes="Show-that question marked row by row: M1 for the area equation, B1 for the expansion, A1 for correct "
    "completion after M1B1 with the fraction removed and no errors or omissions.",
)

S.leaf(
    "3a_ii",
    3,
    5,
    "(2x + 21)(x – 5) [= 0] | M2 | M1 for partial factors 2x(x – 5) + 21(x – 5) [= 0] or x(2x + 21) – 5(2x + 21) [= 0] "
    "OR (2x + a)(x + b) [= 0] where ab = –105 or 2b + a = 11\n"
    "–10.5 and 5 | B1",
    [
        P("(2x + 21)(x − 5) [= 0]", 2, "M"),
        P("partial factors 2x(x − 5) + 21(x − 5) [= 0] or x(2x + 21) − 5(2x + 21) [= 0]", 1, "M"),
        P("(2x + a)(x + b) [= 0] where ab = −105 or 2b + a = 11", 1, "M", alt=True),
        P("−10.5 and 5", 1, "B"),
    ],
    rule=tot(best("p1", "p2", "p3"), "p4"),
    tests=[(["p1"], 2), (["p2"], 1), (["p3"], 1), (["p4"], 1), (["p2", "p4"], 2)],
    notes="Solve by factorisation, marked row by row: M2 for the correct factors (or M1 for partial factors, "
    "or OR M1 for (2x + a)(x + b) with ab = −105 or 2b + a = 11), then B1 for −10.5 and 5.",
)

S.leaf(
    "3a_iii",
    3,
    6,
    "61.9 or 61.92 to 61.93 | 3 | M2 for tan = (2 × their 5 + 5)/(their 5 + 3) oe; or B1FT for 2 × their 5 + 5 and their 5 + 3",
    [
        P("61.9 or 61.92 to 61.93", 3),
        P("tan = (2 × their 5 + 5)/(their 5 + 3) oe", 2, "M"),
        P("2 × their 5 + 5 and their 5 + 3", 1, "B", condition="FT their 5"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="Full marks for the angle; otherwise M2 or B1FT.",
)

S.leaf(
    "3b_i",
    1,
    6,
    "28.1 or 28.07 to 28.08 | 1 | FT their 90 – their (a)(iii) unless their (a)(iii) < 45, in which case FT their (a)(iii)",
    [
        P(
            "28.1 or 28.07 to 28.08",
            1,
            condition="FT their 90 − their (a)(iii) unless their (a)(iii) < 45, in which case FT their (a)(iii)",
        )
    ],
    notes="One mark for the answer; FT 90 − their (a)(iii), unless their (a)(iii) < 45, in which case FT their (a)(iii).",
)

S.leaf(
    "3b_ii",
    3,
    6,
    "10 | 3 | M2 for (their 5 + 3) × √(93.75/60) oe; or M1 for √(93.75/60) or √(60/93.75) oe seen "
    "or ((their 5 + 3)/x)² = 60/93.75 oe",
    [
        P("10", 3),
        P("(their 5 + 3) × √(93.75/60) oe", 2, "M"),
        P("√(93.75/60) or √(60/93.75) oe seen, or ((their 5 + 3)/x)² = 60/93.75 oe", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="Full marks for 10; otherwise M2 or M1.",
)

# ---------------- Q4 ----------------
S.leaf("4a_i", 1, 6, "1.65 < h ≤ 1.8 | 1", [P("1.65 < h ≤ 1.8", 1)])

S.leaf(
    "4a_ii",
    4,
    6,
    "1.63875 | 4 | M1 for midpoints soi; M1 for use of ∑fh with h in correct interval including both boundaries; "
    "M1dep on 2nd M1 for ∑fh ÷ 80",
    [
        P("1.63875", 4),
        P("midpoints soi", 1, "M"),
        P("use of ∑fh with h in correct interval including both boundaries", 1, "M"),
        P("∑fh ÷ 80", 1, "M", condition="dep on p3"),
    ],
    rule=best("p1", tot("p2", "p3", "p4", cap=3)),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 2), (["p2", "p3", "p4"], 3), (["p3", "p4"], 2)],
    notes="Full marks for 1.63875; otherwise M1 for midpoints, M1 for ∑fh with h in the correct intervals "
    "(boundaries included), and M1 for ∑fh ÷ 80, which is dep on the second M1; at most 3 without the answer.",
)

S.leaf("4b_i", 1, 6, "1/40 oe | 1", [P("1/40 oe", 1)])

S.leaf(
    "4b_ii",
    3,
    6,
    "63/395 oe | 3 | M2 for 56/80 × 9/79 [× 2] oe; or B1 for 56/80 or 9/79 or 9/80 or 56/79 oe seen. "
    "If 0 or B1 scored, instead award SC2 for answer 117/632 oe or SC1 for answer 63/400 oe",
    [
        P("63/395 oe", 3),
        P("56/80 × 9/79 [× 2] oe", 2, "M"),
        P("56/80 or 9/79 or 9/80 or 56/79 oe seen", 1, "B"),
        P("answer 117/632 oe", 2, "SC", condition="If 0 or B1 scored"),
        P("answer 63/400 oe", 1, "SC", condition="If 0 or B1 scored"),
    ],
    rule=best("p1", "p2", "p3", "p4", "p5"),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 2), (["p5"], 1), (["p3", "p4"], 2)],
    notes="Full marks for 63/395; otherwise M2 or B1. If 0 or B1 scored, instead award SC2 for the answer 117/632 "
    "or SC1 for the answer 63/400.",
)

S.leaf(
    "4c_i",
    2,
    6,
    "15, 39, 71, 80 | 2 | B1 for 3 correct or M1 for 1 error in addition with other values then consistent",
    [
        P("15, 39, 71, 80", 2),
        P("3 of the 4 values 15, 39, 71, 80 correct", 1, "B"),
        P("1 error in addition with other values then consistent", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 1), (["p3"], 1)],
    notes="Full marks for all four cumulative frequencies; otherwise B1 for 3 correct or M1 for one addition error "
    "with the later values consistent.",
)

S.leaf(
    "4c_ii",
    3,
    7,
    "Correct curve | 3 | B1 for correct horizontal placement for 5 plots; B1FT for correct vertical placement for 5 plots; "
    "B1FT dep on at least B1 for reasonable increasing curve or polygon through their 5 points. "
    "If 0 scored SC1 FT for 4 out of 5 points correctly plotted",
    [
        P(
            "Correct curve: cumulative frequency curve through (1.4, 2), (1.5, 15), (1.65, 39), (1.8, 71), (1.9, 80)",
            3,
        ),
        P(
            "correct horizontal placement for 5 plots (at the upper boundaries 1.4, 1.5, 1.65, 1.8, 1.9)",
            1,
            "B",
        ),
        P("correct vertical placement for 5 plots", 1, "B", condition="FT their (c)(i)"),
        P(
            "reasonable increasing curve or polygon through their 5 points",
            1,
            "B",
            condition="FT; dep on at least B1 (p2 or p3)",
        ),
        P("4 out of 5 points correctly plotted", 1, "SC", condition="If 0 scored; FT"),
    ],
    rule=best("p1", tot("p2", "p3", "p4"), "p5"),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 2), (["p2", "p3", "p4"], 3), (["p5"], 1)],
    notes="Drawn answer. B1 for the 5 plots at the correct heights' upper boundaries (horizontal), B1FT for the correct "
    "cumulative frequencies (vertical, FT their (c)(i)), B1FT for a reasonable increasing curve or polygon "
    "through their 5 points, dep on at least one of the first two B1s. If 0 scored, SC1 FT for 4 of 5 points "
    "correctly plotted. The scheme prints no picture; the plotted points (1.4, 2), (1.5, 15), (1.65, 39), "
    "(1.8, 71), (1.9, 80) come from the printed (c)(i) answer and the upper class boundaries in the question.",
)

S.leaf(
    "4d_i",
    2,
    7,
    "Strict FT their UQ – their LQ | 2dep | B1dep for their UQ or their LQ seen. Dep on increasing curve/polygon for 2 marks or B1",
    [
        P(
            "Strict FT their UQ − their LQ",
            2,
            condition="dep on increasing curve/polygon in (c)(ii)",
        ),
        P(
            "their UQ or their LQ seen",
            1,
            "B",
            condition="dep on increasing curve/polygon in (c)(ii)",
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Read from the candidate's own diagram: 2 marks for their UQ − their LQ (strict FT), or B1 for their UQ or "
    "their LQ seen. Both the 2 marks and the B1 depend on an increasing curve/polygon in (c)(ii).",
)

S.leaf(
    "4d_ii",
    2,
    7,
    "Strict FT their reading at 48 | 2dep | B1 for 48 written",
    [
        P(
            "Strict FT their reading at 48",
            2,
            condition="dep on increasing curve/polygon in (c)(ii)",
        ),
        P("48 written", 1, "B"),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="The 60th percentile is read from the candidate's own diagram at cumulative frequency 48 (strict FT); "
    "the 2 marks are dep (printed 2dep), as in (d)(i) on an increasing curve/polygon. B1 for 48 written. "
    "The row prints only '2dep'; the dependency is taken from (d)(i), which prints 'Dep on increasing "
    "curve/polygon for 2 marks or B1' (checked on page 7).",
)

# ---------------- Q5 ----------------
S.leaf(
    "5a_i",
    2,
    7,
    "251 or 251.3 to 251.4 | 2 | M1 for 1/3 × π × 4² × 15 oe",
    [P("251 or 251.3 to 251.4", 2), P("1/3 × π × 4² × 15 oe", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for the volume; otherwise M1 for the method.",
)

S.leaf(
    "5a_ii",
    5,
    7,
    "79.5 or 79.51… | 5 | M3 for π × 4 × √(4² + 15²) oe; or M2 for √(15² + 4²) oe; or M1 for [l² =] 4² + 15² oe "
    "or π × 4 × their l; M1 for their curved surface area/(their curved surface area + π × 4²) [×100] oe",
    [
        P("79.5 or 79.51…", 5),
        P("π × 4 × √(4² + 15²) oe", 3, "M"),
        P("√(15² + 4²) oe", 2, "M"),
        P("[l² =] 4² + 15² oe or π × 4 × their l", 1, "M"),
        P("their curved surface area/(their curved surface area + π × 4²) [× 100] oe", 1, "M"),
    ],
    rule=best("p1", tot(best("p2", "p3", "p4"), "p5", cap=4)),
    tests=[
        (["p2"], 3),
        (["p3"], 2),
        (["p4"], 1),
        (["p5"], 1),
        (["p2", "p5"], 4),
        (["p4", "p5"], 2),
    ],
    notes="Full marks for the percentage; otherwise the best of M3/M2/M1 for the curved surface area, plus M1 for "
    "the percentage method; at most 4 without the answer.",
)

S.leaf(
    "5b_i",
    3,
    7,
    "13 min 20 sec | 3 | B2 for 800 or 40/3 oe seen; or M1 for figs 3 ÷ figs 375 or figs 3 ÷ 22 500",
    [
        P("13 min 20 sec", 3),
        P("800 or 40/3 oe seen", 2, "B"),
        P("figs 3 ÷ figs 375 or figs 3 ÷ 22 500", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="Full marks for 13 min 20 sec; otherwise B2 or M1.",
)

S.leaf(
    "5b_ii",
    3,
    7,
    "0.472 or 0.4715 to 0.4716… | 3 | M2 for π × 0.45² × h = 0.3 or π × 45² × h = 300 000 oe; "
    "or M1 for π × figs45² × h = figs3 oe",
    [
        P("0.472 or 0.4715 to 0.4716…", 3),
        P("π × 0.45² × h = 0.3 or π × 45² × h = 300 000 oe", 2, "M"),
        P("π × figs45² × h = figs3 oe", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="Full marks for the depth; otherwise M2 or M1.",
)

# ---------------- Q6 ----------------
S.leaf(
    "6a_i",
    2,
    7,
    "1/5, 2/7, 3/9 final answer | 2 | B1 for 2 correct terms isw or for 0.2 and (0.286 or 0.2857…) and 0.333…",
    [
        P("1/5, 2/7, 3/9 final answer", 2),
        P("2 correct terms isw, or 0.2 and (0.286 or 0.2857…) and 0.333…", 1, "B"),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for the three fractions as final answer; otherwise B1.",
)

S.leaf(
    "6a_ii",
    2,
    7,
    "36 | 2 | M1 for k = 12(2k + 3)/25 or better",
    [P("36", 2), P("k = 12(2k + 3)/25 or better", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for 36; otherwise M1 for the equation.",
)

S.leaf(
    "6b_i",
    2,
    8,
    "n³ + 5 oe final answer | 2 | B1 for any cubic or common third differences of 6 (at least 2) "
    "or for correct answer seen and spoilt",
    [
        P("n³ + 5 oe final answer", 2),
        P(
            "any cubic, or common third differences of 6 (at least 2), or correct answer seen and spoilt",
            1,
            "B",
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for n³ + 5 as final answer; otherwise B1.",
)

S.leaf(
    "6b_ii",
    2,
    8,
    "100 × 2^(1–n) oe final answer | 2 | B1 for 2^(–n [+k]) oe or (1/2)^(n [+k]) oe in answer "
    "or for correct answer seen and spoilt",
    [
        P("100 × 2^(1−n) oe final answer", 2),
        P(
            "2^(−n [+k]) oe or (1/2)^(n [+k]) oe in answer, or correct answer seen and spoilt",
            1,
            "B",
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for 100 × 2^(1−n) as final answer; otherwise B1.",
)

# ---------------- Q7 ----------------
S.leaf(
    "7a",
    5,
    8,
    "Angle CAB = 52 | B1\n"
    "180 – 52 – sin⁻¹(60 sin their 52/87) | M3 | M2 for [sin[...] =] 60 sin their 52/87 oe; "
    "or M1 for 60/sin B = 87/sin their 52 oe\n"
    "95.08… | A1",
    [
        P("Angle CAB = 52", 1, "B"),
        P("180 − 52 − sin⁻¹((60 sin their 52)/87)", 3, "M"),
        P("[sin[...] =] (60 sin their 52)/87 oe", 2, "M"),
        P("60/sin B = 87/sin their 52 oe", 1, "M"),
        P("95.08…", 1, "A"),
    ],
    rule=tot("p1", best("p2", "p3", "p4"), "p5"),
    tests=[(["p1"], 1), (["p3"], 2), (["p4"], 1), (["p1", "p2"], 4), (["p1", "p3"], 3)],
    notes="Show-that question marked row by row: B1 for angle CAB = 52, then M3 for the full method "
    "(or M2 for the sine of angle B, or M1 for the sine rule), then A1 for 95.08… seen.",
)

S.leaf(
    "7b",
    6,
    8,
    "77.1 or 77.08 to 77.11 | 6 | B4 for dist travelled = 256.9 to 257[.0…]; or B3 for [AB =] 109.9 to 110[.0…]; "
    "or M3 for 60 + 87 + √(60² + 87² – 2 × 60 × 87 × cos 95.1) oe; or M2 for √(60² + 87² – 2 × 60 × 87 × cos 95.1) oe "
    "or AB² = 12093.… to 12097.… or 87 sin 95.1/sin their 52 oe; or M1 for AB² = 60² + 87² – 2 × 60 × 87 × cos 95.1 oe "
    "or sin 95.1/AB = sin their 52/87 oe; M1 for their total distance ÷ 3 20/60 oe",
    [
        P("77.1 or 77.08 to 77.11", 6),
        P("dist travelled = 256.9 to 257[.0…]", 4, "B"),
        P("[AB =] 109.9 to 110[.0…]", 3, "B"),
        P("60 + 87 + √(60² + 87² − 2 × 60 × 87 × cos 95.1) oe", 3, "M"),
        P(
            "√(60² + 87² − 2 × 60 × 87 × cos 95.1) oe, or AB² = 12093.… to 12097.…, or (87 sin 95.1)/(sin their 52) oe",
            2,
            "M",
        ),
        P(
            "AB² = 60² + 87² − 2 × 60 × 87 × cos 95.1 oe, or (sin 95.1)/AB = (sin their 52)/87 oe",
            1,
            "M",
        ),
        P("their total distance ÷ 3 20/60 oe", 1, "M"),
    ],
    rule=best("p1", tot(best("p2", "p3", "p4", "p5", "p6"), "p7", cap=5)),
    tests=[
        (["p2"], 4),
        (["p3"], 3),
        (["p4"], 3),
        (["p5"], 2),
        (["p6"], 1),
        (["p7"], 1),
        (["p2", "p7"], 5),
        (["p6", "p7"], 2),
    ],
    notes="Full marks for the speed; otherwise the best of B4/B3/M3/M2/M1 for the distance, plus M1 for their total "
    "distance ÷ 3 20/60 (3 hours 20 minutes); at most 5 without the answer.",
)

# ---------------- Q8 ----------------
S.leaf(
    "8a_i",
    2,
    8,
    "Correct expansion of a pair of brackets x² – 4x + [1]x – 4 or x² – 4x – 2x + 8 or x² + [1]x – 2x – 2 | M1 | "
    "accept x² – 3x – 4 or x² – 6x + 8 or x² – [1]x – 2\n"
    "x³ – 4x² + x² – 4x – 2x² + 8x – 2x + 8 leading to and stating [y =] x³ – 5x² + 2x + 8 | A1 | "
    "Accept x³ – 3x² – 4x – 2x² + 6x + 8 or x³ – 6x² + [1]x² + 8x – 6x + 8 or x³ – [1]x² – 2x – 4x² + 4x + 8 "
    "leading to and stating [y =] x³ – 5x² + 2x + 8",
    [
        P(
            "Correct expansion of a pair of brackets: x² − 4x + [1]x − 4 or x² − 4x − 2x + 8 or x² + [1]x − 2x − 2 "
            "(accept x² − 3x − 4 or x² − 6x + 8 or x² − [1]x − 2)",
            1,
            "M",
        ),
        P(
            "x³ − 4x² + x² − 4x − 2x² + 8x − 2x + 8 leading to and stating [y =] x³ − 5x² + 2x + 8 "
            "(accept x³ − 3x² − 4x − 2x² + 6x + 8 or x³ − 6x² + [1]x² + 8x − 6x + 8 or x³ − [1]x² − 2x − 4x² + 4x + 8 "
            "leading to and stating [y =] x³ − 5x² + 2x + 8)",
            1,
            "A",
        ),
    ],
    rule=tot("p1", "p2"),
    tests=[(["p1"], 1)],
    notes="Show-that question marked row by row: M1 for a correct expansion of one pair of brackets, A1 for the full "
    "expansion with all terms shown leading to and stating x³ − 5x² + 2x + 8.",
)

S.leaf(
    "8a_ii",
    4,
    9,
    "Correct labelled sketch: positive cubic, crossing x-axis at –1, 2 and 4 only, crossing y-axis at 8 only [picture] | 4 | "
    "B1 for positive cubic; B2 for three intercepts only with x-axis labelled at –1, 2 and 4 "
    "or B1 for 1 or 2 correctly labelled x-intercepts; B1 for a single intercept on y-axis labelled at 8 but not if line y = 8",
    [
        P(
            "Correct labelled sketch: positive cubic, crossing x-axis at −1, 2 and 4 only, crossing y-axis at 8 only",
            4,
        ),
        P("positive cubic", 1, "B"),
        P("three intercepts only with x-axis, labelled at −1, 2 and 4", 2, "B"),
        P("1 or 2 correctly labelled x-intercepts", 1, "B"),
        P("a single intercept on y-axis labelled at 8 (but not if line y = 8)", 1, "B"),
    ],
    rule=best("p1", tot("p2", best("p3", "p4"), "p5")),
    tests=[
        (["p2"], 1),
        (["p3"], 2),
        (["p4"], 1),
        (["p5"], 1),
        (["p2", "p3"], 3),
        (["p2", "p4", "p5"], 3),
        (["p2", "p3", "p5"], 4),
    ],
    notes="Drawn answer. B1 for a positive cubic shape, B2 for exactly three x-intercepts labelled −1, 2 and 4 (or B1 "
    "for 1 or 2 correctly labelled x-intercepts), B1 for a single y-intercept labelled 8 (not if the line y = 8 "
    "is drawn); these add. The printed picture shows a positive cubic rising from the bottom left, crossing the "
    "x-axis, turning at a maximum above the x-axis just right of the y-axis, falling through the x-axis to a "
    "minimum below it, then rising steeply through the x-axis again (unlabelled).",
)

S.leaf(
    "8b",
    7,
    9,
    "3x² – 10x – 8 [= 0] | M3 | B2 for derivative = 3x² – 10x + 2 isw OR B1 for derivative with 3x² or –10x given in "
    "expression isw, M1dep on B1 for their first derivative = 10\n"
    "x = 4 and x = –2/3 | B1\n"
    "(4, 0) and (–2/3, 112/27) oe | B1\n"
    "[y =] 10x – 40 and [y =] 10x + 292/27 | B2 | B1 for each or for two different equations of the form "
    "[y =] 10x + c (c must be numeric) or for c = –40 and 292/27",
    [
        P("3x² − 10x − 8 [= 0]", 3, "M"),
        P("derivative = 3x² − 10x + 2 isw", 2, "B"),
        P("derivative with 3x² or −10x given in expression isw", 1, "B"),
        P("their first derivative = 10", 1, "M", condition="dep on p3"),
        P("x = 4 and x = −2/3", 1, "B"),
        P("(4, 0) and (−2/3, 112/27) oe", 1, "B"),
        P("[y =] 10x − 40 and [y =] 10x + 292/27", 2, "B"),
        P("[y =] 10x − 40", 1, "B"),
        P("[y =] 10x + 292/27", 1, "B"),
        P("two different equations of the form [y =] 10x + c (c must be numeric)", 1, "B"),
        P("c = −40 and 292/27", 1, "B"),
    ],
    rule=tot(
        best("p1", "p2", tot("p3", "p4")), "p5", "p6", best("p7", tot("p8", "p9"), "p10", "p11")
    ),
    tests=[
        (["p2"], 2),
        (["p3", "p4"], 2),
        (["p3"], 1),
        (["p5"], 1),
        (["p6"], 1),
        (["p8"], 1),
        (["p8", "p9"], 2),
        (["p10"], 1),
        (["p11"], 1),
        (["p1", "p5", "p6"], 5),
        (["p2", "p5", "p6", "p10"], 5),
    ],
    notes="Marked row by row (M3, B1, B1, B2). First row: M3 for 3x² − 10x − 8 = 0, or B2 for the correct derivative, "
    "OR B1 for a derivative with 3x² or −10x and M1dep on that B1 for their derivative = 10. Then B1 for both "
    "x-values, B1 for both points, and B2 for both tangent equations (B1 for each, or B1 for two different "
    "equations y = 10x + c with numeric c, or B1 for c = −40 and 292/27).",
)

# ---------------- Q9 ----------------
S.leaf(
    "9a_i",
    2,
    9,
    "27x⁶y¹² final answer | 2 | B1 for two terms correct in answer e.g. 27x⁶yᵏ or 27xᵏy¹² or kx⁶y¹² "
    "or for correct answer seen then spoilt",
    [
        P("27x⁶y¹² final answer", 2),
        P(
            "two terms correct in answer e.g. 27x⁶yᵏ or 27xᵏy¹² or kx⁶y¹², or correct answer seen then spoilt",
            1,
            "B",
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for 27x⁶y¹² as final answer; otherwise B1.",
)

S.leaf(
    "9a_ii",
    3,
    10,
    "x²⁴y¹²/64 final answer | 3 | B2 for final answer with two correct elements or final answer 64/(x²⁴y¹²) or "
    "64⁻¹/(x⁻²⁴y⁻¹²) or better or for correct answer seen; or B1 for 64 or x²⁴ or y¹² seen in final answer "
    "or final answer k/(x⁻²⁴y⁻¹²); or M1 for first correct step seen eg (x¹⁶y⁸/16)^[3/2] or (4/(x⁸y⁴))^[–3] "
    "or (4096/(x⁴⁸y²⁴))^[–1/2]",
    [
        P("x²⁴y¹²/64 final answer", 3),
        P(
            "final answer with two correct elements, or final answer 64/(x²⁴y¹²) or 64⁻¹/(x⁻²⁴y⁻¹²) or better, "
            "or correct answer seen",
            2,
            "B",
        ),
        P("64 or x²⁴ or y¹² seen in final answer, or final answer k/(x⁻²⁴y⁻¹²)", 1, "B"),
        P(
            "first correct step seen, e.g. (x¹⁶y⁸/16)^[3/2] or (4/(x⁸y⁴))^[−3] or (4096/(x⁴⁸y²⁴))^[−1/2]",
            1,
            "M",
        ),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1), (["p3", "p4"], 1)],
    notes="Full marks for x²⁴y¹²/64 as final answer; otherwise the best of B2, B1 or M1.",
)

S.leaf("9b_i", 1, 10, "(x + 3)(x – 3) final answer | 1", [P("(x + 3)(x − 3) final answer", 1)])

S.leaf(
    "9b_ii",
    3,
    10,
    "(x + 3)/(2y + 5) final answer | 3 | M2 for (x – 3)(2y + 5) or M1 for 2y(x – 3) + 5(x – 3) or x(2y + 5) – 3(2y + 5)",
    [
        P("(x + 3)/(2y + 5) final answer", 3),
        P("(x − 3)(2y + 5)", 2, "M"),
        P("2y(x − 3) + 5(x − 3) or x(2y + 5) − 3(2y + 5)", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="Full marks for (x + 3)/(2y + 5) as final answer; otherwise M2 for the factorised denominator or M1 for "
    "partial factorisation.",
)

S.leaf(
    "9c",
    6,
    10,
    "5x² + 4x – 20 [= 0] oe or 5y² – 78y + 221 [= 0] oe | M2 | M1 for 7 – 2x = 5x² + 2x – 13 oe seen "
    "or y = 5((7 – y)/2)² + 2((7 – y)/2) – 13 oe seen\n"
    "(–4 ± √((4)² – 4(5)(–20)))/(2(5)) oe or –4/10 ± √(4 + (4/10)²) oe | M2 | FT their 3-term quadratic "
    "or M1 for √((4)² – 4(5)(–20)) or better or for (–4 + √q)/(2 × 5) or (–4 – √q)/(2 × 5) or for (x + 4/10)² oe\n"
    "x = 1.64 y = 3.72 and x = –2.44 y = 11.88 | B2 | B1 for one correct pair or both x-values correct "
    "or both y-values correct",
    [
        P("5x² + 4x − 20 [= 0] oe or 5y² − 78y + 221 [= 0] oe", 2, "M"),
        P(
            "7 − 2x = 5x² + 2x − 13 oe seen, or y = 5((7 − y)/2)² + 2((7 − y)/2) − 13 oe seen",
            1,
            "M",
        ),
        P("(−4 ± √((4)² − 4(5)(−20)))/(2(5)) oe", 2, "M", condition="FT their 3-term quadratic"),
        P("−4/10 ± √(4 + (4/10)²) oe", 2, "M", condition="FT their 3-term quadratic", alt=True),
        P(
            "√((4)² − 4(5)(−20)) or better, or (−4 + √q)/(2 × 5) or (−4 − √q)/(2 × 5), or (x + 4/10)² oe",
            1,
            "M",
            condition="FT their 3-term quadratic",
        ),
        P("x = 1.64, y = 3.72 and x = −2.44, y = 11.88", 2, "B"),
        P("one correct pair, or both x-values correct, or both y-values correct", 1, "B"),
    ],
    rule=tot(best("p1", "p2"), best("p3", "p4", "p5"), best("p6", "p7")),
    tests=[
        (["p1"], 2),
        (["p2"], 1),
        (["p3"], 2),
        (["p4"], 2),
        (["p5"], 1),
        (["p7"], 1),
        (["p1", "p3"], 4),
        (["p2", "p5", "p7"], 3),
    ],
    notes="Must show working; marked row by row (M2, M2, B2). M2 for the quadratic in x or the alternative in y "
    "(M1 for the substitution), M2 for the formula or completing the square, FT their 3-term quadratic (M1 "
    "for the discriminant, one root form or (x + 4/10)²), B2 for both solution pairs to 2 dp (B1 for one pair "
    "or both x-values or both y-values).",
)

# ---------------- Q10 ----------------
S.leaf(
    "10a",
    4,
    11,
    "13.9 or 13.85 to 13.86 | 4 | M3 for 2x² = 28² – 20² or better or x = (√(28² – 20²)) sin 45 oe; "
    "or M2 for x² + x² + 20² = 28² oe or sin 45 = x/√(28² – 20²); or M1 for any correct Pythag in 2D "
    "or their AC × sin 45 oe dep on trig/Pythagoras attempt for AC",
    [
        P("13.9 or 13.85 to 13.86", 4),
        P("2x² = 28² − 20² or better, or x = (√(28² − 20²)) sin 45 oe", 3, "M"),
        P("x² + x² + 20² = 28² oe, or sin 45 = x/√(28² − 20²)", 2, "M"),
        P(
            "any correct Pythag in 2D, or their AC × sin 45 oe dep on trig/Pythagoras attempt for AC",
            1,
            "M",
        ),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 3), (["p3"], 2), (["p4"], 1)],
    notes="Full marks for the length; otherwise the best of M3, M2 or M1.",
)

S.leaf(
    "10b",
    4,
    11,
    "51.9 or 51.87 to 51.88 | 4 | M3 for sin = (29 to 30)/(37 + 0.5) or (30 – 0.5)/(37 to 38) oe; "
    "or M2 for correct trig statement for correct angle with values in range 29 to 31 and 36 to 38; "
    "or M1 for 30 + 0.5 or 30 – 0.5 or 37 + 0.5 or 37 – 0.5 seen or for identifying correct angle RKM",
    [
        P("51.9 or 51.87 to 51.88", 4),
        P("sin = (29 to 30)/(37 + 0.5) or (30 − 0.5)/(37 to 38) oe", 3, "M"),
        P(
            "correct trig statement for correct angle with values in range 29 to 31 and 36 to 38",
            2,
            "M",
        ),
        P(
            "30 + 0.5 or 30 − 0.5 or 37 + 0.5 or 37 − 0.5 seen, or identifying correct angle RKM",
            1,
            "M",
        ),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 3), (["p3"], 2), (["p4"], 1)],
    notes="Full marks for the angle; otherwise the best of M3, M2 or M1.",
)

S.write()
