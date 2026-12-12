# ruff: noqa
# mypy: ignore-errors
# Overlay builder for this unit; strings are verbatim mark-scheme text.
"""Hand overlay for 0580_s26_ms_21 (0580/21 Paper 2 Extended, May/June 2026, max 100).

Det parse failed; base is the partial tree in det-partial/. The parser split printed 25(b)
(3 B1 rows, page 16) into two leaves both id 25b (2 marks and 1 mark); the single 25b entry
below replaces the 2-mark leaf (selector marks=2) and holds all three rows.
"""

from ovhelp import Stem, P, best, tot

S = Stem("0580_s26_ms_21")

# ---------------- page 8 ----------------
S.leaf("1", 1, 8, "1", [P("1", 1)])

S.leaf(
    "2",
    2,
    8,
    "3 | M1 for 7x = 25 − 4 or better",
    [P("3", 2), P("7x = 25 − 4 or better", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="2 marks for 3; otherwise M1 for 7x = 25 − 4 or better.",
)

S.leaf(
    "3",
    2,
    8,
    "130 | B1 for 25 or 100 or 30 or M1 for 4 × 5² + 3 × 10",
    [P("130", 2), P("25 or 100 or 30", 1, "B"), P("4 × 5² + 3 × 10", 1, "M")],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 1)],
    notes="2 marks for 130; otherwise one mark: B1 for 25 or 100 or 30, or M1 for 4 × 5² + 3 × 10.",
)

S.leaf(
    "4",
    2,
    8,
    "30 | M1 for 6 = (1/12)(6 + 6 + 2L) oe | Guidance: Allow better for M1, e.g. 12 × 6 − 6 − 6, "
    "72 − 6 − 6 [= 60]. Condone 60 as answer for M1 provided working seen.",
    [
        P("30", 2),
        P(
            "6 = (1/12)(6 + 6 + 2L) oe",
            1,
            "M",
            accept=[
                "better, e.g. 12 × 6 − 6 − 6",
                "72 − 6 − 6 [= 60]",
                "60 as answer, provided working seen",
            ],
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="2 marks for 30; otherwise M1 for 6 = (1/12)(6 + 6 + 2L) oe. Allow better for M1, "
    "e.g. 12 × 6 − 6 − 6 or 72 − 6 − 6 [= 60]. Condone 60 as answer for M1 provided working seen.",
)

S.leaf("5a", 1, 8, "July", [P("July", 1)])

S.leaf(
    "5b",
    2,
    8,
    "12 | B1 for correct vertical scale soi (minor gridlines every 3) or M1 for 9 ÷ 3 | "
    "Guidance: e.g. May swimming = 18. M1 may be implied by reference to one row horizontally being 3.",
    [
        P("12", 2),
        P("correct vertical scale soi (minor gridlines every 3), e.g. May swimming = 18", 1, "B"),
        P("9 ÷ 3", 1, "M", accept=["reference to one row horizontally being 3"]),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 1)],
    notes="2 marks for 12; otherwise one mark: B1 for the correct vertical scale soi (minor gridlines "
    "every 3, e.g. May swimming = 18) or M1 for 9 ÷ 3. M1 may be implied by reference to one row "
    "horizontally being 3.",
)

S.leaf(
    "6",
    2,
    8,
    "x = 5, y = 7 | B1 for x = 5 | B1 for y = 7",
    [P("x = 5, y = 7", 2), P("x = 5", 1, "B"), P("y = 7", 1, "B")],
    rule=best("p1", tot("p2", "p3")),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 2)],
    notes="B1 for x = 5 and B1 for y = 7.",
)
# ---------------- page 9 ----------------
S.leaf(
    "7",
    2,
    9,
    "225 | B1 for QPR or QRP = 45 or the bearing of P from R is 45 or for indicating correct bearing "
    "on diagram | Guidance: May be on diagram. May be implied by 180 + their RPQ or 360 − their 135. "
    "Do not allow more than one bearing marked. [Diagram: north line drawn upwards at P; Q directly "
    "south of P with PQ = 40 km; R due west of Q with RQ = 40 km; the bearing of R from P is marked at P "
    "as the reflex angle measured clockwise from the north line round to the line PR.]",
    [
        P("225", 2),
        P(
            "QPR or QRP = 45 or the bearing of P from R is 45, or indicating correct bearing on diagram",
            1,
            "B",
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="2 marks for 225; otherwise B1 for angle QPR or QRP = 45, or the bearing of P from R is 45, or "
    "for indicating the correct bearing on the diagram (the angle at P measured clockwise from north "
    "round to the line PR). May be on diagram. May be implied by 180 + their RPQ or 360 − their 135. "
    "Do not allow more than one bearing marked.",
)

S.leaf(
    "8a",
    2,
    9,
    "(0.5, 6) oe | B1 for (a, 6), a ≠ 0.5 or for (0.5, b), b ≠ 2, 6",
    [P("(0.5, 6) oe", 2), P("(a, 6), a ≠ 0.5", 1, "B"), P("(0.5, b), b ≠ 2, 6", 1, "B")],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 1), (["p3"], 1)],
    notes="2 marks for (0.5, 6) oe; otherwise B1 for a point with the correct y-coordinate 6 or the "
    "correct x-coordinate 0.5 (with y not 2 or 6).",
)

