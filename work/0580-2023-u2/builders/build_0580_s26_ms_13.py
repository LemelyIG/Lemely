# ruff: noqa
# mypy: ignore-errors
# Overlay builder for this unit; strings are verbatim mark-scheme text.
"""Hand overlay for 0580_s26_ms_13 (IGCSE 0580 Paper 1 Core, May/June 2026, 80 marks)."""

from ovhelp import Stem, P, best, tot

S = Stem("0580_s26_ms_13")

# ---- page 8 ----
S.leaf(
    "1", 1, 8, "4 999 500 | Guidance: Ignore commas.", [P("4 999 500", 1)], notes="Ignore commas."
)

S.leaf(
    "2",
    1,
    8,
    "Seven hundred [and] seven thousand [and] seven hundred",
    [P("Seven hundred [and] seven thousand [and] seven hundred", 1)],
)

S.leaf(
    "3a",
    1,
    8,
    "Chord | Guidance: Accept poor spelling.",
    [P("Chord", 1)],
    notes="Accept poor spelling.",
    create=True,
    parent="3",
)

S.leaf(
    "3b",
    1,
    8,
    "Sector | Guidance: Accept poor spelling. Do not accept sector angle.",
    [P("Sector", 1)],
    notes="Accept poor spelling. Do not accept sector angle.",
    rejected=["sector angle"],
    create=True,
    parent="3",
)

S.leaf(
    "4",
    2,
    8,
    "350 | M1 for 140 + 30 × 7 or B1 for 210",
    [P("350", 2), P("140 + 30 × 7", 1, "M"), P("210", 1, "B")],
    rule=best("p1", "p2", "p3"),
    notes="2 marks for 350; otherwise M1 for the method or B1 for 210 (not both).",
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 1)],
)

S.leaf(
    "5a",
    2,
    8,
    "27 | M1 for 75/(6 + 10 + 9) × k, where k = 1, 6, 10 or 9 | Guidance: M1 implied by 3, 18, 30.",
    [
        P("27", 2),
        P("75/(6 + 10 + 9) × k, where k = 1, 6, 10 or 9", 1, "M", accept=["3", "18", "30"]),
    ],
    rule=best("p1", "p2"),
    notes="2 marks for 27, otherwise M1 for the method. M1 implied by 3, 18, 30.",
    tests=[(["p2"], 1)],
)

S.leaf(
    "5b",
    1,
    8,
    "13 57 | Guidance: Accept 1.57 pm, 13 57h[ours]. Do not accept 13h 57min, 13°57°, 13 57 pm or 1.57.",
    [P("13 57", 1, accept=["1.57 pm", "13 57h[ours]"])],
    notes="Accept 1.57 pm, 13 57h[ours]. Do not accept 13h 57min, 13°57°, 13 57 pm or 1.57.",
    rejected=["13h 57min", "13°57°", "13 57 pm", "1.57"],
)

S.leaf(
    "6",
    3,
    8,
    "20 | M2 for (2 × 420)/3 ÷ 14 oe or M1 for [2 ×] 420/3 oe or for 420/14 oe | Guidance: M1 implied by 140 or 280 or 30.",
    [
        P("20", 3),
        P("(2 × 420)/3 ÷ 14 oe", 2, "M"),
        P("[2 ×] 420/3 oe", 1, "M", accept=["140", "280"]),
        P("420/14 oe", 1, "M", accept=["30"]),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    notes="3 marks for 20; otherwise M2 for the full method, or M1 for one of the two first steps (levels, not added). M1 implied by 140 or 280 or 30.",
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1), (["p3", "p4"], 1)],
)

S.leaf(
    "7a",
    2,
    8,
    "5 | M1 for (1 + 10 + 8 + (−3) + (−2) + 10 + 7 + 9)/8 oe | Guidance: For M1, 40/8, condone 1 error/omission in numerator.",
    [P("5", 2), P("(1 + 10 + 8 + (−3) + (−2) + 10 + 7 + 9)/8 oe", 1, "M", accept=["40/8"])],
    rule=best("p1", "p2"),
    notes="2 marks for 5, otherwise M1 for the method. For M1, 40/8; condone 1 error/omission in the numerator.",
    tests=[(["p2"], 1)],
)

