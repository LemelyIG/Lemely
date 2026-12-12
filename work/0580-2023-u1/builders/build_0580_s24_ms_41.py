# ruff: noqa
# mypy: ignore-errors
# Overlay builder for this unit; strings are verbatim mark-scheme text.
"""Hand overlay for 0580_s24_ms_41 (0580 May/June 2024 paper 41), from the printed pages 4-10."""

from ovhelp import P, Stem, best, tot

S = Stem("0580_s24_ms_41")

# ---------------- Q1 (page 4) ----------------
S.leaf("1a_i", 1, 4, "4.55 or 4.545…", [P("4.55 or 4.545…", 1)])

S.leaf(
    "1a_ii",
    2,
    4,
    "50 : 263 : 400 cao | M1 for a correct simplification from 250 000 : 1 315 000 : 2 000 000",
    [
        P("50 : 263 : 400 cao", 2),
        P("a correct simplification from 250 000 : 1 315 000 : 2 000 000", 1, "M"),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for 50 : 263 : 400 cao; otherwise M1 for a correct simplification of the ratio.",
)

S.leaf(
    "1a_iii",
    3,
    4,
    "83 cao | M2 for (43⅓/100) × (100 − 60 − 10) oe | or M1 for 100 − 60 − 10 seen",
    [P("83 cao", 3), P("(43⅓/100) × (100 − 60 − 10) oe", 2, "M"), P("100 − 60 − 10 seen", 1, "M")],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="M2 or M1 are levels of one method; award the best one.",
)

S.leaf(
    "1a_iv",
    3,
    4,
    "10 200 000 cao | B2 for 10 185 185 to 10 185 200 | or M1 for 5 500 000 ÷ 27 [× 50]",
    [
        P("10 200 000 cao", 3),
        P("10 185 185 to 10 185 200", 2, "B"),
        P("5 500 000 ÷ 27 [× 50]", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="B2 for the unrounded total, or M1 for the method; award the best one.",
)

S.leaf(
    "1a_v",
    3,
    4,
    "3.19 × 10⁷ or 3.190… × 10⁷ | B2 for 31903920 | or M1 for 60.7 × 60 × 24 × 365 | "
    "If B0 scored SC1 for correctly converting their number seen to standard form to 3sf or better",
    [
        P("3.19 × 10⁷ or 3.190… × 10⁷", 3),
        P("31903920", 2, "B"),
        P("60.7 × 60 × 24 × 365", 1, "M"),
        P(
            "correctly converting their number seen to standard form to 3sf or better",
            1,
            "SC",
            condition="If B0 scored",
        ),
    ],
    rule=best("p1", "p2", tot("p3", "p4")),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1), (["p3", "p4"], 2)],
    notes="B2 for 31903920, or M1 for the method; if B2 is not scored, SC1 for correctly converting their "
    "number to standard form to 3sf or better (here allowed alongside the M1, up to 2). Print reads 'If B0 scored "
    "SC1'; any route without B2 is capped at 2, the same as B2, so the reading does not change the maximum.",
)

S.leaf(
    "1b",
    3,
    4,
    "2095 nfww | M2 for 6445 − C where 4300 ⩽ C < 4400 oe or A − 4350 where 6440 < A ⩽ 6450 oe | "
    "or M1 for 6440 + 5 or 6440 − 5 or 4400 + 50 or 4400 − 50 seen oe",
    [
        P("2095 nfww", 3),
        P("6445 − C where 4300 ⩽ C < 4400 oe, or A − 4350 where 6440 < A ⩽ 6450 oe", 2, "M"),
        P("6440 + 5 or 6440 − 5 or 4400 + 50 or 4400 − 50 seen oe", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="M2 or M1 are levels of one method; award the best one.",
)

# ---------------- Q2 (page 4) ----------------
S.leaf(
    "2a_i",
    1,
    4,
    "Triangle at (2, 1) (1, 3) (5, 3)",
    [P("Triangle at (2, 1) (1, 3) (5, 3)", 1)],
    notes="Drawn answer: image of T after reflection in the x-axis, with vertices (2, 1), (1, 3), (5, 3).",
)

S.leaf(
    "2a_ii",
    2,
    4,
    "Triangle at (−4, −5) (−3, −3) (0, −5) | B1 for translation by column vector (−5, k) or (k, −2)",
    [
        P("Triangle at (−4, −5) (−3, −3) (0, −5)", 2),
        P("translation by column vector (−5 top, k bottom) or (k top, −2 bottom)", 1, "B"),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Drawn answer: translated triangle with vertices (−4, −5), (−3, −3), (0, −5). B1 for a translation "
    "with the correct x-component −5 or the correct y-component −2.",
)

S.leaf(
    "2a_iii",
    2,
    4,
    "Triangle at (−2.5, 2) (−4, 3) (−2, 3) | B1 for enlargement by sf −1/2 with any centre",
    [
        P("Triangle at (−2.5, 2) (−4, 3) (−2, 3)", 2),
        P("enlargement by sf −1/2 with any centre", 1, "B"),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Drawn answer: enlarged triangle with vertices (−2.5, 2), (−4, 3), (−2, 3). B1 for an enlargement "
    "of scale factor −1/2 about any other centre.",
)

S.leaf(
    "2b",
    3,
    4,
    "14.4 | M2 for [10 ×] 3² × (2/5)² oe | or M1 for 3² or (2/5)² soi",
    [P("14.4", 3), P("[10 ×] 3² × (2/5)² oe", 2, "M"), P("3² or (2/5)² soi", 1, "M")],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="M2 or M1 are levels of one method; award the best one.",
)

# ---------------- Q3 (pages 4-5) ----------------
S.leaf(
    "3a_i",
    2,
    4,
    "80 | M1 for (1/4) × 5 × 8²",
    [P("80", 2), P("(1/4) × 5 × 8²", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)

S.leaf(
    "3a_ii",
    2,
    4,
    "5 | M1 for [y² =] (15 × 4)/2.4 oe",
    [P("5", 2), P("[y² =] (15 × 4)/2.4 oe", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)

S.leaf(
    "3b",
    3,
    5,
    "(5x + 23)/((x − 1)(2x + 5)) or (5x + 23)/(2x² + 3x − 5) final answer | "
    "B1 for 4(2x + 5) − 3(x − 1) oe isw | B1 for common denominator = (x − 1)(2x + 5) oe isw",
    [
        P("(5x + 23)/((x − 1)(2x + 5)) or (5x + 23)/(2x² + 3x − 5) final answer", 3),
        P("4(2x + 5) − 3(x − 1) oe isw", 1, "B"),
        P("common denominator = (x − 1)(2x + 5) oe isw", 1, "B"),
    ],
    rule=best("p1", tot("p2", "p3", cap=2)),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 2)],
    notes="Full marks for the final answer; otherwise the two B1 marks add up (max 2).",
)

S.leaf(
    "3c",
    3,
    5,
    "2x³ − 13x² + 8x + 48 final answer | B2 for correct expansion of 3 brackets but unsimplified "
    "or for simplified four-term expression of correct form with 3 terms correct | "
    "or B1 for correct expansion of two brackets with at least 3 terms out of 4 correct",
    [
        P("2x³ − 13x² + 8x + 48 final answer", 3),
        P("correct expansion of 3 brackets but unsimplified", 2, "B"),
        P("simplified four-term expression of correct form with 3 terms correct", 2, "B"),
        P("correct expansion of two brackets with at least 3 terms out of 4 correct", 1, "B"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 2), (["p3"], 2), (["p4"], 1)],
    notes="B2 or B1 are levels; award the best one.",
)

S.leaf(
    "3d",
    3,
    5,
    "8x¹²/y⁶ or 8x¹²y⁻⁶ final answer | B2 for two elements correct in final answer "
    "or for correct answer seen then spoiled or for correct expression where all parts of the power have "
    "been dealt with or for ( )⁻¹ or (2x⁴/y²)³ | or B1 for 8 or y⁶ or y⁻⁶ or x¹² correct in final answer "
    "or for (16x¹⁶/y⁸)^(3/4) or (y²/(2x⁴))⁻³",
    [
        P("8x¹²/y⁶ or 8x¹²y⁻⁶ final answer", 3),
        P("two elements correct in final answer", 2, "B"),
        P("correct answer seen then spoiled", 2, "B"),
        P("correct expression where all parts of the power have been dealt with", 2, "B"),
        P("( )⁻¹ or (2x⁴/y²)³ [bracket contents of the first form are blank in the print]", 2, "B"),
        P("8 or y⁶ or y⁻⁶ or x¹² correct in final answer", 1, "B"),
        P("(16x¹⁶/y⁸)^(3/4) or (y²/(2x⁴))⁻³", 1, "B"),
    ],
    rule=best("p1", "p2", "p3", "p4", "p5", "p6", "p7"),
    tests=[(["p2"], 2), (["p5"], 2), (["p6"], 1), (["p7"], 1)],
    notes="B2 or B1 are levels; award the best one. The printed B2 alternative '( )⁻¹' has empty brackets in "
    "the published mark scheme (checked on page 5); kept exactly as printed.",
)

# ---------------- Q4 (pages 5-6) ----------------
S.leaf("4a_i", 1, 5, "9.3", [P("9.3", 1)])
S.leaf("4a_ii", 1, 5, "3.4", [P("3.4", 1)])

S.leaf(
    "4a_iii",
    5,
    5,
    "63 | M4 for 195/6 × 3600/1000 − 195/13 × 3600/1000 oe | "
    "or M3 for 195/6 × 3600/1000 oe or 195/13 × 3600/1000 oe or for (195/6 − 195/13)[× k] oe | "
    "OR M1 for 195/6 or 195/13 or their speed × 3600/1000 seen; M1 for selecting 6 and 13",
    [
        P("63", 5),
        P("195/6 × 3600/1000 − 195/13 × 3600/1000 oe", 4, "M"),
        P("195/6 × 3600/1000 oe or 195/13 × 3600/1000 oe", 3, "M"),
        P("(195/6 − 195/13)[× k] oe", 3, "M"),
        P("195/6 or 195/13 or their speed × 3600/1000 seen", 1, "M"),
        P("selecting 6 and 13", 1, "M"),
    ],
    rule=best("p1", "p2", "p3", "p4", tot("p5", "p6")),
    tests=[(["p2"], 4), (["p3"], 3), (["p4"], 3), (["p5"], 1), (["p6"], 1), (["p5", "p6"], 2)],
    notes="M4 or M3 are levels of one route; on the OR route the two M1 marks add up (max 2). Award the best route.",
)

S.leaf("4b_i", 1, 6, "420 < d ⩽ 450", [P("420 < d ⩽ 450", 1)])

S.leaf(
    "4b_ii",
    4,
    6,
    "411.25 | M1 for 275, 350, 410, 435, 475 soi | M1 for Σfx | M1 dep for their Σfx ÷ 80",
    [
        P("411.25", 4),
        P("275, 350, 410, 435, 475 soi", 1, "M"),
        P("Σfx", 1, "M"),
        P("their Σfx ÷ 80", 1, "M", condition="dep on p3"),
    ],
    rule=best("p1", tot("p2", "p3", "p4", cap=3)),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 2), (["p2", "p3", "p4"], 3)],
    notes="Full marks for 411.25; otherwise the M marks add up (max 3); the last M1 depends on the Σfx M1.",
)

S.leaf(
    "4b_iii",
    3,
    6,
    "2.6, 19, 14 | B1 for each | If 0 scored, SC1 for 3 of 0.14, 0.13, 0.95 or 0.7 oe",
    [
        P("2.6 [300 < d ⩽ 400], 19 [400 < d ⩽ 420], 14 [420 < d ⩽ 450]", 3),
        P("2.6 (300 < d ⩽ 400)", 1, "B"),
        P("19 (400 < d ⩽ 420)", 1, "B"),
        P("14 (420 < d ⩽ 450)", 1, "B"),
        P("3 of 0.14, 0.13, 0.95 or 0.7 oe", 1, "SC", condition="If 0 scored"),
    ],
    rule=best("p1", tot("p2", "p3", "p4"), "p5"),
    tests=[(["p2"], 1), (["p2", "p3"], 2), (["p5"], 1)],
    notes="B1 for each bar height (2.6, 19, 14 cm in order). If 0 scored, SC1 for 3 of the frequency "
    "densities 0.14, 0.13, 0.95, 0.7.",
)

S.leaf(
    "4b_iv",
    3,
    6,
    "7/158 oe | M2 for [2 ×] 20/80 × 7/79 oe | or M1 for 20/80 or 7/79 or 7/80 or 20/79 oe seen | "
    "After 0 scored, SC1 for 7/160 oe",
    [
        P("7/158 oe", 3),
        P("[2 ×] 20/80 × 7/79 oe", 2, "M"),
        P("20/80 or 7/79 or 7/80 or 20/79 oe seen", 1, "M"),
        P("7/160 oe", 1, "SC", condition="If 0 scored"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1)],
    notes="M2 or M1 are levels; after 0 scored, SC1 for 7/160 oe.",
)

# ---------------- Q5 (pages 6-7) ----------------
S.leaf(
    "5a_i",
    2,
    6,
    "column vector (4, −12) | B1 for each",
    [
        P("column vector with 4 on top and −12 below", 2),
        P("4 (top component)", 1, "B"),
        P("−12 (bottom component)", 1, "B"),
    ],
    rule=best("p1", tot("p2", "p3")),
    tests=[(["p2"], 1), (["p3"], 1)],
    notes="Answer is the column vector (4 over −12); B1 for each component.",
)

S.leaf(
    "5a_ii",
    3,
    6,
    "1² + 7² M1 | 5² + ([−]5)² M1 | Both √50 oe A1, With no errors seen | "
    "If M0M0A0 scored SC1 for √50 oe for each",
    [
        P("1² + 7²", 1, "M"),
        P("5² + ([−]5)²", 1, "M"),
        P("Both √50 oe, with no errors seen", 1, "A"),
        P("√50 oe for OP", 1, "SC", condition="If M0M0A0 scored"),
        P("√50 oe for OQ", 1, "SC", condition="If M0M0A0 scored"),
    ],
    rule=best(tot("p1", "p2", "p3"), tot("p4", "p5")),
    tests=[(["p1"], 1), (["p1", "p2"], 2), (["p4"], 1), (["p4", "p5"], 2)],
    notes="Show that: M1 for each squared-sum, A1 for both √50 with no errors seen. If M0M0A0, SC1 for "
    "each √50 oe seen.",
)

S.leaf(
    "5a_iii",
    2,
    6,
    "44.4 or 44.42[8…] to 44.435 | FT their (a)(ii) correct to 3sf or better | M1 for 2 × π × their √50 oe",
    [
        P("44.4 or 44.42[8…] to 44.435", 2, condition="FT their (a)(ii) correct to 3sf or better"),
        P("2 × π × their √50 oe", 1, "M"),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="FT their (a)(ii) correct to 3sf or better; otherwise M1 for the method.",
)

S.leaf(
    "5a_iv",
    2,
    6,
    "(3, 1) | B1 for each",
    [P("(3, 1)", 2), P("x = 3", 1, "B"), P("y = 1", 1, "B")],
    rule=best("p1", tot("p2", "p3")),
    tests=[(["p2"], 1), (["p3"], 1)],
    notes="B1 for each coordinate.",
)

S.leaf(
    "5a_v",
    4,
    7,
    "[y =] (1/3)x | B3 for a correct equation in the wrong form as final answer | "
    "Or B2 for 1/3 stated or used as perpendicular gradient | OR M1 for [grad PQ] = (7 − −5)/(1 − 5) oe | "
    "M1 for −1/(their grad PQ) | M1dep for substituting their (a)(iv) or (0,0) into y = their mx + c oe "
    "dep on the 2nd M1 or B2",
    [
        P("[y =] (1/3)x", 4),
        P("a correct equation in the wrong form as final answer", 3, "B"),
        P("1/3 stated or used as perpendicular gradient", 2, "B"),
        P("[grad PQ] = (7 − −5)/(1 − 5) oe", 1, "M"),
        P("−1/(their grad PQ)", 1, "M"),
        P(
            "substituting their (a)(iv) or (0,0) into y = their mx + c oe",
            1,
            "M",
            condition="dep on the 2nd M1 (p5) or B2 (p3)",
        ),
    ],
    rule=best("p1", "p2", tot(best("p3", tot("p4", "p5")), "p6", cap=3)),
    tests=[
        (["p2"], 3),
        (["p3"], 2),
        (["p3", "p6"], 3),
        (["p4"], 1),
        (["p4", "p5"], 2),
        (["p4", "p5", "p6"], 3),
    ],
    notes="B3 or B2 are levels; OR the M route: M1 gradient PQ, M1 perpendicular gradient (or B2 instead of "
    "these two), then M1dep for substituting into y = mx + c, dep on the 2nd M1 or B2 (max 3).",
)

S.leaf(
    "5b",
    4,
    7,
    "(3/5)a + (2/5)b final answer | B3 for an unsimplified correct answer | "
    "or B2 for AM = (2/5)(b − a) soi or BM = (3/5)(a − b) soi | or B1 for AB = b − a or BA = a − b "
    "or for a correct route for OM or for correct diagram",
    [
        P("(3/5)a + (2/5)b final answer", 4),
        P("an unsimplified correct answer", 3, "B"),
        P("AM = (2/5)(b − a) soi or BM = (3/5)(a − b) soi", 2, "B"),
        P("AB = b − a or BA = a − b", 1, "B"),
        P("a correct route for OM", 1, "B"),
        P("correct diagram", 1, "B"),
    ],
    rule=best("p1", "p2", "p3", "p4", "p5", "p6"),
    tests=[(["p2"], 3), (["p3"], 2), (["p4"], 1), (["p5"], 1), (["p6"], 1)],
    notes="B3, B2 or B1 are levels; award the best one. a and b are vectors.",
)

# ---------------- Q6 (pages 7-8) ----------------
S.leaf("6a", 1, 7, "245", [P("245", 1)])

S.leaf(
    "6b_i",
    1,
    7,
    "180 − (55 + 25) [=100] M1",
    [P("180 − (55 + 25) [=100]", 1, "M")],
    notes="Show that: M1 for the working 180 − (55 + 25) [= 100].",
)

S.leaf(
    "6b_ii",
    3,
    7,
    "32 × sin 25/sin 100 oe M2 | M1 for sin 25/BH = sin 100/32 oe | 13.73… A1",
    [
        P("32 × sin 25/sin 100 oe", 2, "M"),
        P("sin 25/BH = sin 100/32 oe", 1, "M"),
        P("13.73…", 1, "A"),
    ],
    rule=tot(best("p1", "p2"), "p3"),
    tests=[(["p1"], 2), (["p2"], 1), (["p1", "p3"], 3)],
    notes="Show that: M2 (or M1 for the sine rule set up) then A1 for 13.73… seen before rounding to 13.7.",
)

S.leaf(
    "6c",
    5,
    8,
    "258 or 257.9 to 258.0… | B4 for 67.9 to 68.0… | OR M2 for [cos =] (11² + 13.7² − 14²)/(2 × 13.7 × 11) "
    "A1 for 0.3738 to 0.376 or M1 for 14² = 11² + 13.7² − 2 × 11 × 13.7 × cos B | "
    "M1dep on at least M1 for 190 + their angle B",
    [
        P("258 or 257.9 to 258.0…", 5),
        P("67.9 to 68.0…", 4, "B"),
        P("[cos =] (11² + 13.7² − 14²)/(2 × 13.7 × 11)", 2, "M"),
        P("0.3738 to 0.376", 1, "A"),
        P("14² = 11² + 13.7² − 2 × 11 × 13.7 × cos B", 1, "M"),
        P("190 + their angle B", 1, "M", condition="dep on at least M1"),
    ],
    rule=best("p1", "p2", tot(best(tot("p3", "p4"), "p5"), "p6")),
    tests=[
        (["p2"], 4),
        (["p3"], 2),
        (["p3", "p4"], 3),
        (["p5"], 1),
        (["p3", "p4", "p6"], 4),
        (["p5", "p6"], 2),
    ],
    notes="B4 for angle B; OR M2 (+A1 for the cosine value) or M1 for the cosine rule, plus M1dep for "
    "190 + their angle B (dep on at least M1).",
)

S.leaf(
    "6d_i",
    4,
    8,
    "2 44 pm or 14 44 cao | B3 for 1 hour 44 or 1 hour 43.6 to 1 hour 43.8 or 104 or 103.6 to 103.8 | "
    "or B2 for 1.727 to 1.73 | or M2 for 32/(10 × 1.852) × 60 | or M1 for 32 ÷ (10 × 1.852)",
    [
        P("2 44 pm or 14 44 cao", 4),
        P("1 hour 44 or 1 hour 43.6 to 1 hour 43.8 or 104 or 103.6 to 103.8", 3, "B"),
        P("1.727 to 1.73", 2, "B"),
        P("32/(10 × 1.852) × 60", 2, "M"),
        P("32 ÷ (10 × 1.852)", 1, "M"),
    ],
    rule=best("p1", "p2", "p3", "p4", "p5"),
    tests=[(["p2"], 3), (["p3"], 2), (["p4"], 2), (["p5"], 1)],
    notes="B3, B2/M2 or M1 are levels; award the best one.",
)

S.leaf(
    "6d_ii",
    3,
    8,
    "7.857 to 7.88 | M2 for x/13.7 = cos 55 oe | or M1 for dist to H occurs when perpendicular from B meets CH soi",
    [
        P("7.857 to 7.88", 3),
        P("x/13.7 = cos 55 oe", 2, "M"),
        P("dist to H occurs when perpendicular from B meets CH soi", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="M2 or M1 are levels; award the best one.",
)

# ---------------- Q7 (pages 8-9) ----------------
S.leaf(
    "7a_i",
    3,
    8,
    "10 100 | M2 for 30 × 70 + 2 × 30 × 40 + 2 × 40 × 70 | or M1 for 30 × 40 or 30 × 70 or 40 × 70",
    [
        P("10 100", 3),
        P("30 × 70 + 2 × 30 × 40 + 2 × 40 × 70", 2, "M"),
        P("30 × 40 or 30 × 70 or 40 × 70", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="M2 or M1 are levels; award the best one.",
)

S.leaf(
    "7a_ii",
    3,
    8,
    "16 | M2 for 2 fit width, 2 fit height and 4 fit length soi | or M1 for 70, 30 or 40 ÷ 15 or 20",
    [
        P("16", 3),
        P("2 fit width, 2 fit height and 4 fit length soi", 2, "M"),
        P("70, 30 or 40 ÷ 15 or 20", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="M2 or M1 are levels; award the best one.",
)

S.leaf(
    "7b_i",
    4,
    8,
    "(1/3)πr² × 3r = their (750 ÷ 8.9) oe M2 | M1 for using 750 and 8.9 correctly in v = m/d oe or 750 ÷ 8.9 | "
    "r³ = their (750 ÷ 8.9)/π oe M1dep | r = 2.993… A1",
    [
        P("(1/3)πr² × 3r = their (750 ÷ 8.9) oe", 2, "M"),
        P("using 750 and 8.9 correctly in v = m/d oe or 750 ÷ 8.9", 1, "M"),
        P("r³ = their (750 ÷ 8.9)/π oe", 1, "M", condition="dep on M2 (p1)"),
        P("r = 2.993…", 1, "A"),
    ],
    rule=tot(best("p1", "p2"), "p3", "p4"),
    tests=[(["p1"], 2), (["p2"], 1), (["p1", "p3"], 3), (["p1", "p3", "p4"], 4)],
    notes="Show that: M2 (or M1 for using density) for the volume equation, M1dep for r³, A1 for 2.993… "
    "seen before rounding to 2.99.",
)

S.leaf(
    "7b_ii",
    5,
    9,
    "117 or 116.9 to 117.2 | M4 for π × 2.99² + π × 2.99 × √(2.99² + (3 × 2.99)²) oe | "
    "or M3 for π × 2.99 × √(2.99² + (3 × 2.99)²) | or M2 for √(2.99² + (3 × 2.99)²) | "
    "or M1 for 2.99² + (3 × 2.99)² or for π × 2.99²",
    [
        P("117 or 116.9 to 117.2", 5),
        P("π × 2.99² + π × 2.99 × √(2.99² + (3 × 2.99)²) oe", 4, "M"),
        P("π × 2.99 × √(2.99² + (3 × 2.99)²)", 3, "M"),
        P("√(2.99² + (3 × 2.99)²)", 2, "M"),
        P("2.99² + (3 × 2.99)² or π × 2.99²", 1, "M"),
    ],
    rule=best("p1", "p2", "p3", "p4", "p5"),
    tests=[(["p2"], 4), (["p3"], 3), (["p4"], 2), (["p5"], 1)],
    notes="M4, M3, M2 or M1 are levels of one method; award the best one.",
)

# ---------------- Q8 (page 9) ----------------
S.leaf(
    "8a",
    4,
    9,
    "Correct sketch with roots indicated at x = −9 and x = 2 and y intercept = −18; Minimum should be in 3rd "
    "quadrant | B1 for U shaped parabola | B2 for roots at −9 and 2 on diagram or M1 for (x + 9)(x − 2) [= 0] | "
    "B1 for y − intercept at −18 on diagram | Maximum 3 marks if sketch not fully correct",
    [
        P(
            "Correct sketch with roots indicated at x = −9 and x = 2 and y intercept = −18; minimum in 3rd quadrant",
            4,
        ),
        P("U shaped parabola", 1, "B"),
        P("roots at −9 and 2 on diagram", 2, "B"),
        P("(x + 9)(x − 2) [= 0]", 1, "M"),
        P("y-intercept at −18 on diagram", 1, "B"),
    ],
    rule=best("p1", tot("p2", best("p3", "p4"), "p5", cap=3)),
    tests=[
        (["p2"], 1),
        (["p3"], 2),
        (["p4"], 1),
        (["p2", "p3"], 3),
        (["p2", "p3", "p5"], 3),
        (["p2", "p4", "p5"], 3),
    ],
    notes="Sketch of y = x² + 7x − 18: U-shaped parabola crossing the x-axis at −9 and 2, y-intercept −18, "
    "minimum in the 3rd quadrant. Part marks add up; maximum 3 marks if the sketch is not fully correct.",
)

S.leaf(
    "8b_i",
    2,
    9,
    "2x − 3 | B1 for 2x + k or kx^[p] − 3",
    [P("2x − 3", 2), P("2x + k or kx^[p] − 3", 1, "B")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)

S.leaf(
    "8b_ii",
    3,
    9,
    "(1.5, −30.25) oe | B2 for x = 1.5 | or M1 for their (b)(i) = 0 or for (x − 1.5)²",
    [P("(1.5, −30.25) oe", 3), P("x = 1.5", 2, "B"), P("their (b)(i) = 0 or (x − 1.5)²", 1, "M")],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="B2 or M1 are levels; award the best one.",
)

S.leaf(
    "8c",
    6,
    9,
    "x² − x − 33 [= 0] seen B1 | ([− −]1 ± √(([−]1)² − 4(1)(−33)))/(2 × 1) oe B2FT, FT their quadratic dep on no "
    "factors; B1 for √(([−]1)² − 4(1)(−33)) or better or B1 for ([− −]1 + √q)/2(1) oe or ([− −]1 − √q)/2(1) oe | "
    "−5.27 or −5.267 to −5.266 and 6.27 or 6.266 to 6.267 B2, B1 for each, If 0 scored, SC1 for −6.27 and 5.27 | "
    "(−5.27, 15.53 or 15.54) and (6.27, −7.53 or −7.54) B1",
    [
        P("x² − x − 33 [= 0] seen", 1, "B"),
        P(
            "([− −]1 ± √(([−]1)² − 4(1)(−33)))/(2 × 1) oe",
            2,
            "B",
            condition="FT their quadratic dep on no factors",
        ),
        P("√(([−]1)² − 4(1)(−33)) or better", 1, "B"),
        P("([− −]1 + √q)/2(1) oe or ([− −]1 − √q)/2(1) oe", 1, "B"),
        P("−5.27 or −5.267 to −5.266", 1, "B"),
        P("6.27 or 6.266 to 6.267", 1, "B"),
        P("−6.27 and 5.27", 1, "SC", condition="If 0 scored for the x-values"),
        P("(−5.27, 15.53 or 15.54) and (6.27, −7.53 or −7.54)", 1, "B"),
    ],
    rule=tot("p1", best("p2", "p3", "p4"), best(tot("p5", "p6"), "p7"), "p8"),
    tests=[
        (["p1"], 1),
        (["p2"], 2),
        (["p3"], 1),
        (["p4"], 1),
        (["p5"], 1),
        (["p7"], 1),
        (["p1", "p2", "p5", "p6"], 5),
        (["p1", "p3", "p7"], 3),
    ],
    notes="Show all working. B1 quadratic, B2FT formula (or B1 for either part), B1 for each x-value "
    "(if 0 scored for these, SC1 for −6.27 and 5.27), B1 for both coordinate pairs; the rows add up.",
)

# ---------------- Q9 (pages 9-10) ----------------
S.leaf("9a_i", 1, 9, "13", [P("13", 1)])

S.leaf(
    "9a_ii",
    1,
    9,
    "−20 | FT 6 − 2(their (a)(i))",
    [P("−20", 1, condition="FT 6 − 2(their (a)(i))")],
    notes="FT 6 − 2(their (a)(i)).",
)

S.leaf(
    "9b",
    2,
    10,
    "(6 − x)/2 oe final answer | M1 for correct first step x = 6 − 2y, y − 6 = −2x, y/2 = 3 − x",
    [
        P("(6 − x)/2 oe final answer", 2),
        P("correct first step, e.g. x = 6 − 2y, y − 6 = −2x, y/2 = 3 − x", 1, "M"),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)

S.leaf(
    "9c",
    4,
    10,
    "2.375 oe | B1 for 6 − 2(2x − 7) oe | B1 for 4x + 1 = 6 − 4x + 14 | M1 for 8x = 19 FT their linear "
    "equation rearranged correctly from ax + b = cx + d to form ex = f",
    [
        P("2.375 oe", 4),
        P("6 − 2(2x − 7) oe", 1, "B"),
        P("4x + 1 = 6 − 4x + 14", 1, "B"),
        P(
            "8x = 19",
            1,
            "M",
            condition="FT their linear equation rearranged correctly from ax + b = cx + d to form ex = f",
        ),
    ],
    rule=best("p1", tot("p2", "p3", "p4", cap=3)),
    tests=[(["p2"], 1), (["p2", "p3"], 2), (["p2", "p3", "p4"], 3), (["p4"], 1)],
    notes="Full marks for 2.375 oe; otherwise the B1, B1, M1 add up (max 3).",
)

S.leaf(
    "9d",
    2,
    10,
    "1/3 or 0.333… | M1 for h(1) or 3^(3^(x−2) − 2) or 3^(3^(2−2) − 2) or better",
    [P("1/3 or 0.333…", 2), P("h(1) or 3^(3^(x−2) − 2) or 3^(3^(2−2) − 2) or better", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)

S.leaf(
    "9e",
    2,
    10,
    "6561 | M1 for 3^(10−2) or x = h(10)",
    [P("6561", 2), P("3^(10−2) or x = h(10)", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)

S.write()