S.leaf(
    "8b",
    2,
    9,
    "column vector (−1 over −4) | B1 for column vector (k over −4) or (−1 over k) or (1 over 4) | "
    "Guidance: For B1, condone the vector with a fraction line.",
    [
        P("column vector with top −1 and bottom −4", 2),
        P(
            "column vector (k over −4) or (−1 over k) or (1 over 4)",
            1,
            "B",
            accept=["the vector written with a fraction line (for B1)"],
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="2 marks for the column vector (−1, −4) [top −1, bottom −4]; otherwise B1 for one correct "
    "component (k over −4 or −1 over k) or for (1 over 4). For B1, condone the vector with a fraction line.",
)

S.leaf(
    "8c",
    4,
    9,
    "2 | B1 for 4 = [0² + a × 0 +] b soi oe | B2 for a = 3 soi or M1 for 8 = 1² + a[×1] + b oe or better "
    "e.g. with their b | M1 for c = (−2)² + a(−2) + b oe or better e.g. with their a and their b | "
    "Maximum of 3 marks if answer incorrect. | Guidance: B1 implied by y = x² + ax + 4. "
    "B2 implied by e.g. y = x² + 3x + 4.",
    [
        P("2", 4),
        P("4 = [0² + a × 0 +] b soi oe", 1, "B", accept=["implied by y = x² + ax + 4"]),
        P("a = 3 soi", 2, "B", accept=["implied by e.g. y = x² + 3x + 4"]),
        P("8 = 1² + a[×1] + b oe or better e.g. with their b", 1, "M"),
        P("c = (−2)² + a(−2) + b oe or better e.g. with their a and their b", 1, "M"),
    ],
    rule=best("p1", tot("p2", best("p3", "p4"), "p5", cap=3)),
    tests=[
        (["p2"], 1),
        (["p3"], 2),
        (["p4"], 1),
        (["p5"], 1),
        (["p2", "p3"], 3),
        (["p2", "p4", "p5"], 3),
        (["p2", "p3", "p5"], 3),
        (["p3", "p4"], 2),
    ],
    notes="4 marks for 2. Otherwise add B1 for b = 4, B2 for a = 3 (or M1 for 8 = 1 + a + b), and M1 "
    "for c = (−2)² + a(−2) + b with their a and b; maximum of 3 marks if answer incorrect.",
)
# ---------------- page 10 ----------------
S.leaf(
    "9",
    1,
    10,
    "[Venn diagram, sets A and B overlapping inside the universal set: the region in A only is unshaded; "
    "the intersection A ∩ B, the region in B only, and the region outside both circles are shaded.]",
    [
        P(
            "Shading: everything except the part of A outside B is shaded, i.e. A ∩ B, B only and the region "
            "outside A ∪ B shaded; A only unshaded (region A′ ∪ B)",
            1,
        )
    ],
    notes="Drawn answer. The printed answer shades all of the rectangle except the part of A that is not "
    "in B (shaded region is A′ ∪ B).",
)

S.leaf(
    "10a",
    1,
    10,
    "56 | Guidance: Allow answer 2³ × 7 isw.",
    [P("56", 1, accept=["answer 2³ × 7 isw"])],
    notes="Allow answer 2³ × 7 isw.",
)

S.leaf(
    "10b",
    2,
    10,
    "2⁸ × 3⁸ × 5³ × c⁴ | B1 for 2⁶ × 3⁸ × 5² × c⁴ or for [20 =] 2² × 5 oe or M1 for correct factor "
    "tree/diagram/list/table for 20 | Guidance: Allow B1 for the inclusion of 1 with correct factors.",
    [
        P("2⁸ × 3⁸ × 5³ × c⁴", 2),
        P("2⁶ × 3⁸ × 5² × c⁴", 1, "B"),
        P("[20 =] 2² × 5 oe", 1, "B", accept=["inclusion of 1 with correct factors"]),
        P("correct factor tree/diagram/list/table for 20", 1, "M"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 1), (["p3"], 1), (["p4"], 1), (["p2", "p3"], 1)],
    notes="2 marks for 2⁸ × 3⁸ × 5³ × c⁴; otherwise one mark from B1 for 2⁶ × 3⁸ × 5² × c⁴, B1 for "
    "20 = 2² × 5, or M1 for a correct factor tree/diagram/list/table for 20. Allow B1 for the "
    "inclusion of 1 with correct factors.",
)

S.leaf(
    "11a",
    3,
    10,
    "2n + 1 oe final answer | B2 for 3n − 4 for sequence C or B1 for 3n + j or kn − 4, k ≠ 0 for sequence C, "
    "or M1 for their nth term − (n − 5) | OR | B2 for 5, 7, 9 for sequence A or B1 for −3, −2, −1 for "
    "sequence B | Guidance: 3n − 4 − (n − 5) scores 3 marks. their nth term must be equivalent to the "
    "form an + b.",
    [
        P("2n + 1 oe final answer", 3, accept=["3n − 4 − (n − 5)"]),
        P("3n − 4 for sequence C", 2, "B"),
        P("3n + j or kn − 4, k ≠ 0 for sequence C", 1, "B"),
        P(
            "their nth term − (n − 5)",
            1,
            "M",
            condition="their nth term must be equivalent to the form an + b",
        ),
        P("5, 7, 9 for sequence A", 2, "B"),
        P("−3, −2, −1 for sequence B", 1, "B"),
    ],
    rule=best("p1", "p2", "p3", "p4", "p5", "p6"),
    tests=[
        (["p2"], 2),
        (["p3"], 1),
        (["p4"], 1),
        (["p5"], 2),
        (["p6"], 1),
        (["p3", "p4"], 1),
        (["p2", "p5"], 2),
    ],
    notes="3 marks for 2n + 1 oe final answer (3n − 4 − (n − 5) scores 3). Otherwise the best of: B2 for "
    "3n − 4 for sequence C or B1 for 3n + j or kn − 4 or M1 for their nth term − (n − 5) (their nth "
    "term of the form an + b); OR B2 for 5, 7, 9 for sequence A or B1 for −3, −2, −1 for sequence B.",
)

S.leaf("11b_i", 1, 10, "16", [P("16", 1)])

S.leaf(
    "11b_ii",
    2,
    10,
    "2^(n − 2) oe final answer | B1 for [c ×] 2^(an + k), a > 0 or for [c ×] (1/2)^(k − an), a > 0 | "
    "Guidance: For 2 marks (or 1 if spoilt) equivalents include 2ⁿ/4, (1/2)(2)^(n − 1), (1/2)^(2 − n). "
    "Allow other variables for n. Condone e.g. n = 2^(n − 2).",
    [
        P(
            "2^(n − 2) oe final answer",
            2,
            accept=[
                "2ⁿ/4",
                "(1/2)(2)^(n − 1)",
                "(1/2)^(2 − n)",
                "other variables for n",
                "n = 2^(n − 2)",
            ],
        ),
        P("[c ×] 2^(an + k), a > 0", 1, "B"),
        P("[c ×] (1/2)^(k − an), a > 0", 1, "B"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 1), (["p3"], 1)],
    notes="2 marks for 2^(n − 2) oe final answer (equivalents include 2ⁿ/4, (1/2)(2)^(n − 1), "
    "(1/2)^(2 − n); 1 mark if spoilt). Otherwise B1 for [c ×] 2^(an + k) or [c ×] (1/2)^(k − an), "
    "a > 0. Allow other variables for n; condone e.g. n = 2^(n − 2).",
)
# ---------------- page 11 ----------------
S.leaf(
    "12",
    2,
    11,
    "−5 | M1 for (20 − 10)/(3 − 5) oe | Guidance: M1 for −5/1, −10/2 etc.",
    [P("−5", 2), P("(20 − 10)/(3 − 5) oe", 1, "M", accept=["−5/1", "−10/2 etc."])],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="2 marks for −5; otherwise M1 for (20 − 10)/(3 − 5) oe (e.g. −5/1, −10/2).",
)

S.leaf(
    "13a",
    2,
    11,
    "0.71124 cao | B1 for 0.92424[…] or answer 0.7112…. | Guidance: Working via fractions can gain full "
    "marks if correct answer reached, or B1 for decimals as shown. B1 for answer 0.711 2̇4̇ "
    "(dots over the 2 and the 4).",
    [
        P("0.71124 cao", 2),
        P(
            "0.92424[…] or answer 0.7112…",
            1,
            "B",
            accept=["answer 0.711 2̇4̇ (0.71124 with 24 recurring)"],
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="2 marks for 0.71124 cao; working via fractions can gain full marks if the correct answer is "
    "reached. Otherwise B1 for 0.92424[…] or answer 0.7112… (including answer 0.711 2̇4̇).",
)

S.leaf(
    "13b",
    2,
    11,
    "61/90 oe fraction | M1 for 67.77… − 6.77… oe | Guidance: oe e.g. 6.77… − 0.67… implied by 6.1/9",
    [
        P("61/90 oe fraction", 2),
        P("67.77… − 6.77… oe", 1, "M", accept=["6.77… − 0.67…", "implied by 6.1/9"]),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="2 marks for 61/90 oe fraction; otherwise M1 for 67.77… − 6.77… oe (e.g. 6.77… − 0.67…, "
    "implied by 6.1/9).",
)

S.leaf(
    "14a_i",
    1,
    11,
    "2.5 | Guidance: Accept answers that round to 2.5. Accept 2 hours 30 minutes. "
    "Do not accept 2:30 or 2.30.",
    [P("2.5", 1, accept=["answers that round to 2.5", "2 hours 30 minutes"])],
    rejected=["2:30", "2.30"],
    notes="Accept answers that round to 2.5 and 2 hours 30 minutes; do not accept 2:30 or 2.30.",
)

S.leaf(
    "14a_ii",
    2,
    11,
    "1.2 | B1 for [LQ =] 1.8 or [UQ =] 3 | Guidance: Values may be written on diagram for B1. Allow B1 if "
    "1.8 or 3 given as answer. B0 for 3 coming from 4.5 − 1.5. Accept 1 hour 12 minutes. Do not accept "
    "1:12 or 1.12; these would imply B1.",
    [
        P("1.2", 2, accept=["1 hour 12 minutes"]),
        P(
            "[LQ =] 1.8 or [UQ =] 3",
            1,
            "B",
            accept=[
                "values written on diagram",
                "1.8 or 3 given as answer",
                "1:12 or 1.12 (imply B1)",
            ],
            condition="B0 for 3 coming from 4.5 − 1.5",
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    rejected=["1:12 (B1 only)", "1.12 (B1 only)"],
    notes="2 marks for 1.2 (accept 1 hour 12 minutes; 1:12 or 1.12 are not accepted but imply B1). "
    "Otherwise B1 for LQ = 1.8 or UQ = 3, which may be on the diagram or given as the answer; "
    "B0 for 3 coming from 4.5 − 1.5.",
)

S.leaf(
    "14b",
    2,
    11,
    "11, 27 | B1 for each",
    [P("11, 27", 2), P("11", 1, "B"), P("27", 1, "B")],
    rule=best("p1", tot("p2", "p3")),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 2)],
    notes="B1 for each of 11 and 27.",
)

S.leaf(
    "15",
    4,
    11,
    "6 | M3 for k/4 = (135/360) × 4 oe | OR | M1 for (90/360) × π × t² oe | M1 for (135/360) × π × (2t)² oe | "
    "Guidance: For M3, π and t² should have been cancelled. Ignore inclusion of k for first two M marks. "
    "(1/4)πt² ; (3/8) × π × 4t², (3/2)πt²",
    [
        P("6", 4),
        P("k/4 = (135/360) × 4 oe", 3, "M", condition="π and t² should have been cancelled"),
        P("(90/360) × π × t² oe", 1, "M", accept=["(1/4)πt²", "inclusion of k ignored"]),
        P(
            "(135/360) × π × (2t)² oe",
            1,
            "M",
            accept=["(3/8) × π × 4t²", "(3/2)πt²", "inclusion of k ignored"],
        ),
    ],
    rule=best("p1", "p2", tot("p3", "p4")),
    tests=[(["p2"], 3), (["p3"], 1), (["p4"], 1), (["p3", "p4"], 2), (["p2", "p3", "p4"], 3)],
    notes="4 marks for 6. Otherwise M3 for k/4 = (135/360) × 4 oe (π and t² cancelled), OR M1 for each "
    "sector area (90/360) × π × t² and (135/360) × π × (2t)² oe. Ignore inclusion of k for these two "
    "M marks.",
)

S.leaf(
    "16",
    2,
    11,
    "3x² + 13ax + 4a² final answer | B1 for three correct terms from 3x² + ax + 12ax + 4a² | "
    "Guidance: 13ax counts as two correct terms.",
    [
        P("3x² + 13ax + 4a² final answer", 2),
        P(
            "three correct terms from 3x² + ax + 12ax + 4a²",
            1,
            "B",
            accept=["13ax counts as two correct terms"],
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="2 marks for 3x² + 13ax + 4a² final answer; otherwise B1 for three correct terms of "
    "3x² + ax + 12ax + 4a² (13ax counts as two correct terms).",
)
# ---------------- page 12 ----------------
S.leaf(
    "17a",
    2,
    12,
    "Shape drawn at (0, 7), (−4, 9), (−6, 5), (−2, 5) | B1 for reflection in x = k or in y = 1 or for three "
    "correct vertices | Guidance: Note: reflection in y = 1 has coordinates (2, −5), (4, −3), (8, −3), (6, −7).",
    [
        P("Shape drawn with vertices at (0, 7), (−4, 9), (−6, 5), (−2, 5)", 2),
        P(
            "reflection in x = k or in y = 1 (reflection in y = 1 has vertices (2, −5), (4, −3), (8, −3), (6, −7))",
            1,
            "B",
        ),
        P("three of the vertices (0, 7), (−4, 9), (−6, 5), (−2, 5) correct", 1, "B"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 1)],
    notes="2 marks for the shape drawn at (0, 7), (−4, 9), (−6, 5), (−2, 5); otherwise B1 for a reflection "
    "in x = k or in y = 1, or for three correct vertices.",
)

S.leaf(
    "17b",
    3,
    12,
    "Enlargement; −1/2; (2, −1) | B1 for each | Guidance: Do not allow dilation or reduction. If more than "
    "one transformation, award 0 marks. Treat extra properties as choice. Condone 2, −1 and ‘origin 2, −1’. "
    "Do not treat centre as a column vector as an additional transformation.",
    [
        P("Enlargement, scale factor −1/2, centre (2, −1)", 3),
        P("Enlargement", 1, "B"),
        P("[scale factor] −1/2", 1, "B"),
        P(
            "[centre] (2, −1)",
            1,
            "B",
            accept=[
                "2, −1",
                "origin 2, −1",
                "centre written as a column vector (not an additional transformation)",
            ],
        ),
    ],
    rule=best("p1", tot("p2", "p3", "p4")),
    tests=[(["p2"], 1), (["p3"], 1), (["p4"], 1), (["p2", "p3"], 2), (["p2", "p3", "p4"], 3)],
    rejected=["dilation", "reduction"],
    notes="B1 for each of enlargement, −1/2 and (2, −1). Do not allow dilation or reduction. If more than "
    "one transformation, award 0 marks. Treat extra properties as choice.",
)

S.leaf(
    "18",
    2,
    12,
    "1/2 oe | B1 for sin 60 = √3/2 or tan 30 = 1/√3 oe | Guidance: isw simplification of fraction not "
    "containing surds. B1 for e.g. √3/(2√3) or for (√3/2) × a or for b × 1/√3. Do not pick B1 out of a "
    "table of values.",
    [
        P("1/2 oe", 2, accept=["isw simplification of fraction not containing surds"]),
        P(
            "sin 60 = √3/2 or tan 30 = 1/√3 oe",
            1,
            "B",
            accept=["√3/(2√3)", "(√3/2) × a", "b × 1/√3"],
            condition="Do not pick B1 out of a table of values",
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    notes="2 marks for 1/2 oe (isw simplification of a fraction not containing surds). Otherwise B1 for "
    "sin 60 = √3/2 or tan 30 = 1/√3 oe, e.g. √3/(2√3), (√3/2) × a or b × 1/√3; do not pick B1 out of "
    "a table of values.",
)

S.leaf(
    "19",
    2,
    12,
    "[a =] 5, [b =] −2 | B1 for each",
    [P("[a =] 5, [b =] −2", 2), P("[a =] 5", 1, "B"), P("[b =] −2", 1, "B")],
    rule=best("p1", tot("p2", "p3")),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 2)],
    notes="B1 for each of a = 5 and b = −2.",
)

S.leaf(
    "20",
    4,
    12,
    "4 | B3 for 1/9 and 36 or 3⁻² × 3² × 2² | or B2 for 1/9 or 36 or 3⁻² × 6² or 2² × 3² | "
    "or B1 for 1/3² or 6²",
    [
        P("4", 4),
        P("1/9 and 36 or 3⁻² × 3² × 2²", 3, "B"),
        P("1/9 or 36 or 3⁻² × 6² or 2² × 3²", 2, "B"),
        P("1/3² or 6²", 1, "B"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 3), (["p3"], 2), (["p4"], 1), (["p3", "p4"], 2)],
    notes="4 marks for 4; otherwise the best of B3 for 1/9 and 36 (or 3⁻² × 3² × 2²), B2 for 1/9 or 36 "
    "(or 3⁻² × 6² or 2² × 3²), B1 for 1/3² or 6².",
)

S.leaf("21a", 1, 12, "108", [P("108", 1)])

S.leaf(
    "21b",
    3,
    12,
    "168 | M2 for [2×] (2 × 6 + 2 × 9 + 6 × 9) or M1 for 2 × 6 or 2 × 9 or 6 × 9",
    [P("168", 3), P("[2×] (2 × 6 + 2 × 9 + 6 × 9)", 2, "M"), P("2 × 6 or 2 × 9 or 6 × 9", 1, "M")],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1), (["p2", "p3"], 2)],
    notes="3 marks for 168; otherwise M2 for [2×](2 × 6 + 2 × 9 + 6 × 9) or M1 for one face area "
    "2 × 6 or 2 × 9 or 6 × 9.",
)
# ---------------- page 13 ----------------
S.leaf(
    "21c",
    3,
    13,
    "11 | M2 for 2² + 6² + 9² oe or better or M1 for 2² + 6² or 2² + 9² or 6² + 9² oe or better | "
    "Guidance: M2 for 121 or √121. M1 for 40 or √40 or 85 or √85 or 117 or √117.",
    [
        P("11", 3),
        P("2² + 6² + 9² oe or better", 2, "M", accept=["121", "√121"]),
        P(
            "2² + 6² or 2² + 9² or 6² + 9² oe or better",
            1,
            "M",
            accept=["40", "√40", "85", "√85", "117", "√117"],
        ),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1), (["p2", "p3"], 2)],
    notes="3 marks for 11; otherwise M2 for 2² + 6² + 9² oe or better (121 or √121) or M1 for the sum of "
    "two of the squares oe or better (40, √40, 85, √85, 117, √117).",
)

S.leaf(
    "21d",
    2,
    13,
    "6/11 | FT 6/their (c) | M1 for recognising correct angle | Guidance: Do not isw. May be on diagram. "
    "M1 implied by sin⁻¹(6/their (c)) or sin(6/their (c)).",
    [
        P("6/11", 2),
        P("6/their (c)", 2, condition="FT their (c)"),
        P(
            "recognising correct angle",
            1,
            "M",
            accept=[
                "may be on diagram",
                "implied by sin⁻¹(6/their (c))",
                "implied by sin(6/their (c))",
            ],
        ),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="2 marks for 6/11, or FT 6/their (c); otherwise M1 for recognising the correct angle (may be on "
    "diagram; implied by sin⁻¹(6/their (c)) or sin(6/their (c))). Do not isw.",
)

S.leaf(
    "22",
    3,
    13,
    "7 6 10 | B2 for 2 correct or B1 for 1 correct or M1 for [2], 3.5, 3 and 5 oe seen [FDs] | "
    "Guidance: Allow e.g. 35/10, 45/15 and 25/5 for M1.",
    [
        P("7, 6, 10 (the three missing entries, in this order)", 3),
        P("2 of the 3 entries 7, 6, 10 correct", 2, "B"),
        P("1 of the 3 entries 7, 6, 10 correct", 1, "B"),
        P("[2], 3.5, 3 and 5 oe seen [FDs]", 1, "M", accept=["35/10, 45/15 and 25/5"]),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1), (["p3", "p4"], 1)],
    notes="3 marks for 7, 6, 10; otherwise B2 for 2 correct or B1 for 1 correct or M1 for frequency "
    "densities [2], 3.5, 3 and 5 oe seen (e.g. 35/10, 45/15 and 25/5).",
)

S.leaf(
    "23",
    3,
    13,
    "7.5 oe | M2 for h = ∛(27/64) × 10 oe or 10/h = 4/3 oe | or M1 for ∛(27/64) or ∛(64/27) oe or better "
    "or for (10/h)³ = 64/27 or (h/10)³ = 27/64 | Guidance: [M2] oe e.g. 30/4, h = (3/4) × 10, 10 ÷ 4/3, "
    "10 ÷ ∛(64/27), 10 × ∛(27/64), ∛(1000 × 27/64). e.g. M1 for [L]SF = 3/4 or 0.75 but not just 3/4 or "
    "0.75. e.g. h³ = (27/64) × 10³.",
    [
        P("7.5 oe", 3),
        P(
            "h = ∛(27/64) × 10 oe or 10/h = 4/3 oe",
            2,
            "M",
            accept=[
                "30/4",
                "h = (3/4) × 10",
                "10 ÷ 4/3",
                "10 ÷ ∛(64/27)",
                "10 × ∛(27/64)",
                "∛(1000 × 27/64)",
            ],
        ),
        P(
            "∛(27/64) or ∛(64/27) oe or better, or (10/h)³ = 64/27 or (h/10)³ = 27/64",
            1,
            "M",
            accept=["[L]SF = 3/4 or 0.75 (but not just 3/4 or 0.75)", "h³ = (27/64) × 10³"],
        ),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1), (["p2", "p3"], 2)],
    rejected=["just 3/4 or 0.75 (for M1)"],
    notes="3 marks for 7.5 oe; otherwise M2 for h = ∛(27/64) × 10 oe or 10/h = 4/3 oe, or M1 for "
    "∛(27/64) or ∛(64/27) oe or (10/h)³ = 64/27 or (h/10)³ = 27/64. For M1 a linear scale factor "
    "must be stated as such (e.g. [L]SF = 3/4), not just 3/4 or 0.75.",
)
# ---------------- page 14 ----------------
S.leaf(
    "24a",
    6,
    14,
    "(0, 7) and (4, −25) | B2 for 3x² − 12x or M1 for intention to find derivative soi by 3x² + kx or "
    "kx² − 12x or 3x² − 12x + 7 | M1 for setting their dy/dx = 0 or stating dy/dx = 0 | M1 for correct "
    "method to solve their quadratic, e.g. [3]x(x − 4) oe or (−(−12) ± √((−12)² − 4(3)(0)))/(2(3)) oe | "
    "B1 for (4, −25) or for x = 0 and x = 4 soi | Guidance: isw second derivative. Condone poor notation "
    "for derivative. e.g. B2 for y = 3x² − 12x, similarly for M1. their dy/dx must not be second "
    "derivative. x(3x − 12)",
    [
        P("(0, 7) and (4, −25)", 6),
        P("3x² − 12x", 2, "B", accept=["y = 3x² − 12x", "isw second derivative"]),
        P("intention to find derivative soi by 3x² + kx or kx² − 12x or 3x² − 12x + 7", 1, "M"),
        P(
            "setting their dy/dx = 0 or stating dy/dx = 0",
            1,
            "M",
            condition="their dy/dx must not be second derivative",
        ),
        P(
            "correct method to solve their quadratic, e.g. [3]x(x − 4) oe or "
            "(−(−12) ± √((−12)² − 4(3)(0)))/(2(3)) oe",
            1,
            "M",
            accept=["x(3x − 12)"],
        ),
        P("(4, −25) or x = 0 and x = 4 soi", 1, "B"),
    ],
    rule=best("p1", tot(best("p2", "p3"), "p4", "p5", "p6", cap=5)),
    tests=[
        (["p2"], 2),
        (["p3"], 1),
        (["p2", "p3"], 2),
        (["p2", "p4", "p5", "p6"], 5),
        (["p3", "p4", "p5"], 3),
        (["p6"], 1),
    ],
    notes="6 marks for both (0, 7) and (4, −25). Otherwise add: B2 for 3x² − 12x (or M1 for intention to "
    "differentiate), M1 for setting their dy/dx = 0, M1 for a correct method to solve their "
    "quadratic, B1 for (4, −25) or x = 0 and x = 4; at most 5. Condone poor notation for derivative.",
)
# ---------------- page 15 ----------------
S.leaf(
    "24b",
    3,
    15,
    "A correct sketch with (0, 7) maximum stated and (4, −25) minimum stated [printed sketch: positive cubic "
    "rising to a local maximum, falling to a local minimum, then rising] | B2 for a correct sketch with "
    "(0, 7) maximum stated or (4, −25) minimum stated or for a correct sketch with appropriate points "
    "labelled as maximum and minimum or for a correct sketch with (0, 7) and (4, −25) marked at the maximum "
    "and minimum points | or M1 for reasonable sketch of any cubic | or B1 for a sketch not of cubic shape "
    "with identification of local maximum at (0, 7) and a local minimum at (4, −25) | Guidance: For M1, "
    "cubic may be positive or negative. Cubic should have only two turning points. Ignore position of any "
    "horizontal and / or vertical axes drawn. 0 marks if no sketch drawn.",
    [
        P(
            "A correct sketch (positive cubic shape: rising to a local maximum, falling to a local minimum, then "
            "rising) with (0, 7) maximum stated and (4, −25) minimum stated",
            3,
        ),
        P(
            "a correct sketch with (0, 7) maximum stated or (4, −25) minimum stated, or a correct sketch with "
            "appropriate points labelled as maximum and minimum, or a correct sketch with (0, 7) and (4, −25) "
            "marked at the maximum and minimum points",
            2,
            "B",
        ),
        P("reasonable sketch of any cubic (positive or negative, only two turning points)", 1, "M"),
        P(
            "a sketch not of cubic shape with identification of local maximum at (0, 7) and a local minimum at "
            "(4, −25)",
            1,
            "B",
        ),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1), (["p3", "p4"], 1)],
    notes="Drawn answer. 3 marks for a correct cubic sketch (max then min) with (0, 7) stated as maximum and "
    "(4, −25) as minimum; otherwise B2, M1 or B1 as printed. Ignore position of any axes drawn. "
    "0 marks if no sketch drawn.",
)

S.leaf("25a_i", 1, 15, "5n − m", [P("5n − m", 1)])

S.leaf(
    "25a_ii",
    3,
    15,
    "2n − (1/5)m or (1/5)(10n − m) | M2 for (1/5)m + (2/5) their (5n − m) oe | or M1 for a correct route | "
    "or for vector BQ = (2/5) their (5n − m) | or for vector CQ = −(3/5) their (5n − m) | Guidance: "
    "−(4/5)m + 5n − (3/5) their (5n − m); e.g. PB + BQ; Condone a mix of notation; or QC or QB correct "
    "for M1.",
    [
        P("2n − (1/5)m or (1/5)(10n − m)", 3),
        P(
            "(1/5)m + (2/5) their (5n − m) oe",
            2,
            "M",
            accept=["−(4/5)m + 5n − (3/5) their (5n − m)"],
        ),
        P("a correct route, e.g. PB + BQ", 1, "M", accept=["a mix of notation"]),
        P("vector BQ = (2/5) their (5n − m)", 1, "M", accept=["vector QB correct"]),
        P("vector CQ = −(3/5) their (5n − m)", 1, "M", accept=["vector QC correct"]),
    ],
    rule=best("p1", "p2", "p3", "p4", "p5"),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1), (["p5"], 1), (["p3", "p4", "p5"], 1)],
    notes="3 marks for 2n − (1/5)m or (1/5)(10n − m); otherwise M2 for (1/5)m + (2/5) their (5n − m) oe "
    "(e.g. −(4/5)m + 5n − (3/5) their (5n − m)), or M1 for a correct route (e.g. PB + BQ) or a "
    "correct vector BQ or QB or CQ or QC. Condone a mix of notation.",
)
# ---------------- page 16 ----------------
S.leaf(
    "25b",
    3,
    16,
    "[B1] vector QD = 6n − (3/5)m oe or vector PD = 8n − (4/5)m oe | Guidance: Allow unsimplified. "
    "[B1] For showing any two of vectors QD, PD and PQ share a common factor, e.g. QD = 3(2n − (1/5)m) or "
    "PD = 4(2n − (1/5)m) | Guidance: Other pairs with common factors are acceptable e.g. PQ = 2n − (1/5)m "
    "and QD = 3(2n − (1/5)m); PD = (4/5)(10n − m) and PQ = (1/5)(10n − m). If factorisation not shown, "
    "allow correct vectors in terms of m and n followed by a correct relationship, e.g. QD = (3/4)PD, "
    "4QD = 3PD, QD : PD = 3 : 4, QD/PD = 3/4; PQ = (1/4)PD, 4PQ = PD, PQ : PD = 1 : 4, PQ/PD = 1/4; "
    "QD = 3PQ, (1/3)QD = PQ, QD : PQ = 3 : 1, QD/PQ = 3. "
    "[B1] A correct conclusion, e.g. QD is a multiple of/is parallel to PQ and they have a common point Q, "
    "so they are collinear oe | Guidance: e.g. with common point P if PQ and PD used, or with common point "
    "D if QD and PD used. Allow without vector arrows for all B1 marks in 25(b).",
    [
        P(
            "vector QD = 6n − (3/5)m oe or vector PD = 8n − (4/5)m oe",
            1,
            "B",
            accept=["unsimplified"],
        ),
        P(
            "showing any two of vectors QD, PD and PQ share a common factor, e.g. QD = 3(2n − (1/5)m) or "
            "PD = 4(2n − (1/5)m)",
            1,
            "B",
            accept=[
                "other pairs with common factors, e.g. PQ = 2n − (1/5)m and QD = 3(2n − (1/5)m)",
                "PD = (4/5)(10n − m) and PQ = (1/5)(10n − m)",
                "correct vectors in m and n followed by a correct relationship, e.g. QD = (3/4)PD, "
                "4QD = 3PD, QD : PD = 3 : 4, QD/PD = 3/4",
                "PQ = (1/4)PD, 4PQ = PD, PQ : PD = 1 : 4, PQ/PD = 1/4",
                "QD = 3PQ, (1/3)QD = PQ, QD : PQ = 3 : 1, QD/PQ = 3",
            ],
        ),
        P(
            "a correct conclusion, e.g. QD is a multiple of/is parallel to PQ and they have a common point Q, "
            "so they are collinear oe",
            1,
            "B",
            accept=["common point P if PQ and PD used", "common point D if QD and PD used"],
        ),
    ],
    rule=tot("p1", "p2", "p3"),
    tests=[(["p1"], 1), (["p2"], 1), (["p3"], 1), (["p1", "p2"], 2), (["p2", "p3"], 2)],
    notes="Show-that: one B1 for each printed row (QD or PD correct; two of QD, PD, PQ shown to share a "
    "common factor; correct collinearity conclusion with a common point). Allow without vector "
    "arrows for all B1 marks in 25(b).",
    selector={"marks": 2},
)
# ---------------- page 17 ----------------
S.leaf(
    "26a",
    3,
    17,
    "11 − 7√2 cao | B2 for 11 + 3√2 − 5√8 | OR | M1 for 15 + 3√2 − 5√8 − √(2 × 8) oe with at least three "
    "terms correct. | M1 for √8 = 2√2 soi | Guidance: 11 or −7√2 each count as two terms correct. "
    "e.g. 5√8 = 10√2",
    [
        P("11 − 7√2 cao", 3),
        P("11 + 3√2 − 5√8", 2, "B"),
        P(
            "15 + 3√2 − 5√8 − √(2 × 8) oe with at least three terms correct",
            1,
            "M",
            accept=["11 or −7√2 each count as two terms correct"],
        ),
        P("√8 = 2√2 soi", 1, "M", accept=["e.g. 5√8 = 10√2"]),
    ],
    rule=best("p1", "p2", tot("p3", "p4")),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1), (["p3", "p4"], 2), (["p2", "p3", "p4"], 2)],
    notes="3 marks for 11 − 7√2 cao; otherwise B2 for 11 + 3√2 − 5√8, OR M1 for the expansion "
    "15 + 3√2 − 5√8 − √(2 × 8) with at least three terms correct plus M1 for √8 = 2√2 soi.",
)