S.leaf(
    "7b",
    2,
    8,
    "7.5 or 7½ cao | M1 for −3, −2, 1, 7, 8 or 7, 8, 9, 10, 10 or 7 and 8 identified | Guidance: Answer 15/2 scores M1 only.",
    [P("7.5 or 7½ cao", 2), P("−3, −2, 1, 7, 8 or 7, 8, 9, 10, 10 or 7 and 8 identified", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 marks for 7.5 or 7½ (cao), otherwise M1. Answer 15/2 scores M1 only.",
    rejected=["15/2 (scores M1 only)"],
    tests=[(["p2"], 1)],
)

# ---- page 9 ----
S.leaf(
    "7c",
    2,
    9,
    "−8 15 | B1 for each or for [range =] 13 or [new range =] 18",
    [
        P("−8 and 15", 2),
        P("−8", 1, "B"),
        P("15", 1, "B"),
        P("[range =] 13 or [new range =] 18", 1, "B"),
    ],
    rule=best("p1", tot("p2", "p3"), "p4"),
    notes="B1 for each of −8 and 15; if neither value is scored this way, B1 for range 13 or new range 18 instead.",
    create=True,
    parent="7",
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 2), (["p4"], 1), (["p2", "p4"], 1)],
)

S.leaf(
    "8a",
    1,
    9,
    "80 | Guidance: Allow 78 to 82.",
    [P("80", 1, accept=["78 to 82"])],
    notes="Allow 78 to 82.",
)

S.leaf(
    "8b",
    2,
    9,
    "7/18 | M1 for 140/360 oe",
    [P("7/18", 2), P("140/360 oe", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 marks for 7/18, otherwise M1 for 140/360 oe.",
    tests=[(["p2"], 1)],
)

S.leaf(
    "8c",
    2,
    9,
    "24 | M1 for 10° for 8 children soi | Guidance: E.g. 8 × 3, 30 ÷ 1.25, 0.8 × 20 + 8",
    [P("24", 2), P("10° for 8 children soi", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 marks for 24, otherwise M1 for 10° for 8 children soi. Guidance examples: 8 × 3, 30 ÷ 1.25, 0.8 × 20 + 8.",
    tests=[(["p2"], 1)],
)

S.leaf(
    "9a",
    2,
    9,
    "Angle between tangent and radius = 90; Angles in a triangle add to 180 | B1 for each | Guidance: Accept Angle [between] tangent [and] radius [=] 90. Allow diameter for radius. Tangent and radius are perpendicular. Accept Angles [in a] triangle add to 180. Allow sum for add or are 180.",
    [
        P("Angle between tangent and radius = 90 and Angles in a triangle add to 180", 2),
        P(
            "Angle between tangent and radius = 90",
            1,
            "B",
            accept=[
                "Angle [between] tangent [and] radius [=] 90",
                "diameter for radius",
                "Tangent and radius are perpendicular",
            ],
        ),
        P(
            "Angles in a triangle add to 180",
            1,
            "B",
            accept=["Angles [in a] triangle add to 180", "sum for add", "are 180"],
        ),
    ],
    rule=best("p1", tot("p2", "p3")),
    notes="B1 for each reason. Accept Angle [between] tangent [and] radius [=] 90; allow diameter for radius; tangent and radius are perpendicular. Accept Angles [in a] triangle add to 180; allow sum for add or are 180.",
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 2)],
)

S.leaf("9b", 1, 9, "35", [P("35", 1)])

S.leaf(
    "9c",
    2,
    9,
    "110 | M1 for 180 − 2 × their (b) | Guidance: their (b) < 90",
    [P("110", 2), P("180 − 2 × their (b)", 1, "M", condition="their (b) < 90")],
    rule=best("p1", "p2"),
    notes="2 marks for 110, otherwise M1 for 180 − 2 × their (b), with their (b) < 90.",
    tests=[(["p2"], 1)],
)

S.leaf(
    "10",
    2,
    9,
    "23 | M1 for 2 × 5 + √169 or B1 for 10 or 13",
    [P("23", 2), P("2 × 5 + √169", 1, "M"), P("10 or 13", 1, "B")],
    rule=best("p1", "p2", "p3"),
    notes="2 marks for 23; otherwise M1 for the method or B1 for 10 or 13 (not both).",
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 1)],
)

