# ruff: noqa
# mypy: ignore-errors
# Overlay builder for this unit; strings are verbatim mark-scheme text.
"""Hand overlay for 0580_s25_ms_41 (IGCSE 0580 Paper 4 Extended, May/June 2025, 100 marks)."""

from ovhelp import Stem, P, best, tot

S = Stem("0580_s25_ms_41")

# ---------------- page 6 ----------------
S.leaf(
    "1",
    2,
    6,
    "5.5 or 5 1/2 or 11/2 | 2 | M1 for a correct first step 4c = 13 + 9 or c − 9/4 = 13/4 or better",
    [
        P("5.5 or 5 1/2 or 11/2", 2),
        P("a correct first step, e.g. 4c = 13 + 9 or c − 9/4 = 13/4 or better", 1, "M"),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for 5.5 oe; otherwise M1 for a correct first step.",
)

S.leaf(
    "2",
    2,
    6,
    "8.0 cao | 2 | B1 for 7.99[9…] or for their answer seen to 3 or more sf and rounded correctly",
    [
        P("8.0 cao", 2),
        P("7.99[9…]", 1, "B"),
        P("their answer seen to 3 or more sf and rounded correctly", 1, "B"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 1)],
    notes="Full marks for 8.0 only; otherwise B1 for 7.99[9…] or for their answer seen to 3 or more sf and rounded correctly.",
)

S.leaf(
    "3",
    3,
    6,
    "UK by [$]0.69 or [$]0.692… | 3 | B2 for 1.96[8…] or 1.97 and 1.27[6…] or 1.28 "
    "or M2 for 1.62 × 1.215 − 4.83/3.785 oe or M1 for 1.62 × 1.215 or 4.83/3.785",
    [
        P("UK by [$]0.69 or [$]0.692…", 3),
        P("1.96[8…] or 1.97 and 1.27[6…] or 1.28", 2, "B"),
        P("1.62 × 1.215 − 4.83/3.785 oe", 2, "M"),
        P("1.62 × 1.215 or 4.83/3.785", 1, "M"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 2), (["p3"], 2), (["p4"], 1)],
    notes="Levels of one route: B2 for both prices, or M2 for the difference calculation, or M1 for either conversion.",
)

S.leaf(
    "4a_i",
    2,
    6,
    "Translation (8 over −3) | 2 | B1 for translation or for correct vector oe",
    [
        P("Translation, vector (8, −3) [column vector 8 over −3]", 2),
        P("translation", 1, "B"),
        P("correct vector (8, −3) oe", 1, "B"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 1)],
    notes="Full marks for translation with column vector 8 over −3; otherwise B1 for the word translation or for the correct vector.",
)

S.leaf(
    "4a_ii",
    3,
    6,
    "Rotation 90° [anticlockwise] [centre] (0, 0) | 3 | B1 for each",
    [
        P("Rotation, 90° [anticlockwise], [centre] (0, 0)", 3),
        P("Rotation", 1, "B"),
        P("90° [anticlockwise]", 1, "B"),
        P("[centre] (0, 0)", 1, "B"),
    ],
    rule=best("p1", tot("p2", "p3", "p4")),
    tests=[(["p2"], 1), (["p2", "p3"], 2), (["p3", "p4"], 2)],
    notes="B1 for each of: rotation, 90° (anticlockwise optional), centre (0, 0).",
)

S.leaf(
    "4b",
    2,
    6,
    "Image drawn at (0, 5) (0, 6) (2, 6) (2, 2) (1, 2) (1, 5) | 2 | B1 for reflection in x = k "
    "If 0 scored, SC1 for reflection in y = −2",
    [
        P("Image drawn at (0, 5) (0, 6) (2, 6) (2, 2) (1, 2) (1, 5)", 2),
        P("reflection in x = k", 1, "B"),
        P("reflection in y = −2", 1, "SC", condition="If 0 scored"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 1), (["p3"], 1)],
    notes="Reflection of shape A in the line x = −2: full marks for the image with vertices (0, 5) (0, 6) (2, 6) (2, 2) (1, 2) (1, 5); "
    "otherwise B1 for a reflection in any vertical line x = k; if 0 scored, SC1 for a reflection in y = −2.",
)
S.leaf("5a", 1, 6, "1000 or 10³ | 1", [P("1000 or 10³", 1)])

S.leaf(
    "5b",
    2,
    6,
    "n² + 4 final answer oe | 2 | B1 for second difference = 2 or for answer as a quadratic expression "
    "or for a correct expression shown in the working and then spoilt",
    [
        P("n² + 4 final answer oe", 2),
        P(
            "second difference = 2 or answer as a quadratic expression or a correct expression shown in the working and then spoilt",
            1,
            "B",
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for n² + 4 oe as the final answer; otherwise B1 for second difference 2, any quadratic answer, or a correct expression in working then spoilt.",
)

S.leaf("5c_i", 1, 6, "9 | 1", [P("9", 1)])

S.leaf(
    "5c_ii",
    2,
    6,
    "12 | 2 | B1 for 21",
    [P("12", 2), P("21", 1, "B")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for 12; otherwise B1 for 21 seen.",
)

S.leaf(
    "6",
    2,
    6,
    "15x³ – 10x² final answer | 2 | B1 for 15x³ or – 10x² or correct answer seen in working and spoilt",
    [
        P("15x³ − 10x² final answer", 2),
        P("15x³ or − 10x² or correct answer seen in working and spoilt", 1, "B"),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for 15x³ − 10x² as final answer; otherwise B1 for one correct term or the correct answer seen then spoilt.",
)

S.leaf(
    "7",
    2,
    6,
    "–1.5 ≤ y < 4 final answer | 2 | B1 for –1.5 ≤ y or y < 4",
    [P("−1.5 ≤ y < 4 final answer", 2), P("−1.5 ≤ y or y < 4", 1, "B")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for −1.5 ≤ y < 4 as the final answer; otherwise B1 for either inequality.",
)

S.leaf(
    "8a",
    2,
    6,
    "1099 | 2 | M1 for 20/100 × 980",
    [P("1099", 2), P("20/100 × 980", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for 1099; otherwise M1 for 20/100 × 980.",
)

# ---------------- page 7 ----------------
S.leaf(
    "8b",
    2,
    7,
    "12.1 or 12.14… | 2FT | FT for 2 marks for (their 1099/980 − 1) × 100 oe correctly evaluated to at least 3sf "
    "M1 for (their 1099 − 980)/980 [× 100] or for (their 1099/980 − 1) [× 100] "
    "or for (their 1099 − 980)/980 × 100 [−100]",
    [
        P("12.1 or 12.14…", 2),
        P(
            "(their 1099/980 − 1) × 100 oe correctly evaluated to at least 3sf",
            2,
            condition="FT their (a)",
        ),
        P(
            "(their 1099 − 980)/980 [× 100] or (their 1099/980 − 1) [× 100] or (their 1099 − 980)/980 × 100 [−100]",
            1,
            "M",
        ),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="2FT: full marks for 12.1 or for their (a) used in (their 1099/980 − 1) × 100 oe correctly evaluated to at least 3sf; otherwise M1 for one of the printed method forms.",
)

S.leaf(
    "9",
    2,
    7,
    "475 | 2 | M1 for x × 8/100 = 38 or for 38/8 × 100 oe",
    [P("475", 2), P("x × 8/100 = 38 or 38/8 × 100 oe", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for 475; otherwise M1 for x × 8/100 = 38 or 38/8 × 100 oe.",
)

S.leaf(
    "10a",
    2,
    7,
    "1, 2, 3, 6, 9, 18 | 2 | B1 for a list with one error or one omission",
    [P("1, 2, 3, 6, 9, 18", 2), P("a list with one error or one omission", 1, "B")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for the complete list of factors of 18; B1 for a list with one error or one omission.",
)

S.leaf(
    "10b",
    2,
    7,
    "(y + 5)(3 – x) final answer | 2 | M1 for y(3 – x) + 5(3 – x) or for 3(y + 5) – x(y + 5) "
    "or for correct answer seen and spoilt",
    [
        P("(y + 5)(3 − x) final answer", 2),
        P("y(3 − x) + 5(3 − x) or 3(y + 5) − x(y + 5) or correct answer seen and spoilt", 1, "M"),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for (y + 5)(3 − x) as the final answer; otherwise M1 for a correct partial factorisation or the correct answer seen then spoilt.",
)

S.leaf(
    "10c",
    2,
    7,
    "x = 2, y = 13 or x = 1, y = 4 | 2 | FT their (b) for M1 "
    "M1 for their 3 − x = a and their y + 5 = b where ab = 18 and a, b integers",
    [
        P("x = 2, y = 13 or x = 1, y = 4", 2),
        P(
            "their 3 − x = a and their y + 5 = b where ab = 18 and a, b integers",
            1,
            "M",
            condition="FT their (b)",
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for either correct pair; otherwise M1 (FT their (b)) for setting their two factors equal to integers a, b with ab = 18.",
)

S.leaf(
    "11",
    3,
    7,
    "3200 | 3 | M2 for 800 ÷ 50² [× 10ⁿ] oe or B1 for 50² or 800 × 100² "
    "If 0 scored, SC1 for 160 000 as final answer",
    [
        P("3200", 3),
        P("800 ÷ 50² [× 10ⁿ] oe", 2, "M"),
        P("50² or 800 × 100²", 1, "B"),
        P("160 000 as final answer", 1, "SC", condition="If 0 scored"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1)],
    notes="Levels of one route: M2 for 800 ÷ 50² (times any power of 10), or B1 for 50² or 800 × 100²; if 0 scored, SC1 for 160 000 as the final answer.",
)

S.leaf(
    "12",
    3,
    7,
    "8.36 or 8.364… | 3 | M2 for dist/12.5 = sin42 oe or better or M1 for recognition of shortest distance soi",
    [
        P("8.36 or 8.364…", 3),
        P("dist/12.5 = sin42 oe or better", 2, "M"),
        P("recognition of shortest distance soi", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="Levels of one route: M2 for dist/12.5 = sin 42 oe, or M1 for recognising the shortest (perpendicular) distance.",
)

S.leaf(
    "13",
    3,
    7,
    "[±]√((A − w²)/5) oe final answer | 3 | M1 for A – w² = 5x² or for A/5 = w²/5 + x² "
    "M1 for x² = … FT their first step M1 for correct square root, FT their x² = "
    "An incorrect answer scores a maximum of M1 M1",
    [
        P("[±]√((A − w²)/5) oe final answer", 3),
        P("A − w² = 5x² or A/5 = w²/5 + x²", 1, "M"),
        P("x² = … FT their first step", 1, "M", condition="FT their first step"),
        P("correct square root, FT their x² =", 1, "M", condition="FT their x² ="),
    ],
    rule=best("p1", tot("p2", "p3", "p4", cap=2)),
    tests=[(["p2"], 1), (["p2", "p3"], 2), (["p2", "p3", "p4"], 2)],
    notes="Three separate method steps, one mark each; an incorrect final answer scores at most M1 M1 (2 marks).",
)
# ---------------- page 8 ----------------
S.leaf(
    "14a",
    3,
    8,
    "2, 0, 12 | 3 | B1 for each correct value",
    [
        P("2, 0, 12", 3),
        P("2 (at x = −1)", 1, "B"),
        P("0 (at x = 1)", 1, "B"),
        P("12 (at x = 4)", 1, "B"),
    ],
    rule=best("p1", tot("p2", "p3", "p4")),
    tests=[(["p2"], 1), (["p2", "p4"], 2)],
    notes="B1 for each correct missing table value of y = 5x² − x³ − 4 (x = −1, 1, 4).",
)

S.leaf(
    "14b",
    4,
    8,
    "Correct curve | 4 | B3FT for 7 or 8 correct points or B2FT for 5 or 6 correct points or B1FT for 3 or 4 correct points",
    [
        P(
            "Correct curve: smooth curve of y = 5x² − x³ − 4 for −2 ≤ x ≤ 5 through (−2, 24), (−1, 2), (0, −4), (1, 0), "
            "(2, 8), (3, 14), (4, 12), (5, −4)",
            4,
        ),
        P(
            "7 or 8 of the 8 points (−2, 24), (−1, 2), (0, −4), (1, 0), (2, 8), (3, 14), (4, 12), (5, −4) plotted correctly",
            3,
            "B",
            condition="FT their table",
        ),
        P(
            "5 or 6 of the 8 points (−2, 24), (−1, 2), (0, −4), (1, 0), (2, 8), (3, 14), (4, 12), (5, −4) plotted correctly",
            2,
            "B",
            condition="FT their table",
        ),
        P(
            "3 or 4 of the 8 points (−2, 24), (−1, 2), (0, −4), (1, 0), (2, 8), (3, 14), (4, 12), (5, −4) plotted correctly",
            1,
            "B",
            condition="FT their table",
        ),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 3), (["p3"], 2), (["p4"], 1)],
    notes="Drawn answer: the 8 points are the table values (three given in (a): 2, 0, 12). Partial marks are levels for correctly plotted points, FT their table values.",
)

S.leaf(
    "14c",
    4,
    8,
    "y = 10 – x ruled | M2 | B1 for [y =] 10 – x soi or y = k – x ruled or y = 10 + kx ruled, but not y = 10 "
    "x = –1.7 to –1.4, x = 2, x = 4.4 to 4.7 | A2 | A1 for any two values If 0 scored, SC1 for 3 correct values",
    [
        P("y = 10 − x ruled", 2, "M"),
        P("[y =] 10 − x soi or y = k − x ruled or y = 10 + kx ruled, but not y = 10", 1, "B"),
        P("x = −1.7 to −1.4, x = 2, x = 4.4 to 4.7", 2, "A"),
        P("any two of x = −1.7 to −1.4, x = 2, x = 4.4 to 4.7", 1, "A"),
        P(
            "3 correct values: x = −1.7 to −1.4, x = 2, x = 4.4 to 4.7",
            1,
            "SC",
            condition="If 0 scored",
        ),
    ],
    rule=best(tot(best("p1", "p2"), best("p3", "p4")), "p5"),
    tests=[
        (["p1"], 2),
        (["p2"], 1),
        (["p1", "p4"], 3),
        (["p2", "p3"], 3),
        (["p5"], 1),
        (["p1", "p5"], 2),
    ],
    notes="Two printed rows that add: M2 for the ruled line y = 10 − x (or B1 for the printed partial lines), plus A2 for the three "
    "x values (A1 for any two). If 0 scored, SC1 for the 3 correct values, so the A marks need the line (method) mark.",
)

S.leaf(
    "15a",
    4,
    8,
    "192 or 192.4… nfww | 4 | M1 for midpoints soi (170, 182.5, 187.5, 195, 205) "
    "M1 for use of Σfm with m in correct interval including both boundaries M1 (dep on second M1) for Σfm ÷ 140",
    [
        P("192 or 192.4… nfww", 4),
        P("midpoints soi (170, 182.5, 187.5, 195, 205)", 1, "M"),
        P("use of Σfm with m in correct interval including both boundaries", 1, "M"),
        P("Σfm ÷ 140", 1, "M", condition="dep on p3"),
    ],
    rule=best("p1", tot("p2", "p3", "p4", cap=3)),
    tests=[(["p2"], 1), (["p2", "p3"], 2), (["p2", "p3", "p4"], 3), (["p3", "p4"], 2)],
    notes="Three separate method marks (the third depends on the second); the final A1 needs 192 or 192.4… not from wrong working.",
)

S.leaf(
    "15b",
    2,
    8,
    "69/278 oe | 2 | M1 for 70/140 × 69/139",
    [P("69/278 oe", 2), P("70/140 × 69/139", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for 69/278 oe; otherwise M1 for 70/140 × 69/139.",
)

S.leaf(
    "15c",
    3,
    8,
    "Correct histogram | 3 | B2 for three correct blocks or B1 for two correct blocks "
    "If 0 scored, SC1 for three of 7/20, 12/5, 31/5, 70/10 or 0.35, 2.4, 6.2, 7",
    [
        P(
            "Correct histogram: four blocks added to the given 200–210 block, 160–180 height 0.35, 180–185 height 2.4, "
            "185–190 height 6.2, 190–200 height 7",
            3,
        ),
        P(
            "three of the blocks 160–180 height 0.35, 180–185 height 2.4, 185–190 height 6.2, 190–200 height 7 correct",
            2,
            "B",
        ),
        P(
            "two of the blocks 160–180 height 0.35, 180–185 height 2.4, 185–190 height 6.2, 190–200 height 7 correct",
            1,
            "B",
        ),
        P(
            "three of 7/20, 12/5, 31/5, 70/10 or 0.35, 2.4, 6.2, 7",
            1,
            "SC",
            condition="If 0 scored",
        ),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1)],
    notes="Drawn answer: the block heights are the frequency densities printed in the SC row (the 200–210 block, height 2, is given on the question paper). "
    "B2 for three correct blocks or B1 for two; if 0 scored, SC1 for three of the frequency densities.",
)

S.leaf(
    "16",
    3,
    8,
    "2.9[0] or 2.901… | 3 | M2 for ⁶√(1484/1250) or M1 for 1250 × k⁶ = 1484",
    [P("2.9[0] or 2.901…", 3), P("⁶√(1484/1250)", 2, "M"), P("1250 × k⁶ = 1484", 1, "M")],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="Levels of one route: M2 for the sixth root of 1484/1250, or M1 for 1250 × k⁶ = 1484.",
)

S.leaf(
    "17a",
    3,
    8,
    "10.4 or 10.42… | 3 | M2 for √(9.6² + 12.1² − 2 × 9.6 × 12.1 × cos56) "
    "OR M1 for 9.6² + 12.1² − 2 × 9.6 × 12.1 × cos 56 A1 for 108.6 to 108.7",
    [
        P("10.4 or 10.42…", 3),
        P("√(9.6² + 12.1² − 2 × 9.6 × 12.1 × cos56)", 2, "M"),
        P("9.6² + 12.1² − 2 × 9.6 × 12.1 × cos 56", 1, "M"),
        P("108.6 to 108.7", 1, "A"),
    ],
    rule=best("p1", "p2", tot("p3", "p4")),
    tests=[(["p2"], 2), (["p3"], 1), (["p3", "p4"], 2), (["p4"], 1)],
    notes="Two printed routes: M2 for the square root of the cosine-rule expression, OR M1 for the cosine-rule expression plus A1 for 108.6 to 108.7.",
)
# ---------------- page 9 ----------------
S.leaf(
    "17b",
    4,
    9,
    "107.2 to 107.3 | 4 | B3 for 72.7[4…] OR M3 for 180 − sin⁻¹(15.8 × sin47/12.1) "
    "M2 for [sinBDC =] 15.8 × sin47/12.1 or M1 for sinBDC/15.8 = sin47/12.1",
    [
        P("107.2 to 107.3", 4),
        P("72.7[4…]", 3, "B"),
        P("180 − sin⁻¹(15.8 × sin47/12.1)", 3, "M"),
        P("[sinBDC =] 15.8 × sin47/12.1", 2, "M"),
        P("sinBDC/15.8 = sin47/12.1", 1, "M"),
    ],
    rule=best("p1", "p2", "p3", "p4", "p5"),
    tests=[(["p2"], 3), (["p3"], 3), (["p4"], 2), (["p5"], 1)],
    notes="B3 for the acute angle 72.7…, OR levels of the sine-rule route: M3 / M2 / M1 as printed.",
)

S.leaf(
    "17c",
    3,
    9,
    "89.59 to 89.80… | 3 | M1 for 1/2 × 9.6 × 12.1 × sin56 M1 for 1/2 × 15.8 × 12.1 × sin(133 – their ∠BDC)",
    [
        P("89.59 to 89.80…", 3),
        P("1/2 × 9.6 × 12.1 × sin56", 1, "M"),
        P("1/2 × 15.8 × 12.1 × sin(133 − their ∠BDC)", 1, "M", condition="FT their ∠BDC"),
    ],
    rule=best("p1", tot("p2", "p3", cap=2)),
    tests=[(["p2"], 1), (["p2", "p3"], 2), (["p3"], 1)],
    notes="Two separate M1 marks, one for each triangle area; the final A1 needs the answer 89.59 to 89.80….",
)

S.leaf(
    "18",
    3,
    9,
    "a = 2, b = 3, c = 20 | 3 | B2 for any two correct For c, FT 2 + their a × their (b)² or B1 for b = 3 nfww "
    "OR B2 for 2(x + 3)² − 20 or M1 for (x + 3)² seen or for ax² + 2abx + ab² − c "
    "or for a = 2 and one of 2ab = 12 and ab² − c = −2",
    [
        P("a = 2, b = 3, c = 20", 3),
        P(
            "any two correct (for c, FT 2 + their a × their (b)²)",
            2,
            "B",
            condition="for c, FT 2 + their a × their (b)²",
        ),
        P("b = 3 nfww", 1, "B"),
        P("2(x + 3)² − 20", 2, "B"),
        P(
            "(x + 3)² seen or ax² + 2abx + ab² − c or a = 2 and one of 2ab = 12 and ab² − c = −2",
            1,
            "M",
        ),
    ],
    rule=best("p1", "p2", "p3", "p4", "p5"),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 2), (["p5"], 1)],
    notes="Two printed routes: B2 for any two of a, b, c correct (c may FT as 2 + their a × their b²) or B1 for b = 3 nfww; "
    "OR B2 for 2(x + 3)² − 20 or M1 for the printed partial forms.",
)

S.leaf(
    "19",
    4,
    9,
    "45.6 or 45.63… | 4 | B3 for 30.6 or 30.63… OR M3 for (360 − 126)/360 × 2 × π × 7.5 + 15 "
    "or M2 for (360 − 126)/360 × 2 × π × 7.5 or M1 for 126/360 × 2 × π × 7.5 or B1 for major sector angle = 234",
    [
        P("45.6 or 45.63…", 4),
        P("30.6 or 30.63…", 3, "B"),
        P("(360 − 126)/360 × 2 × π × 7.5 + 15", 3, "M"),
        P("(360 − 126)/360 × 2 × π × 7.5", 2, "M"),
        P("126/360 × 2 × π × 7.5", 1, "M"),
        P("major sector angle = 234", 1, "B"),
    ],
    rule=best("p1", "p2", "p3", "p4", "p5", "p6"),
    tests=[(["p2"], 3), (["p3"], 3), (["p4"], 2), (["p5"], 1), (["p6"], 1)],
    notes="B3 for the major arc length 30.6…, OR levels of the method route M3 / M2 / M1 / B1 as printed.",
)
# ---------------- page 10 ----------------
S.leaf(
    "20a",
    4,
    10,
    "72.8 or 72.81… | 4 | M3 for 24/(1/2 √(10.5² + 10.5²)) oe or better "
    "or M2 for AM = 1/2 √(10.5² + 10.5²) oe or AM = 10.5cos45 oe "
    "or M1 for AC² = 10.5² + 10.5² or AM² = 5.25² + 5.25² or AM/10.5 = cos45 oe "
    "If 0 scored, SC1 for identifying ∠OAM",
    [
        P("72.8 or 72.81…", 4),
        P("24/(1/2 √(10.5² + 10.5²)) oe or better", 3, "M"),
        P("AM = 1/2 √(10.5² + 10.5²) oe or AM = 10.5cos45 oe", 2, "M"),
        P("AC² = 10.5² + 10.5² or AM² = 5.25² + 5.25² or AM/10.5 = cos45 oe", 1, "M"),
        P("identifying ∠OAM", 1, "SC", condition="If 0 scored"),
    ],
    rule=best("p1", "p2", "p3", "p4", "p5"),
    tests=[(["p2"], 3), (["p3"], 2), (["p4"], 1), (["p5"], 1)],
    notes="Levels of one route M3 / M2 / M1; if 0 scored, SC1 for identifying angle OAM.",
)

S.leaf(
    "20b",
    5,
    10,
    "849 1/3 or 849 or 849.3… | 5 | Method 1 B2 for side of small square = 3.5 or M1 for 10.5/x = 24/(24 − 16) or better "
    "M2 for 1/3 × 10.5² × 24 – 1/3 × (their 3.5)² × (24 – 16) or M1 for 1/3 × 10.5² × 24 "
    "or for 1/3 × (their 3.5)² × (24 – 16) "
    "Method 2 B2 for 1/27 or 26/27 or M1 for volume scale factor = ((24 − 16)/24)³ "
    "M2 for (1 − their 1/27) × 1/3 × 10.5² × 24 oe or M1 for 1/3 × 10.5² × 24 or their 1/27 × 1/3 × 10.5² × 24 oe",
    [
        P("849 1/3 or 849 or 849.3…", 5),
        P("Method 1: side of small square = 3.5", 2, "B"),
        P("Method 1: 10.5/x = 24/(24 − 16) or better", 1, "M"),
        P("Method 1: 1/3 × 10.5² × 24 − 1/3 × (their 3.5)² × (24 − 16)", 2, "M"),
        P("Method 1: 1/3 × 10.5² × 24", 1, "M"),
        P("Method 1: 1/3 × (their 3.5)² × (24 − 16)", 1, "M"),
        P("Method 2: 1/27 or 26/27", 2, "B"),
        P("Method 2: volume scale factor = ((24 − 16)/24)³", 1, "M"),
        P("Method 2: (1 − their 1/27) × 1/3 × 10.5² × 24 oe", 2, "M"),
        P("Method 2: 1/3 × 10.5² × 24", 1, "M"),
        P("Method 2: their 1/27 × 1/3 × 10.5² × 24 oe", 1, "M"),
    ],
    rule=best(
        "p1",
        tot(best("p2", "p3"), best("p4", "p5", "p6"), cap=4),
        tot(best("p7", "p8"), best("p9", "p10", "p11"), cap=4),
    ),
    tests=[
        (["p2"], 2),
        (["p3"], 1),
        (["p2", "p4"], 4),
        (["p3", "p5"], 2),
        (["p6"], 1),
        (["p7"], 2),
        (["p8", "p9"], 3),
        (["p7", "p9"], 4),
        (["p10"], 1),
        (["p11"], 1),
        (["p2", "p9"], 2),
    ],
    notes="Two printed methods, each scoring (B2 or M1) for the first step plus (M2 or M1) for the volume, at most 4 without the final answer; "
    "marks from different methods do not add.",
)

S.leaf(
    "21",
    3,
    10,
    "[m =] (6n + 1)/10 oe | 3 | M2 for 2(5m) – 1 = 3(2n) oe or better or M1 for 4^(2(5m)) or for 4^(3(2n)) oe or better",
    [
        P("[m =] (6n + 1)/10 oe", 3),
        P("2(5m) − 1 = 3(2n) oe or better", 2, "M"),
        P("4^(2(5m)) or 4^(3(2n)) oe or better", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="Levels of one route: M2 for equating powers of 4, 2(5m) − 1 = 3(2n), or M1 for writing 16^(5m) as 4^(2(5m)) or 64^(2n) as 4^(3(2n)). "
    "The print sets the M1 powers on the line as 42(5m) and 43(2n); they are the exponents of 4.",
)
# ---------------- page 11 ----------------
S.leaf(
    "22",
    3,
    11,
    "4.4 nfww | 3 | M2 for (50 to 60)/(13 − 0.5) or (50 + 5)/(12 to 13) oe "
    "or M1 for 50 + 5, 50 – 5, 13 + 0.5 or 13 – 0.5 seen",
    [
        P("4.4 nfww", 3),
        P("(50 to 60)/(13 − 0.5) or (50 + 5)/(12 to 13) oe", 2, "M"),
        P("50 + 5, 50 − 5, 13 + 0.5 or 13 − 0.5 seen", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="Levels of one route: M2 for either printed division of bounds, or M1 for any one of the printed bounds seen.",
)

S.write()