S.leaf(
    "26b",
    4,
    17,
    "[k =] 1.9 oe | B3 for 19/(2√5) oe or M3 for 7√5/10 + 12√5/10 oe rational common denominator | OR | "
    "B1 for √(49/20) or better | M1 for 7/(2√5) and 12/(2√5) oe common denominator (not rational) or "
    "7√5/10 and 6√5/5 oe rational denominator | Guidance: B3 for answer 1.9√5. or better for M3, e.g. "
    "7/2 + 6 = 5k. Note: the root symbol should extend below the fraction line. or better for B1 e.g. "
    "7/(2√5), 7/√20. oe e.g. 7/√20 and 12/√20, 7 + 12 = (k√5)(2√5). oe e.g. 7√5/10 and 6√20/10.",
    [
        P("[k =] 1.9 oe", 4),
        P("19/(2√5) oe", 3, "B", accept=["answer 1.9√5"]),
        P(
            "7√5/10 + 12√5/10 oe rational common denominator",
            3,
            "M",
            accept=["a better form, e.g. 7/2 + 6 = 5k"],
        ),
        P(
            "√(49/20) or better (the root covers the whole fraction)",
            1,
            "B",
            accept=["7/(2√5)", "7/√20"],
        ),
        P(
            "7/(2√5) and 12/(2√5) oe common denominator (not rational) or 7√5/10 and 6√5/5 oe rational "
            "denominator",
            1,
            "M",
            accept=["7/√20 and 12/√20", "7 + 12 = (k√5)(2√5)", "7√5/10 and 6√20/10"],
        ),
    ],
    rule=best("p1", "p2", "p3", tot("p4", "p5")),
    tests=[
        (["p2"], 3),
        (["p3"], 3),
        (["p4"], 1),
        (["p5"], 1),
        (["p4", "p5"], 2),
        (["p2", "p4", "p5"], 3),
    ],
    notes="4 marks for k = 1.9 oe; otherwise B3 for 19/(2√5) oe (or answer 1.9√5) or M3 for the sum over a "
    "rational common denominator, OR B1 for √(49/20) or better plus M1 for both fractions over a "
    "common denominator.",
)

S.write()
