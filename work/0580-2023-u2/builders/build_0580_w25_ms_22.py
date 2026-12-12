# ruff: noqa
# mypy: ignore-errors
# Overlay builder for this unit; strings are verbatim mark-scheme text.
"""Hand overlay for 0580_w25_ms_22 (IGCSE 0580 Paper 2 Extended, Oct/Nov 2025, 100 marks).

Written from the printed mark scheme pages 6-12 (this scheme has four columns:
Question, Answer, Marks, Partial Marks; no Guidance column).
"""

from ovhelp import Stem, P, best, tot

S = Stem("0580_w25_ms_22")

# ---------------- page 6 ----------------
S.leaf("1", 1, 6, "33", [P("33", 1)])

S.leaf("2", 1, 6, "1, 2, 4", [P("1, 2, 4", 1)])

S.leaf(
    "3",
    2,
    6,
    "75 | M1 for 6 × 5 × 2.5 oe",
    [P("75", 2), P("6 × 5 × 2.5 oe", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for 75; otherwise M1 for the volume calculation.",
)

S.leaf(
    "4",
    2,
    6,
    "448 | M1 for 560 × 0.8 oe or B1 for 112",
    [P("448", 2), P("560 × 0.8 oe", 1, "M"), P("112", 1, "B")],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 1)],
    notes="Full marks for 448; otherwise M1 for 560 × 0.8 or B1 for 112 (one mark at most).",
)