S.leaf(
    "11a",
    3,
    9,
    "6/35 nfww | B2 for 29/35 oe or M1 for 14k/35k + 15k/35k oe or 1 − (2/5 + 3/7) oe | Guidance: Allow e.g. (2 × 7)/(5 × 7) + (3 × 5)/(7 × 5) for M1.",
    [
        P("6/35 nfww", 3),
        P("29/35 oe", 2, "B"),
        P(
            "14k/35k + 15k/35k oe or 1 − (2/5 + 3/7) oe",
            1,
            "M",
            accept=["(2 × 7)/(5 × 7) + (3 × 5)/(7 × 5)"],
        ),
    ],
    rule=best("p1", "p2", "p3"),
    notes="3 marks for 6/35 nfww; otherwise B2 for 29/35 oe or M1 for the method (levels). Allow e.g. (2 × 7)/(5 × 7) + (3 × 5)/(7 × 5) for M1.",
    tests=[(["p2"], 2), (["p3"], 1), (["p2", "p3"], 2)],
)

S.leaf(
    "11b",
    2,
    9,
    "28 | M1 for 12[×7]/3 oe | Guidance: or equivalent fraction for M1",
    [P("28", 2), P("12[×7]/3 oe", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 marks for 28, otherwise M1 for 12[×7]/3 oe, or an equivalent fraction for M1.",
    tests=[(["p2"], 1)],
)

# ---- page 10 ----
S.leaf(
    "12",
    2,
    10,
    "5c(1 − 3cd) final answer | B1 for 5(c − 3c²d) or c(5 − 15cd) or 5c(1 − 3cd) seen and spoilt | Guidance: Accept final bracket missing.",
    [
        P("5c(1 − 3cd) final answer", 2),
        P("5(c − 3c²d) or c(5 − 15cd) or 5c(1 − 3cd) seen and spoilt", 1, "B"),
    ],
    rule=best("p1", "p2"),
    notes="2 marks for 5c(1 − 3cd) as the final answer, otherwise B1 for a partial factorisation or the correct answer seen and spoilt. Accept final bracket missing.",
    tests=[(["p2"], 1)],
)

S.leaf(
    "13a",
    2,
    10,
    "−4, 1, 4 | B1 for 1 correct",
    [P("−4, 1, 4", 2), P("1 of the values −4, 1, 4 correct", 1, "B")],
    rule=best("p1", "p2"),
    notes="Table of y = 6x − x² − 4 at x = 0, 1, 2. 2 marks for all three correct, B1 for 1 correct.",
    tests=[(["p2"], 1)],
)

S.leaf(
    "13b",
    4,
    10,
    "Correct curve | B3FT for 6 points plotted or B2FT for 4 points plotted or B1FT for 2 points plotted | Guidance: Tolerance ± ½ small square radially. Allow curve to imply plots if no plots seen. Curve within ½ small square radially of where the correct points lie. Correct curve must be continuous, parabolic in shape and close to symmetrical. Curve must not be vertical at x = 0 and x = 6 for more than 5 small squares.",
    [
        P("Correct curve", 4),
        P("6 points plotted", 3, "B", condition="FT their table"),
        P("4 points plotted", 2, "B", condition="FT their table"),
        P("2 points plotted", 1, "B", condition="FT their table"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    notes="Drawn answer: the curve y = 6x − x² − 4 for 0 ≤ x ≤ 6 through (0, −4), (1, 1), (2, 4), (3, 5), (4, 4), (5, 1), (6, −4) (points from the question's table and 13(a)). 4 marks for the correct curve; otherwise B3FT/B2FT/B1FT for 6/4/2 points plotted (levels). Tolerance ± ½ small square radially; allow curve to imply plots if no plots seen; curve within ½ small square radially of where the correct points lie; correct curve must be continuous, parabolic in shape and close to symmetrical; curve must not be vertical at x = 0 and x = 6 for more than 5 small squares.",
    tests=[(["p2"], 3), (["p3"], 2), (["p4"], 1), (["p2", "p3"], 3)],
)

S.leaf(
    "13c",
    1,
    10,
    "Line y = 3 drawn | Guidance: Line from x = 0 to x = 6.",
    [P("Line y = 3 drawn", 1)],
    notes="Drawn answer: horizontal ruled line y = 3 from x = 0 to x = 6.",
)

S.leaf(
    "13d",
    2,
    10,
    "1.5 to 1.7 , 4.3 to 4.5 | B1FT for each | Guidance: FT their curve tolerance ± 0.1. If more than 2 intersections then all must be correct for 2 marks or B1FT for any one correct.",
    [
        P("1.5 to 1.7 , 4.3 to 4.5", 2),
        P("1.5 to 1.7", 1, "B", condition="FT their curve, tolerance ± 0.1"),
        P("4.3 to 4.5", 1, "B", condition="FT their curve, tolerance ± 0.1"),
    ],
    rule=best("p1", tot("p2", "p3")),
    notes="B1FT for each value; FT their curve tolerance ± 0.1. If more than 2 intersections then all must be correct for 2 marks or B1FT for any one correct.",
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 2)],
)

S.leaf(
    "14a",
    3,
    10,
    "Correct net of triangular prism | B2 for 2 correct extra faces in correct places or B1 for 1 correct extra face in correct place | Guidance: Condone good freehand. Maximum of 5 faces for B2 or B1. Maximum 1 mark if missing internal lines.",
    [
        P("Correct net of triangular prism", 3),
        P("2 correct extra faces in correct places", 2, "B"),
        P("1 correct extra face in correct place", 1, "B"),
    ],
    rule=best("p1", "p2", "p3"),
    notes="Drawn answer: the scheme prints no picture of the net. From the question: the prism has a 4 cm by 4 cm face (already drawn), a 3 cm by 4 cm rectangle, a 5 cm by 4 cm rectangle and two right-angled triangles with sides 3, 4, 5 cm. 3 marks for a correct net; otherwise B2/B1 for 2/1 correct extra faces in correct places (levels). Condone good freehand. Maximum of 5 faces for B2 or B1. Maximum 1 mark if missing internal lines.",
    tests=[(["p2"], 2), (["p3"], 1)],
)

S.leaf(
    "14b",
    2,
    10,
    "24 | or M1 for (3 × 4)/2 × 4 oe",
    [P("24", 2), P("(3 × 4)/2 × 4 oe", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 marks for 24, otherwise M1 for (3 × 4)/2 × 4 oe. (The printed partial mark row starts with 'or'.)",
    tests=[(["p2"], 1)],
)

# ---- page 11 ----
S.leaf(
    "15a",
    2,
    11,
    "24 | M1 for (25 − 19)/25 [× 100] oe or [100 −] 19/25 × 100 oe or (1 − 19/25) [× 100] oe | Guidance: M1 implied by 0.24 oe or 76.",
    [
        P("24", 2),
        P("(25 − 19)/25 [× 100] oe", 1, "M", accept=["0.24 oe"]),
        P("[100 −] 19/25 × 100 oe", 1, "M", accept=["76"]),
        P("(1 − 19/25) [× 100] oe", 1, "M"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    notes="2 marks for 24, otherwise M1 for any one of the three methods. M1 implied by 0.24 oe or 76.",
    tests=[(["p2"], 1), (["p3"], 1), (["p4"], 1), (["p2", "p3"], 1)],
)

S.leaf(
    "15b",
    2,
    11,
    "16.5[0] | M1 for 15 × (1 + 10/100) oe or B1 for 1.5[0]",
    [P("16.5[0]", 2), P("15 × (1 + 10/100) oe", 1, "M"), P("1.5[0]", 1, "B")],
    rule=best("p1", "p2", "p3"),
    notes="2 marks for 16.5[0]; otherwise M1 for the method or B1 for 1.5[0] (not both).",
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 1)],
)

S.leaf(
    "16",
    2,
    11,
    "6 | M1 for πr² = 36π or better",
    [P("6", 2), P("πr² = 36π or better", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 marks for 6, otherwise M1 for πr² = 36π or better.",
    tests=[(["p2"], 1)],
)

S.leaf(
    "17",
    1,
    11,
    "0.85[0] oe | Guidance: Accept .85",
    [P("0.85[0] oe", 1, accept=[".85"])],
    notes="Accept .85",
)

S.leaf("18a", 1, 11, "3", [P("3", 1)])

S.leaf(
    "18b",
    2,
    11,
    "0.2 cao | M1 for 1/5",
    [P("0.2 cao", 2), P("1/5", 1, "M")],
    rule=best("p1", "p2"),
    notes="2 marks for 0.2 (cao), otherwise M1 for 1/5.",
    tests=[(["p2"], 1)],
)

S.leaf(
    "19a",
    2,
    11,
    "2² × 3 × 7 or 2 × 2 × 3 × 7 | B1 for 2, 2, 3, 7 or M1 for correct factor tree/diagram/list/table | Guidance: Allow B1 or M1 for inclusion of 1 with correct factors.",
    [
        P("2² × 3 × 7 or 2 × 2 × 3 × 7", 2),
        P("2, 2, 3, 7", 1, "B"),
        P("correct factor tree/diagram/list/table", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    notes="2 marks for the product of primes; otherwise B1 for 2, 2, 3, 7 or M1 for a correct factor tree/diagram/list/table (not both). Allow B1 or M1 for inclusion of 1 with correct factors.",
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 1)],
)

S.leaf("19b", 1, 11, "5", [P("5", 1)])

S.leaf(
    "19c",
    1,
    11,
    "2⁵ × 3 × 7 | Guidance: Accept e.g. 2 × 2 × 2³ × 3 × 7 but must be prime numbers.",
    [P("2⁵ × 3 × 7", 1, accept=["2 × 2 × 2³ × 3 × 7"])],
    notes="Accept e.g. 2 × 2 × 2³ × 3 × 7 but must be prime numbers.",
)

S.leaf(
    "20a",
    2,
    11,
    "Translation, vector (2 over −7) | B1 for each | Guidance: In parts (a) and (b): More than one transformation scores 0. Treat extra properties as choice. Accept 2 right, 7 down.",
    [
        P("Translation (2 over −7) [column vector]", 2),
        P("Translation", 1, "B"),
        P("(2 over −7) [column vector]", 1, "B", accept=["2 right, 7 down"]),
    ],
    rule=best("p1", tot("p2", "p3")),
    notes="B1 for Translation, B1 for the column vector with top 2 and bottom −7. Accept 2 right, 7 down. More than one transformation scores 0. Treat extra properties as choice.",
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 2)],
)

# ---- page 12 ----
S.leaf(
    "20b",
    3,
    12,
    "Enlargement, (sf) 1/2 oe, (centre) (0, 0) oe | B1 for each | Guidance: Note: if centre is described as a vector with word or bracket notation, do not treat as additional transformation. Accept × 1/2, times 1/2, 1/2 times smaller. Accept origin, O, 0,0, position vector (0 over 0).",
    [
        P("Enlargement, (sf) 1/2 oe, (centre) (0, 0) oe", 3),
        P("Enlargement", 1, "B"),
        P("(sf) 1/2 oe", 1, "B", accept=["× 1/2", "times 1/2", "1/2 times smaller"]),
        P(
            "(centre) (0, 0) oe",
            1,
            "B",
            accept=["origin", "O", "0,0", "position vector (0 over 0)"],
        ),
    ],
    rule=best("p1", tot("p2", "p3", "p4")),
    notes="B1 for each of Enlargement, scale factor 1/2, centre (0, 0). If the centre is described as a vector with word or bracket notation, do not treat as an additional transformation. More than one transformation scores 0. Treat extra properties as choice.",
    tests=[(["p2"], 1), (["p3"], 1), (["p4"], 1), (["p2", "p3"], 2), (["p2", "p3", "p4"], 3)],
)

S.leaf(
    "20c",
    2,
    12,
    "Triangle plotted at (−4, −2), (−2, −2), (−3, −6) | B1 for correct orientation wrong centre | Guidance: Allow freehand lines if clear intention.",
    [
        P("Triangle plotted at (−4, −2), (−2, −2), (−3, −6)", 2),
        P("correct orientation wrong centre", 1, "B"),
    ],
    rule=best("p1", "p2"),
    notes="Drawn answer: image of A after rotation 180° about (0, 0), vertices (−4, −2), (−2, −2), (−3, −6). B1 for a triangle in the correct orientation but wrong centre. Allow freehand lines if clear intention.",
    tests=[(["p2"], 1)],
)

S.leaf(
    "21",
    2,
    12,
    "(300 × 0.5)/10 M1; 15 A1 | If 0 scored, SC1 for 2 correct roundings or for all correct but with any trailing zeros | Guidance: Do not accept 15/1.",
    [
        P("(300 × 0.5)/10", 1, "M"),
        P("15", 1, "A"),
        P(
            "2 correct roundings or all correct but with any trailing zeros",
            1,
            "SC",
            condition="If 0 scored",
        ),
    ],
    rule=best(tot("p1", "p2"), "p3"),
    notes="Scored as the printed rows: M1 for (300 × 0.5)/10 and A1 for 15. If 0 scored, SC1 for 2 correct roundings or for all correct but with any trailing zeros. Do not accept 15/1.",
    rejected=["15/1"],
    tests=[(["p1"], 1), (["p3"], 1), (["p1", "p3"], 1)],
)

S.leaf(
    "22",
    3,
    12,
    "6(x − 1) = 5x + 8 or 6x − 6 = 5x + 8 B1; 14 final answer B2 | M1 for 6x − 5x = 6 + 8",
    [
        P("6(x − 1) = 5x + 8 or 6x − 6 = 5x + 8", 1, "B"),
        P("14 final answer", 2, "B"),
        P("6x − 5x = 6 + 8", 1, "M"),
    ],
    rule=tot("p1", best("p2", "p3")),
    notes="Scored as the printed rows: B1 for the equation, plus B2 for 14 as the final answer or M1 for 6x − 5x = 6 + 8.",
    tests=[(["p1"], 1), (["p2"], 2), (["p3"], 1), (["p1", "p3"], 2), (["p2", "p3"], 2)],
)

S.leaf(
    "23",
    3,
    12,
    "[x =] −3.5 or −3½ or −7/2, [y =] 2.5 or 2½ or 5/2 | M1 for correctly eliminating one variable; A1 for [x =] −3.5 or −3½ or −7/2; A1 for [y =] 2.5 or 2½ or 5/2; If A0 scored, SC1 for 2 values satisfying one of the original equations | Guidance: Allow one arithmetic error. A sign error is not an arithmetic error. M1 for e.g. 14ky = 35k or 14kx = −49k. Substitution method: M1 for one equation in one variable e.g. 4(9 − 5y) + 6y = 1. SC1 for 2 values that substitute to give x + 5y = 9.00, 4x + 6y = 1.00",
    [
        P("[x =] −3.5 or −3½ or −7/2, [y =] 2.5 or 2½ or 5/2", 3),
        P(
            "correctly eliminating one variable",
            1,
            "M",
            accept=[
                "14ky = 35k",
                "14kx = −49k",
                "one equation in one variable e.g. 4(9 − 5y) + 6y = 1",
            ],
        ),
        P("[x =] −3.5 or −3½ or −7/2", 1, "A"),
        P("[y =] 2.5 or 2½ or 5/2", 1, "A"),
        P("2 values satisfying one of the original equations", 1, "SC", condition="If A0 scored"),
    ],
    rule=best("p1", tot("p2", best(tot("p3", "p4"), "p5"))),
    notes="M1 for correctly eliminating one variable (allow one arithmetic error; a sign error is not an arithmetic error; e.g. 14ky = 35k or 14kx = −49k; substitution method: one equation in one variable, e.g. 4(9 − 5y) + 6y = 1), A1 for x, A1 for y. If A0 scored, SC1 for 2 values that substitute to give x + 5y = 9.00 or 4x + 6y = 1.00.",
    tests=[(["p2"], 1), (["p2", "p3"], 2), (["p2", "p4"], 2), (["p5"], 1), (["p2", "p5"], 2)],
)

S.write()

# ---- Q3 parent: the det tree has no node "3" (det leaf 2 swallowed 3(a) and 3(b)), and assemble can
# only insert a created leaf under a parent that exists. So 3a and 3b go in as the parts of one created
# node "3" (no answer points of its own, marks 0 like every det parent node).
import json as _json
from ovhelp import OUT as _OUT

_p = _OUT / "0580_s26_ms_13.json"
_doc = _json.loads(_p.read_text())
_kids = [e for e in _doc["entries"] if e["question_id"] in ("3a", "3b")]
assert len(_kids) == 2 and all(e["base_leaf_sha256"] is None for e in _kids)
_parts = []
for e in _kids:
    leaf = {"id": e["question_id"], "parent_id": "3", "marks": e["leaf_marks"], "type": "recall"}
    leaf.update(e["replace"])
    _parts.append(leaf)
_node = {
    "question_id": "3",
    "class": "hand-rewrite",
    "mode": "replace_leaf",
    "base_source": None,
    "base_leaf_sha256": None,
    "base_state": "det parent missing: det leaf 2 swallowed 3(a) and 3(b)",
    "parent_id": None,
    "leaf_marks": 0,
    "pdf_page": _kids[0]["pdf_page"],
    "printed_text": " || ".join(f"3({e['question_id'][1]}) " + e["printed_text"] for e in _kids),
    "replace": {"answer_points": [], "parts": _parts, "scoring_rule": None},
    "doubts": [],
    "status": "ok",
    "tests": [],
}
_i = _doc["entries"].index(_kids[0])
_doc["entries"] = [e for e in _doc["entries"] if e not in _kids]
_doc["entries"].insert(_i, _node)
_p.write_text(_json.dumps(_doc, indent=1, ensure_ascii=False) + "\n")
import sys as _sys

_sys.path.insert(0, "/tmp/w0580b")
from lemely.core.loose_schemas import Question as _Q

_m = _Q.model_validate(
    {"id": "3", "parent_id": None, "marks": 0, "type": "recall", **_node["replace"]}
)
print("  Q3 parent node created with parts", [p.id for p in _m.parts], [p.marks for p in _m.parts])