S.leaf(
    "5a",
    2,
    6,
    "150 | M1 for 90/360 [× 600] oe",
    [P("150", 2), P("90/360 [× 600] oe", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for 150; otherwise M1 for 90/360 (× 600).",
)

S.leaf(
    "5b",
    3,
    6,
    "Correctly completed pie chart including labels of car [72] and bus [138] | "
    "B2 for 72 or 138 or M1 for 120/600 × 360 oe or B1FT for drawing one correct sector for their angle(s)",
    [
        P(
            "Correctly completed pie chart including labels of car [72] and bus [138]: the car sector "
            "is 72° and the bus sector is 138°, each labelled",
            3,
        ),
        P("72 or 138", 2, "B"),
        P("120/600 × 360 oe", 1, "M"),
        P("drawing one correct sector for their angle(s)", 1, "B", condition="FT their angle(s)"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1), (["p3", "p4"], 1)],
    notes="Drawn answer: the completed pie chart adds a car sector of 72° and a bus sector of 138°, "
    "both labelled (angle values in brackets are optional). Otherwise B2 for 72 or 138, or M1 "
    "for 120/600 × 360, or B1FT for one correct sector drawn for their angle(s); levels, not added.",
)

S.leaf("6a", 1, 6, "105", [P("105", 1)])

S.leaf("6b", 1, 6, "80", [P("80", 1)])

S.leaf(
    "6c",
    2,
    6,
    "125 | FT (180 – their (b)) ÷ 2 + 75; B1 for EAD or EDA = 50 or B1FT for EAD or EDA = "
    "(180 − their (b))/2 correctly evaluated or M1 for (180 – their (b)) ÷ 2 + 75",
    [
        P("125", 2, accept=["FT (180 − their (b)) ÷ 2 + 75"]),
        P("EAD or EDA = 50", 1, "B"),
        P("EAD or EDA = (180 − their (b))/2 correctly evaluated", 1, "B", condition="FT their (b)"),
        P("(180 − their (b)) ÷ 2 + 75", 1, "M"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 1), (["p3"], 1), (["p4"], 1), (["p2", "p4"], 1)],
    notes="Full marks for 125, or FT (180 − their (b)) ÷ 2 + 75. Otherwise one mark at most: B1 for "
    "EAD or EDA = 50, or B1FT for (180 − their (b))/2 correctly evaluated, or M1 for "
    "(180 − their (b)) ÷ 2 + 75.",
)

S.leaf(
    "7",
    2,
    6,
    "[number line: open circle at −4, closed circle at 3, joined by a line] | "
    "B1 for open circle at –4 and closed circle at 3 or for a line between –4 and 3 (any circles)",
    [
        P(
            "Number line from −6 to 6 showing an open circle at −4 and a closed (filled) circle at 3, "
            "joined by a line between them",
            2,
        ),
        P(
            "open circle at −4 and closed circle at 3, or a line between −4 and 3 (any circles)",
            1,
            "B",
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Drawn answer (the inequality −4 < x ≤ 3): the printed picture shows an open circle at −4 "
    "and a filled circle at 3 joined by a straight line. Otherwise B1 for both circles correct, "
    "or for a line between −4 and 3 with any circles.",
)

S.leaf(
    "8",
    2,
    6,
    "2000 – 40p final answer | B1 for 40p or 0.4p in final answer or 2000 – 40p seen then spoilt",
    [
        P("2000 − 40p final answer", 2),
        P("40p or 0.4p in final answer, or 2000 − 40p seen then spoilt", 1, "B"),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for 2000 − 40p as the final answer; otherwise B1.",
)

# ---------------- page 7 ----------------
S.leaf(
    "9",
    3,
    7,
    "5/21 | B2 for 16/21 oe OR M1 for 1 − 1/3 − 3/7 oe; M1 for converting a/3 and b/7 to two "
    "fractions with a common denominator e.g. 1/3 (or their (1 − 1/3)) and 3/7 to 7k/21k and 9k/21k "
    "or 14k/21k and 9k/21k where k is an integer",
    [
        P("5/21", 3),
        P("16/21 oe", 2, "B"),
        P("1 − 1/3 − 3/7 oe", 1, "M"),
        P(
            "converting a/3 and b/7 to two fractions with a common denominator, e.g. 1/3 (or their "
            "(1 − 1/3)) and 3/7 to 7k/21k and 9k/21k, or 14k/21k and 9k/21k, where k is an integer",
            1,
            "M",
        ),
    ],
    rule=best("p1", "p2", tot("p3", "p4", cap=2)),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1), (["p3", "p4"], 2), (["p2", "p3", "p4"], 2)],
    notes="Full marks for 5/21. Otherwise either B2 for 16/21, or the two M1 marks added "
    "(1 − 1/3 − 3/7, and converting to a common denominator), two marks at most.",
)

S.leaf(
    "10a",
    3,
    7,
    "184 with 3, 8 and 10 shown | B1 for 3, 8 and 10; M1 for 3 × 8 + 2 × 8 × 10 or for correct "
    "substitution of unrounded, truncated or incorrectly rounded values",
    [
        P("184 with 3, 8 and 10 shown", 3),
        P("3, 8 and 10", 1, "B"),
        P(
            "3 × 8 + 2 × 8 × 10, or correct substitution of unrounded, truncated or incorrectly rounded values",
            1,
            "M",
        ),
    ],
    rule=best("p1", tot("p2", "p3", cap=2)),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 2)],
    notes="Full marks for 184 with the rounded values 3, 8 and 10 shown. Otherwise B1 for the rounded "
    "values and M1 for the substitution, added.",
)

S.leaf(
    "10b",
    2,
    7,
    "[m =] b/(d + 2k) final answer | M1 for [b =] m(d + 2k)",
    [P("[m =] b/(d + 2k) final answer", 2), P("[b =] m(d + 2k)", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for b/(d + 2k) as the final answer; otherwise M1 for factorising.",
)

S.leaf(
    "11a",
    3,
    7,
    "Three correct pairs with correct reasons: PQR = PST and corresponding angles; PRQ = PTS and "
    "corresponding angles; QPR = TPS and common angle OR Two correct pairs with correct reasons and "
    "correct similarity condition e.g. AAA | B2 for two correct pairs with correct reasons or B1 for "
    "one correct pair with correct reason",
    [
        P(
            "Three correct pairs with correct reasons: PQR = PST and corresponding angles; PRQ = PTS and "
            "corresponding angles; QPR = TPS and common angle. OR two correct pairs with correct reasons "
            "and correct similarity condition e.g. AAA",
            3,
        ),
        P(
            "two correct pairs of equal angles with correct reasons (PQR = PST corresponding; PRQ = PTS corresponding; QPR = TPS common)",
            2,
            "B",
        ),
        P(
            "one correct pair of equal angles with correct reason (PQR = PST corresponding; PRQ = PTS corresponding; QPR = TPS common)",
            1,
            "B",
        ),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1), (["p2", "p3"], 2)],
    notes="Full marks for three angle pairs with reasons, or two pairs with reasons plus a correct "
    "similarity condition (e.g. AAA). Otherwise B2 for two pairs or B1 for one pair, with reasons.",
)

S.leaf(
    "11b",
    2,
    7,
    "15 | M1 for 3/9 = 5/PQ oe or better",
    [P("15", 2), P("3/9 = 5/PQ oe or better", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)

S.leaf(
    "11c",
    2,
    7,
    "16k | M1 for 3² or (1/3)² oe",
    [P("16k", 2), P("3² or (1/3)² oe", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for 16k; otherwise M1 for the area scale factor 3² or (1/3)².",
)

# ---------------- page 8 ----------------
S.leaf(
    "12a",
    3,
    8,
    "[Venn diagram] S only 5, S ∩ C 55, C only 15, outside 25; or S only 0.05, S ∩ C 0.55, "
    "C only 0.15, outside 0.25 | If values placed: B2 for 55 correctly placed OR B1 for 25 correctly "
    "placed, M1 for total S = 60 and total C = 70 with intersection not equal zero/not blank OR Alt "
    "method if probabilities placed: B2 for 0.55 oe correctly placed OR B1 for 0.25 oe correctly "
    "placed, M1 for total S = 0.6 and total C = 0.7 with intersection not equal zero/not blank",
    [
        P(
            "Venn diagram with 5 in S only, 55 in S ∩ C, 15 in C only and 25 outside both circles; "
            "or the probabilities 0.05, 0.55, 0.15 and 0.25 in the same regions",
            3,
        ),
        P("55 correctly placed", 2, "B"),
        P("25 correctly placed", 1, "B"),
        P("total S = 60 and total C = 70 with intersection not equal zero/not blank", 1, "M"),
        P("0.55 oe correctly placed", 2, "B"),
        P("0.25 oe correctly placed", 1, "B"),
        P("total S = 0.6 and total C = 0.7 with intersection not equal zero/not blank", 1, "M"),
    ],
    rule=best("p1", "p2", tot("p3", "p4"), "p5", tot("p6", "p7")),
    tests=[
        (["p2"], 2),
        (["p3"], 1),
        (["p4"], 1),
        (["p3", "p4"], 2),
        (["p5"], 2),
        (["p6", "p7"], 2),
        (["p6"], 1),
        (["p2", "p3", "p4"], 2),
    ],
    notes="Drawn answer: values 5 (S only), 55 (both), 15 (C only), 25 (neither), or the same as "
    "probabilities. Partial, values placed: B2 for 55 correctly placed, or B1 for 25 correctly "
    "placed plus M1 for totals S = 60 and C = 70 with a non-zero intersection. The same routes "
    "apply with probabilities (0.55; 0.25; totals 0.6 and 0.7).",
)

S.leaf("12b_i", 1, 8, "70/100 oe", [P("70/100 oe", 1)])

S.leaf(
    "12b_ii",
    1,
    8,
    "55/100 oe | FT their 55/100 from their Venn diagram",
    [P("55/100 oe", 1, accept=["FT their 55/100 from their Venn diagram"])],
    notes="Follow through their intersection value from their Venn diagram, over 100.",
)

S.leaf(
    "12b_iii",
    1,
    8,
    "85/100 oe | FT (their 25 + their 5 + their 55)/100 or 1 − their 15/100 from their Venn diagram",
    [
        P(
            "85/100 oe",
            1,
            accept=[
                "FT (their 25 + their 5 + their 55)/100 from their Venn diagram",
                "FT 1 − their 15/100 from their Venn diagram",
            ],
        )
    ],
    notes="Follow through from their Venn diagram: (their 25 + their 5 + their 55)/100 or "
    "1 − their 15/100.",
)

S.leaf(
    "13a",
    2,
    8,
    "2⁸ × 3³ × 5² × 7^[1] cao | M1 for [14 =] 2 × 7 soi",
    [P("2⁸ × 3³ × 5² × 7^[1] cao", 2), P("[14 =] 2 × 7 soi", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for 2⁸ × 3³ × 5² × 7 (the index 1 on 7 is optional), cao; otherwise M1 for 14 = 2 × 7.",
)

S.leaf(
    "13b",
    2,
    8,
    "50 or –86 400 | M1 for 2³ × 3³ [× 5⁰] or 2⁶ × 3³ [× 5⁰] oe or 2⁴ × 5² or 2 × 5² oe or SC1 for "
    "answers –50, [–]400, [–]1350, [–]3200, [–]10 800, 86 400 oe",
    [
        P("50 or −86 400", 2),
        P("2³ × 3³ [× 5⁰] or 2⁶ × 3³ [× 5⁰] oe or 2⁴ × 5² or 2 × 5² oe", 1, "M"),
        P("answers −50, [−]400, [−]1350, [−]3200, [−]10 800, 86 400 oe", 1, "SC"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 1)],
    notes="Full marks for 50 or −86 400; otherwise M1 for the method, or SC1 for one of the listed "
    "answers (one mark at most).",
)

S.leaf(
    "14a",
    2,
    8,
    "81 | B1 for 3⁴ or 3² × 9 or 9 × 9",
    [P("81", 2), P("3⁴ or 3² × 9 or 9 × 9", 1, "B")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)

S.leaf(
    "14b",
    2,
    8,
    "[±] 1/64 | M1 for 1/4³ or 64⁻¹ or 1/√4096",
    [P("[±] 1/64", 2), P("1/4³ or 64⁻¹ or 1/√4096", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for 1/64 (the ± is optional); otherwise M1.",
)

# ---------------- page 9 ----------------
S.leaf("15a", 1, 9, "(x + 8)(x – 8) final answer", [P("(x + 8)(x − 8) final answer", 1)])

S.leaf(
    "15b",
    2,
    9,
    "(x – 2y)(11x – 12y) oe final answer | M1 for (x – 2y)(5x + 6(x – 2y)) or for (x + ay)(11x + by) "
    "where ab = 24 or 11a + b = – 34 or for correct answer seen and spoilt. If 0 scored, SC1 for "
    "11x² – 34xy + 24y²",
    [
        P("(x − 2y)(11x − 12y) oe final answer", 2),
        P(
            "(x − 2y)(5x + 6(x − 2y)), or (x + ay)(11x + by) where ab = 24 or 11a + b = −34, "
            "or correct answer seen and spoilt",
            1,
            "M",
        ),
        P("11x² − 34xy + 24y²", 1, "SC", condition="If 0 scored"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 1)],
    notes="Full marks for (x − 2y)(11x − 12y) as the final answer; otherwise M1, or if 0 scored SC1 "
    "for the expanded form.",
)

S.leaf(
    "16",
    4,
    9,
    "36 | M3 for 360 ÷ (360/15 − 14) oe or B2 for 24 or 156 or M1 for 360 ÷ 15 or (15 − 2) × 180/15 oe",
    [
        P("36", 4),
        P("360 ÷ (360/15 − 14) oe", 3, "M"),
        P("24 or 156", 2, "B"),
        P("360 ÷ 15 or (15 − 2) × 180/15 oe", 1, "M"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 3), (["p3"], 2), (["p4"], 1), (["p3", "p4"], 2)],
    notes="Full marks for 36; otherwise the best of M3, B2 or M1 (levels, not added).",
)

S.leaf(
    "17a",
    5,
    9,
    "3√17 cao | B4 for answer equivalent to 3√17 but not in the correct form e.g. 3√68/2, 6√17/2, √153 "
    "OR B3 for √68 or 2√17 or M2 for (9 – 1)² + (–5 – – 3)² oe or M1 for (9 – 1) or (–5 – – 3) oe "
    "and M1 for √(their 68) × 3/2 oe",
    [
        P("3√17 cao", 5),
        P(
            "answer equivalent to 3√17 but not in the correct form, e.g. 3√68/2, 6√17/2, √153",
            4,
            "B",
        ),
        P("√68 or 2√17", 3, "B"),
        P("(9 − 1)² + (−5 − −3)² oe", 2, "M"),
        P("(9 − 1) or (−5 − −3) oe", 1, "M"),
        P("√(their 68) × 3/2 oe", 1, "M"),
    ],
    rule=best("p1", "p2", tot(best("p3", "p4", "p5"), "p6", cap=4)),
    tests=[
        (["p2"], 4),
        (["p3"], 3),
        (["p4"], 2),
        (["p5"], 1),
        (["p6"], 1),
        (["p3", "p6"], 4),
        (["p4", "p6"], 3),
        (["p5", "p6"], 2),
        (["p2", "p3", "p6"], 4),
    ],
    notes="Full marks for 3√17 cao. Otherwise B4 for an equivalent answer not in simplest form, OR the "
    "best of B3/M2/M1 for the length of BD plus M1 for √(their 68) × 3/2, four marks at most.",
)

S.leaf(
    "17b",
    2,
    9,
    "(– 4, 5) | B1 for each coordinate",
    [P("(−4, 5)", 2), P("x-coordinate −4", 1, "B"), P("y-coordinate 5", 1, "B")],
    rule=best("p1", tot("p2", "p3")),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 2)],
    notes="B1 for each correct coordinate.",
)

S.leaf(
    "17c",
    4,
    9,
    "y = (1/4)x + 6 final answer | M1 for [grad BD =] (9 − 1)/(−5 − −3) oe; M1 for [grad AC =] "
    "−1/(their grad BD); M1 for their (– 4, 5) substituted into y = their mx + c oe",
    [
        P("y = (1/4)x + 6 final answer", 4),
        P("[grad BD =] (9 − 1)/(−5 − −3) oe", 1, "M"),
        P("[grad AC =] −1/(their grad BD)", 1, "M"),
        P("their (−4, 5) substituted into y = their mx + c oe", 1, "M"),
    ],
    rule=best("p1", tot("p2", "p3", "p4", cap=3)),
    tests=[(["p2"], 1), (["p3"], 1), (["p4"], 1), (["p2", "p3"], 2), (["p2", "p3", "p4"], 3)],
    notes="Full marks for y = (1/4)x + 6 as the final answer; otherwise the three M1 marks add, "
    "three marks at most.",
)

# ---------------- page 10 ----------------
S.leaf(
    "18",
    3,
    10,
    "2(4 – √6) or 8 – 2√6 | M2 for 20(4 − √6)/(16 + 4√6 − 4√6 − 6) oe or better or M1 for "
    "20/(4 + √6) × (4 − √6)/(4 − √6) oe",
    [
        P("2(4 − √6) or 8 − 2√6", 3),
        P("20(4 − √6)/(16 + 4√6 − 4√6 − 6) oe or better", 2, "M"),
        P("20/(4 + √6) × (4 − √6)/(4 − √6) oe", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1), (["p2", "p3"], 2)],
    notes="Full marks for 2(4 − √6) or 8 − 2√6; otherwise M2 or M1 (levels).",
)

S.leaf(
    "19",
    3,
    10,
    "√99 and states this is less than 10 oe | B2 for √99 or M2 for 5² + 5² + 7² oe or M1 for "
    "5² + 5² or 5² + 7² oe",
    [
        P("√99 and states this is less than 10 oe", 3),
        P("√99", 2, "B"),
        P("5² + 5² + 7² oe", 2, "M"),
        P("5² + 5² or 5² + 7² oe", 1, "M"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 2), (["p3"], 2), (["p4"], 1), (["p3", "p4"], 2)],
    notes="Full marks for √99 with the statement that it is less than 10 (the rod length). Otherwise "
    "B2 for √99, or M2, or M1 (levels).",
)

S.leaf("20a_i", 1, 10, "10", [P("10", 1)])

S.leaf(
    "20a_ii",
    2,
    10,
    "–17 | M1 for g(–7) oe or 3(21/(2x − 1)) + 4 oe soi",
    [P("−17", 2), P("g(−7) oe or 3(21/(2x − 1)) + 4 oe soi", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)

S.leaf(
    "20a_iii",
    3,
    10,
    "(21 + x)/(2x) or 21/(2x) + 1/2 oe final answer | M2 for one step from answer e.g. "
    "x = (21 + y)/(2y) or x = 21/(2y) + 1/2 or 2y = 21/x + 1 or 2xy = 21 + x or 2y = (21 + x)/x "
    "or M1 for correct first step e.g. x = 21/(2y − 1) or better or y(2x – 1) = 21 or better",
    [
        P("(21 + x)/(2x) or 21/(2x) + 1/2 oe final answer", 3),
        P(
            "one step from answer, e.g. x = (21 + y)/(2y) or x = 21/(2y) + 1/2 or 2y = 21/x + 1 "
            "or 2xy = 21 + x or 2y = (21 + x)/x",
            2,
            "M",
        ),
        P(
            "correct first step, e.g. x = 21/(2y − 1) or better, or y(2x − 1) = 21 or better",
            1,
            "M",
        ),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1), (["p2", "p3"], 2)],
    notes="Full marks for the inverse as the final answer; otherwise M2 for one step from the answer "
    "or M1 for a correct first step.",
)

S.leaf(
    "20b",
    5,
    10,
    "5/3 and −5/2 oe | B3 for 6x² + 5x – 25 [= 0] or M1 for 21 = (2x – 1)(3x + 4) oe, B1 for "
    "6x² – 3x + 8x – 4 or better and M1 for correct method to solve their three-term quadratic e.g. "
    "(3x – 5)(2x + 5) [= 0] or (−5 ± √(5² − 4 × 6 × −25))/12 oe",
    [
        P("5/3 and −5/2 oe", 5),
        P("6x² + 5x − 25 [= 0]", 3, "B"),
        P("21 = (2x − 1)(3x + 4) oe", 1, "M"),
        P("6x² − 3x + 8x − 4 or better", 1, "B"),
        P(
            "correct method to solve their three-term quadratic, e.g. (3x − 5)(2x + 5) [= 0] or "
            "(−5 ± √(5² − 4 × 6 × −25))/12 oe",
            1,
            "M",
        ),
    ],
    rule=best("p1", tot(best("p2", tot("p3", "p4")), "p5", cap=4)),
    tests=[
        (["p2"], 3),
        (["p3"], 1),
        (["p4"], 1),
        (["p3", "p4"], 2),
        (["p5"], 1),
        (["p2", "p5"], 4),
        (["p3", "p4", "p5"], 3),
        (["p2", "p3", "p4", "p5"], 4),
    ],
    notes="Full marks for both solutions. Otherwise B3 for the quadratic 6x² + 5x − 25 = 0, or "
    "M1 + B1 for forming and expanding it; plus M1 for a correct method to solve their "
    "three-term quadratic; four marks at most.",
)

# ---------------- page 11 ----------------
S.leaf(
    "21a",
    2,
    11,
    "Correct sketch to go through (0, 1), (180, –1) and (360, 1) [picture of y = cos x] | M1 for "
    "correct cos curve shape through (0, 1) or for almost correct sketch within tolerance but with an "
    "omission at either end or for almost correct sketch within tolerance but with incorrect curvature "
    "in one place only",
    [
        P(
            "Correct sketch of y = cos x for 0° ≤ x ≤ 360° going through (0, 1), (180, −1) and (360, 1)",
            2,
        ),
        P(
            "correct cos curve shape through (0, 1), or almost correct sketch within tolerance but with an "
            "omission at either end, or almost correct sketch within tolerance but with incorrect curvature "
            "in one place only",
            1,
            "M",
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Drawn answer: the printed picture is one full cosine wave starting at (0, 1), crossing the "
    "x-axis near 90 and 270, minimum at (180, −1), ending at (360, 1). Otherwise M1 for one of the "
    "listed near-misses; the scheme gives no numeric tolerance.",
)

S.leaf(
    "21b",
    3,
    11,
    "150 and 210 | B2 for one correct answer or M1 for cos x = −√3/2 or better or B1 for 30 or –30. "
    "If M1, B1 or 0 scored, award SC1 for two answers in range with a sum of 360",
    [
        P("150 and 210", 3),
        P("one correct answer (150 or 210)", 2, "B"),
        P("cos x = −√3/2 or better", 1, "M"),
        P("30 or −30", 1, "B"),
        P("two answers in range with a sum of 360", 1, "SC", condition="If M1, B1 or 0 scored"),
    ],
    rule=best("p1", "p2", tot(best("p3", "p4"), "p5")),
    tests=[
        (["p2"], 2),
        (["p3"], 1),
        (["p4"], 1),
        (["p5"], 1),
        (["p3", "p5"], 2),
        (["p4", "p5"], 2),
        (["p3", "p4"], 1),
        (["p2", "p5"], 2),
    ],
    notes="Full marks for 150 and 210. Otherwise B2 for one correct answer, or M1 or B1; the SC1 for two "
    "answers in range adding to 360 is awarded when M1, B1 or 0 has been scored, so it adds to "
    "the M1 or B1.",
)

S.leaf(
    "22",
    3,
    11,
    "[b =] 10 [c =] 37 | B2 for b = 10 or c = 37 OR M1 for correct method for b e.g. (x + 5)² + 12; "
    "2x + b = 0 oe; −b/(2[1]) = −5. M1 for correct method for c e.g. x² + 5x + 5x + 25 [+ 12] oe; "
    "12 = (–5)² + their b × –5 + c oe; c − (their b)²/(4[1]) = 12 oe",
    [
        P("[b =] 10 and [c =] 37", 3),
        P("b = 10 or c = 37", 2, "B"),
        P("correct method for b, e.g. (x + 5)² + 12; 2x + b = 0 oe; −b/(2[1]) = −5", 1, "M"),
        P(
            "correct method for c, e.g. x² + 5x + 5x + 25 [+ 12] oe; 12 = (−5)² + their b × −5 + c oe; "
            "c − (their b)²/(4[1]) = 12 oe",
            1,
            "M",
        ),
    ],
    rule=best("p1", "p2", tot("p3", "p4")),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1), (["p3", "p4"], 2), (["p2", "p3", "p4"], 2)],
    notes="Full marks for b = 10 and c = 37. Otherwise B2 for one of them correct, OR the two method "
    "marks added.",
)

# ---------------- page 12 ----------------
S.leaf(
    "23a",
    1,
    12,
    "240/360 × 2 × π × 12 oe | M1",
    [P("240/360 × 2 × π × 12 oe", 1, "M")],
    notes="Show-that: M1 for the arc length calculation 240/360 × 2 × π × 12.",
)

S.leaf(
    "23b",
    6,
    12,
    "(256√5)π/3 cao | B5 for answer (256√5)/3 or (256√5)π/3 seen then spoilt or an answer equivalent "
    "to (256√5)π/3 but not in required form OR B2 for radius of cone = 8 oe or M1 for 2πr = 16π; "
    "B2 for [height of cone =] √80 oe or M1 for 12² = their 8² + h² or better; M1dep for "
    "1/3 × π × their 8² × their √80 oe dep on attempt at Pythagoras to find height of cone",
    [
        P("(256√5)π/3 cao", 6),
        P(
            "answer (256√5)/3 or (256√5)π/3 seen then spoilt, or an answer equivalent to (256√5)π/3 but "
            "not in required form",
            5,
            "B",
        ),
        P("radius of cone = 8 oe", 2, "B"),
        P("2πr = 16π", 1, "M"),
        P("[height of cone =] √80 oe", 2, "B"),
        P("12² = their 8² + h² or better", 1, "M"),
        P(
            "1/3 × π × their 8² × their √80 oe",
            1,
            "M",
            condition="dep on attempt at Pythagoras to find height of cone",
        ),
    ],
    rule=best("p1", "p2", tot(best("p3", "p4"), best("p5", "p6"), "p7", cap=5)),
    tests=[
        (["p2"], 5),
        (["p3"], 2),
        (["p4"], 1),
        (["p5"], 2),
        (["p6"], 1),
        (["p3", "p5"], 4),
        (["p3", "p5", "p7"], 5),
        (["p4", "p6", "p7"], 3),
        (["p3", "p4", "p5", "p6", "p7"], 5),
    ],
    notes="Full marks for (256√5)π/3 cao. Otherwise B5, OR the radius marks (B2 or M1) plus the height "
    "marks (B2 or M1) plus M1dep for the volume, which needs an attempt at Pythagoras for the "
    "height; five marks at most.",
)

S.leaf(
    "24",
    2,
    12,
    "[n =] 4/3 | B1 for 3^(3n[x]) or 3^(4[x])",
    [P("[n =] 4/3", 2), P("3^(3n[x]) or 3^(4[x])", 1, "B")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="Full marks for n = 4/3; otherwise B1 for writing either side as a power of 3 (the x is optional).",
)

S.write()
