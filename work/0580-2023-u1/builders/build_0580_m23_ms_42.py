# ruff: noqa
# mypy: ignore-errors
# Overlay builder for this unit; strings are verbatim mark-scheme text.
"""Hand overlay for 0580_m23_ms_42 (Feb/Mar 2023 paper 42), every leaf from the printed pages."""

from ovhelp import P, Stem, best, tot

S = Stem("0580_m23_ms_42")
L = S.leaf

L(
    "1a_i",
    1,
    5,
    "750/(8+7) × 8 [= 400] | M1",
    [P("750/(8 + 7) × 8 [= 400]", 1, "M")],
    notes="Show that: 1 method mark for the printed working.",
)
L("1a_ii_a", 1, 5, "37.5 | 1", [P("37.5", 1)])
L(
    "1a_ii_b",
    3,
    5,
    "275 | 3 | M2 for 250 + (250×2×5)/100 oe or M1 for (250×2×5)/100 oe",
    [P("275", 3), P("250 + (250 × 2 × 5)/100 oe", 2, "M"), P("(250 × 2 × 5)/100 oe", 1, "M")],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1), (["p2", "p3"], 2)],
    notes="Answer 275 scores 3; otherwise M2 or M1 (not both).",
)
L(
    "1a_iii",
    3,
    5,
    "407[.00] cao nfww | 3 | B2 for 406.5 to 406.7 or M1 for 350 × (1 + 0.25/100)^60 oe isw; If 0 scored SC1 for answer 354 or answer 406",
    [
        P("407[.00] cao nfww", 3),
        P("406.5 to 406.7", 2, "B"),
        P("350 × (1 + 0.25/100)⁶⁰ oe isw", 1, "M"),
        P("answer 354 or answer 406", 1, "SC", condition="If 0 scored"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1), (["p2", "p3"], 2)],
    notes="B2 or M1 (not both); SC1 only if 0 scored otherwise.",
)
L(
    "1b",
    2,
    5,
    "24 | 2 | M1 for [C : D =] 6 : 10 oe and [C : E =] 6 : 9 oe or for 6/(6+10+9) [×100] oe",
    [
        P("24", 2),
        P("[C : D =] 6 : 10 oe and [C : E =] 6 : 9 oe, or 6/(6 + 10 + 9) [× 100] oe", 1, "M"),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)
L(
    "1c",
    3,
    6,
    "56 000 nfww | 3 | M2 for 60564 ÷ (1+3/100) ÷ (1+5/100) oe or M1 for [x×](1+3/100)×(1+5/100) or for 60564 ÷ (1+3/100) oe or 60564 ÷ (1+5/100); If 0 scored, SC1 for answer 65499 to 65500",
    [
        P("56 000 nfww", 3),
        P("60564 ÷ (1 + 3/100) ÷ (1 + 5/100) oe", 2, "M"),
        P(
            "[x ×] (1 + 3/100) × (1 + 5/100), or 60564 ÷ (1 + 3/100) oe, or 60564 ÷ (1 + 5/100)",
            1,
            "M",
        ),
        P("answer 65499 to 65500", 1, "SC", condition="If 0 scored"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1)],
)
L(
    "1d",
    3,
    6,
    "2.5[0] or 2.499... | 3 | M2 for 8th root of (609.20/500) oe or M1 for 500 × (...)^8 = 609.2[0] oe",
    [
        P("2.5[0] or 2.499...", 3),
        P("⁸√(609.20/500) oe", 2, "M"),
        P("500 × (...)⁸ = 609.2[0] oe", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
)
L("2a_i", 1, 6, "7 | 1", [P("7", 1)])
L("2a_ii", 1, 6, "8 | 1", [P("8", 1)])
L(
    "2a_iii",
    3,
    6,
    "8.31 | 3 | M1 for 3×6 + 32×7 + 19×8 + 29×9 + 11×10 + 6×11 oe; M1dep on M1 for Σfx/100",
    [
        P("8.31", 3),
        P("3×6 + 32×7 + 19×8 + 29×9 + 11×10 + 6×11 oe", 1, "M"),
        P("Σfx/100", 1, "M", condition="dep on p2"),
    ],
    rule=best("p1", tot("p2", "p3")),
    tests=[(["p2"], 1), (["p2", "p3"], 2)],
    notes="Without the answer: M1 for the Σfx sum, then M1 (dependent on it) for dividing by 100.",
)
L(
    "2a_iv",
    2,
    6,
    "23/110 oe | 2 | M1 for k/100 × (k−1)/99 oe, k < 100 or B1 for 46/100 and 45/99",
    [P("23/110 oe", 2), P("k/100 × (k − 1)/99 oe, k < 100", 1, "M"), P("46/100 and 45/99", 1, "B")],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 1), (["p3"], 1), (["p2", "p3"], 1)],
)
L("2b_i", 1, 6, "53 | 1", [P("53", 1)])
L("2b_ii", 1, 6, "20 | 1", [P("20", 1)])
L(
    "2c_i",
    4,
    7,
    "151.975 | 4 | M1 for 80, 155, 250 soi; M1 for Σfx where x is in correct interval including boundaries; M1 dep for Σfx/200 dep on second M1",
    [
        P("151.975", 4),
        P("80, 155, 250 soi", 1, "M"),
        P("Σfx where x is in correct interval including boundaries", 1, "M"),
        P("Σfx/200", 1, "M", condition="dep on p3 (the second M1)"),
    ],
    rule=best("p1", tot("p2", "p3", "p4")),
    tests=[(["p2"], 1), (["p3", "p4"], 2), (["p2", "p3", "p4"], 3)],
)
L(
    "2c_ii",
    2,
    7,
    "Correct histogram completed with widths 110 to 200 and 200 to 300 and heights 1.1 and 0.41 | 2 | B1 for one correct block; If 0 scored, SC1 for 1.1 and 0.41 seen",
    [
        P(
            "Correct histogram completed with widths 110 to 200 and 200 to 300 and heights 1.1 and 0.41",
            2,
        ),
        P("one correct block (110 to 200 with height 1.1, or 200 to 300 with height 0.41)", 1, "B"),
        P("1.1 and 0.41 seen", 1, "SC", condition="If 0 scored"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 1), (["p3"], 1)],
)
L(
    "3a",
    3,
    7,
    "[h =] (½ × 4/3 × π × 3³)/(π × 12²) oe leading to 0.125, or 3 − (π×12²×3 − ½ × 4/3 × π × 3³)/(π × 12²) oe leading to 0.125 | M3 | M2 for π×12²×h = ½ × 4/3 × π × 3³ oe or for π×12²×3 = π×12²×x + ⅔×π×3³ oe or for (½ × 4/3 × π × 3³)/(π×12²×3) = h/3 oe; or M1 for π×12²×h or ½ × 4/3 × π × 3³ oe or π×12²×3",
    [
        P(
            "[h =] (½ × 4/3 × π × 3³)/(π × 12²) oe leading to 0.125, or 3 − (π × 12² × 3 − ½ × 4/3 × π × 3³)/(π × 12²) oe leading to 0.125",
            3,
            "M",
        ),
        P(
            "π × 12² × h = ½ × 4/3 × π × 3³ oe, or π × 12² × 3 = π × 12² × x + ⅔ × π × 3³ oe, or (½ × 4/3 × π × 3³)/(π × 12² × 3) = h/3 oe",
            2,
            "M",
        ),
        P("π × 12² × h, or ½ × 4/3 × π × 3³ oe, or π × 12² × 3", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
    notes="Show that h = 0.125: M3 for a full method leading to 0.125; otherwise M2 or M1 (not both).",
)
L(
    "3b",
    3,
    8,
    "4.8[0] or 4.795 to 4.796 | 3 | M2 for π×12²×(3 − 0.125) = π×R²×18 oe or π×12²×3 − ⅔×π×3³ = π×R²×18; or B1 for 3 − 0.125 or for 414π oe",
    [
        P("4.8[0] or 4.795 to 4.796", 3),
        P(
            "π × 12² × (3 − 0.125) = π × R² × 18 oe, or π × 12² × 3 − ⅔ × π × 3³ = π × R² × 18",
            2,
            "M",
        ),
        P("3 − 0.125, or 414π oe", 1, "B"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
)
L(
    "3c",
    3,
    8,
    "10.5 or 10.47 to 10.49 | 3 | M2 for (4/3×π×3³ − 30×1.5³)/(4/3×π×3³) or (30×1.5³)/(4/3×π×3³) × 100 oe; or M1 for 4/3×π×3³ − 30×1.5³ or (30×1.5³)/(4/3×π×3³) oe",
    [
        P("10.5 or 10.47 to 10.49", 3),
        P(
            "(4/3 × π × 3³ − 30 × 1.5³)/(4/3 × π × 3³), or (30 × 1.5³)/(4/3 × π × 3³) × 100 oe",
            2,
            "M",
        ),
        P("4/3 × π × 3³ − 30 × 1.5³, or (30 × 1.5³)/(4/3 × π × 3³) oe", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
)
L(
    "4a_i",
    2,
    8,
    "Triangle at (3, –1), (9, –1), (9, 2) | 2 | B1 for correct shape, size and orientation or for correct plots but no triangle",
    [
        P("Triangle at (3, −1), (9, −1), (9, 2)", 2),
        P("correct shape, size and orientation, or correct plots but no triangle", 1, "B"),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)
L(
    "4a_ii_a",
    2,
    8,
    "Triangle at (3, 3), (4, 3), (3, 5) | 2 | B1 for correct shape size and orientation or for rotation about (4, 2) 90° anticlockwise or for correct plots but no triangle",
    [
        P("Triangle at (3, 3), (4, 3), (3, 5)", 2),
        P(
            "correct shape size and orientation, or rotation about (4, 2) 90° anticlockwise, or correct plots but no triangle",
            1,
            "B",
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)
L(
    "4a_ii_b",
    3,
    8,
    "Triangle at (4, 3), (5, 3), (5, 5) | 3 | B2 for correct shape size and orientation or for correct plots but no triangle or M1 for x + y = 6 drawn",
    [
        P("Triangle at (4, 3), (5, 3), (5, 5)", 3),
        P("correct shape size and orientation, or correct plots but no triangle", 2, "B"),
        P("x + y = 6 drawn", 1, "M"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1), (["p2", "p3"], 2)],
)
L(
    "4a_ii_c",
    2,
    8,
    "Reflection; x = 4 | 2 | B1 for each",
    [P("Reflection", 1, "B"), P("x = 4", 1, "B")],
    rule=tot("p1", "p2"),
    tests=[(["p1"], 1), (["p2"], 1)],
    notes="B1 for each: the transformation named as a reflection, and the mirror line x = 4.",
)
L(
    "4b",
    3,
    9,
    "5/7 a + 2/7 b final answer | 3 | B2 for correct unsimplified answer OR M2 for HZ = 2/7(b − a) or KZ = 5/7(a − b) oe or M1 for HK = −a + b or KH = −b + a or for a correct route",
    [
        P("5/7 a + 2/7 b final answer", 3),
        P("correct unsimplified answer", 2, "B"),
        P("HZ = 2/7(b − a) or KZ = 5/7(a − b) oe", 2, "M"),
        P("HK = −a + b or KH = −b + a, or a correct route", 1, "M"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 2), (["p3"], 2), (["p4"], 1), (["p3", "p4"], 2)],
    notes="a and b are vectors. B2 for a correct unsimplified answer; otherwise M2 or M1 (not added).",
)
L(
    "5a",
    2,
    9,
    "6p⁴ − 13p² + 6 final answer | 2 | B1 for three of 6p⁴ − 9p² − 4p² + 6 seen",
    [P("6p⁴ − 13p² + 6 final answer", 2), P("three of 6p⁴ − 9p² − 4p² + 6 seen", 1, "B")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)
L(
    "5b_i",
    2,
    9,
    "175 | 2 | M1 for ½(20 + 30) × 7 oe",
    [P("175", 2), P("½(20 + 30) × 7 oe", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)
L(
    "5b_ii",
    3,
    9,
    "(2s − ut)/t or 2s/t − u final answer | 3 | B2 for correct answer but unsimplified e.g. (s÷t)/0.5 − u, s/(½t) − u, s/(0.5t) − u OR M1 for correct multiplication by 2 or division by 0.5; M1 for correctly rearranging terms to isolate term in v; M1 for correct division by t; Max 2 marks if final answer incorrect",
    [
        P("(2s − ut)/t or 2s/t − u final answer", 3),
        P(
            "correct answer but unsimplified, e.g. (s ÷ t)/0.5 − u, s/(½t) − u, s/(0.5t) − u",
            2,
            "B",
        ),
        P("correct multiplication by 2 or division by 0.5", 1, "M"),
        P("correctly rearranging terms to isolate term in v", 1, "M"),
        P("correct division by t", 1, "M"),
    ],
    rule=best("p1", "p2", tot("p3", "p4", "p5", cap=2)),
    tests=[(["p2"], 2), (["p3", "p4", "p5"], 2), (["p3"], 1)],
    notes="B2 for a correct unsimplified answer, OR up to three M1 method marks; max 2 marks if the final answer is incorrect.",
)
L(
    "5c_i",
    2,
    9,
    "(2q − 3)(t + 2) final answer | 2 | B1 for t(2q − 3) + 2(2q − 3) or 2q(t + 2) − 3(t + 2)",
    [
        P("(2q − 3)(t + 2) final answer", 2),
        P("t(2q − 3) + 2(2q − 3) or 2q(t + 2) − 3(t + 2)", 1, "B"),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)
L(
    "5c_ii",
    3,
    10,
    "x(x + 5)(x − 5) final answer | 3 | B2 for (x² − 5x)(x + 5) or (x² + 5x)(x − 5) or for correct answer seen then spoiled or B1 for x(x² − 25)",
    [
        P("x(x + 5)(x − 5) final answer", 3),
        P("(x² − 5x)(x + 5) or (x² + 5x)(x − 5), or correct answer seen then spoiled", 2, "B"),
        P("x(x² − 25)", 1, "B"),
    ],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
)
L("6a", 1, 10, "y = 4 oe | 1", [P("y = 4 oe", 1)])
L(
    "6b",
    2,
    10,
    "[y =] −½x + 4 final answer | 2 | B1 for grad = −4/8 oe soi or [y =] kx + 4",
    [P("[y =] −½x + 4 final answer", 2), P("grad = −4/8 oe soi, or [y =] kx + 4", 1, "B")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)
L(
    "6c_i",
    3,
    10,
    "Gradient = −1/(their gradient in (b)) | M1 | Accept e.g. 2 × −½ = −1 oe or states negative reciprocal of −½ = 2; Substituting (2, 3) in their equation. | M1 | 3 = 2 × their m + c; leading to y = 2x – 1 | A1 | No errors or omissions",
    [
        P(
            "Gradient = −1/(their gradient in (b))",
            1,
            "M",
            accept=["e.g. 2 × −½ = −1 oe", "states negative reciprocal of −½ = 2"],
        ),
        P("Substituting (2, 3) in their equation: 3 = 2 × their m + c", 1, "M"),
        P("leading to y = 2x − 1, with no errors or omissions", 1, "A"),
    ],
    rule=tot("p1", "p2", "p3"),
    tests=[(["p1"], 1), (["p1", "p2"], 2)],
    notes="Show that: one mark per printed row (M1, M1, A1).",
)
L(
    "6c_ii",
    5,
    10,
    "3.35 or 3.354... | 5 | B2 for (½, 0) soi or x-coordinate of D = ½ or M1 for 2x − 1 = 0; M2 for (2 − their ½)² + (3 − their 0)² oe or M1 for (2 − their ½) and (3 − their 0) oe",
    [
        P("3.35 or 3.354...", 5),
        P("(½, 0) soi, or x-coordinate of D = ½", 2, "B"),
        P("2x − 1 = 0", 1, "M"),
        P("(2 − their ½)² + (3 − their 0)² oe", 2, "M"),
        P("(2 − their ½) and (3 − their 0) oe", 1, "M"),
    ],
    rule=best("p1", tot(best("p2", "p3"), best("p4", "p5"))),
    tests=[(["p2", "p4"], 4), (["p3", "p5"], 2), (["p2", "p3"], 2), (["p4"], 2)],
    notes="Without the answer: B2 (or M1) for finding D, plus M2 (or M1) for the distance method; max 4.",
)
L(
    "7a",
    2,
    11,
    "Completed Venn diagram: P only 8, P∩C [9] (given), C only 5, outside both 2 | 2 | B1 for two correct values",
    [
        P(
            "Completed Venn diagram: 8 in P only, 5 in C only, 2 outside both sets (9 in P ∩ C is given)",
            2,
        ),
        P("two of the values 8 (P only), 5 (C only), 2 (outside both) correct", 1, "B"),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)
L(
    "7b_i",
    1,
    11,
    "8 | 1 | FT their (a) their 8 dep < 24",
    [P("8", 1, accept=["FT their (a): their 8, dep < 24"])],
)
L(
    "7b_ii",
    1,
    11,
    "19 | 1 | FT their (a) 24 – their 5 dep on positive answer",
    [P("19", 1, accept=["FT their (a): 24 − their 5, dep on positive answer"])],
)
L(
    "7c",
    3,
    11,
    "15/92 oe | 3 | M2 for [2×] 9/24 × their 5/23 oe or M1 for 9/24 and their 5/23 or their 5/24 and 9/23; If 0 scored SC1 for answer 5/32 oe",
    [
        P("15/92 oe", 3),
        P("[2 ×] 9/24 × their 5/23 oe", 2, "M"),
        P("9/24 and their 5/23, or their 5/24 and 9/23", 1, "M"),
        P("answer 5/32 oe", 1, "SC", condition="If 0 scored"),
    ],
    rule=best("p1", "p2", "p3", "p4"),
    tests=[(["p2"], 2), (["p3"], 1), (["p4"], 1)],
)
L(
    "7d",
    2,
    11,
    "9/34 oe | 2 | B1 for 9/17 seen",
    [P("9/34 oe", 2), P("9/17 seen", 1, "B")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)
L(
    "8a",
    2,
    11,
    "54 | 2 | M1 for ½ × 12 × 9",
    [P("54", 2), P("½ × 12 × 9", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)
L(
    "8b",
    6,
    12,
    "2x² + 13x − 85 [= 0] | B3 | M1 for ½(2x + 3)(x + 5) [= 50] oe; B1 for 2x² + 10x + 3x + 15; (−13 ± √(13² − 4(2)(−85)))/(2(2)) oe or −13/4 ± √(85/2 + (13/4)²) oe | M2 | M1 for √(13² − 4×2×−85) oe or for (−13 + or − √p)/(2(2)) oe or for [2](x + 13/4)²; 4.03 cao | B1",
    [
        P("2x² + 13x − 85 [= 0]", 3, "B"),
        P("½(2x + 3)(x + 5) [= 50] oe", 1, "M"),
        P("2x² + 10x + 3x + 15", 1, "B"),
        P("(−13 ± √(13² − 4(2)(−85)))/(2(2)) oe, or −13/4 ± √(85/2 + (13/4)²) oe", 2, "M"),
        P("√(13² − 4 × 2 × −85) oe, or (−13 + or − √p)/(2(2)) oe, or [2](x + 13/4)²", 1, "M"),
        P("4.03 cao", 1, "B"),
    ],
    rule=tot(best("p1", tot("p2", "p3")), best("p4", "p5"), "p6"),
    tests=[(["p2", "p3"], 2), (["p1", "p2"], 3), (["p5", "p6"], 2), (["p1", "p4"], 5), (["p6"], 1)],
    notes="All working must be shown: B3 for the quadratic (or M1 and B1 towards it), M2 for the formula or completing the square (or M1), B1 for 4.03.",
)
L(
    "9a",
    3,
    12,
    "–3 | 3 | B2 for 3x² – 6x or B1 for 3x² – kx or for kx² – 6x or for 3x² – 6x + c",
    [P("−3", 3), P("3x² − 6x", 2, "B"), P("3x² − kx, or kx² − 6x, or 3x² − 6x + c", 1, "B")],
    rule=best("p1", "p2", "p3"),
    tests=[(["p2"], 2), (["p3"], 1)],
)
L(
    "9b",
    4,
    12,
    "(0, –4) and (2, –8) | 4 | B3 for x = 0 and 2 or for (2, –8) OR M1 for their 3x² – 6x = 0 or stating dy/dx = 0 oe; M1 for correct method to solve their 3x² – 6x = 0",
    [
        P("(0, −4) and (2, −8)", 4),
        P("x = 0 and 2, or (2, −8)", 3, "B"),
        P("their 3x² − 6x = 0, or stating dy/dx = 0 oe", 1, "M"),
        P("correct method to solve their 3x² − 6x = 0", 1, "M"),
    ],
    rule=best("p1", "p2", tot("p3", "p4")),
    tests=[(["p2"], 3), (["p3", "p4"], 2), (["p3"], 1)],
    notes="B3, OR up to two method marks (M1 + M1).",
)
L(
    "9c",
    2,
    13,
    "Correct sketch (picture: positive cubic y = x³ − 3x² − 4) | 2 | Max on negative y-axis and min in correct quadrant and extends into first quadrant; B1 for positive cubic graph and two turning points",
    [
        P(
            "Correct sketch of y = x³ − 3x² − 4: positive cubic with its maximum on the negative y-axis, its minimum in the correct (fourth) quadrant, and extending into the first quadrant",
            2,
        ),
        P("positive cubic graph and two turning points", 1, "B"),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    parent="9",
    create=True,
    notes="The det run merged 9(c) into 9(b).",
)
L(
    "10a",
    2,
    13,
    "cos31 = AB/12.3 oe | M1; 10.543... | A1",
    [P("cos31 = AB/12.3 oe", 1, "M"), P("10.543...", 1, "A")],
    rule=tot("p1", "p2"),
    tests=[(["p1"], 1)],
    notes="Show that: M1 for the printed method, A1 for 10.543...",
)
L(
    "10b",
    2,
    13,
    "cos = 12.3/16.5 oe | M1; 41.801 to 41.802 | A1",
    [P("cos = 12.3/16.5 oe", 1, "M"), P("41.801 to 41.802", 1, "A")],
    rule=tot("p1", "p2"),
    tests=[(["p1"], 1)],
    notes="Show that: M1 for the printed method, A1 for 41.801 to 41.802.",
)
L(
    "10c",
    3,
    13,
    "16.7 or 16.8 or 16.74 to 16.75… | 3 | M2 for √(10.54² + 16.5² − 2×10.54×16.5×cos(31+41.8)) or for √(6.33² + 11² − 2×6.33×11×cos(180−31)) OR M1 for 10.54² + 16.5² − 2×10.54×16.5×cos(31+41.8) or for 6.33² + 11² − 2×6.33×11×cos(90+90−31) oe; A1 for 280 or 281 or 280.4 to 280.6",
    [
        P("16.7 or 16.8 or 16.74 to 16.75…", 3),
        P(
            "√(10.54² + 16.5² − 2 × 10.54 × 16.5 × cos(31 + 41.8)), or √(6.33² + 11² − 2 × 6.33 × 11 × cos(180 − 31))",
            2,
            "M",
        ),
        P(
            "10.54² + 16.5² − 2 × 10.54 × 16.5 × cos(31 + 41.8), or 6.33² + 11² − 2 × 6.33 × 11 × cos(90 + 90 − 31) oe",
            1,
            "M",
        ),
        P("280 or 281 or 280.4 to 280.6", 1, "A"),
    ],
    rule=best("p1", "p2", tot("p3", "p4")),
    tests=[(["p2"], 2), (["p3", "p4"], 2), (["p3"], 1)],
    notes="M2 for the square-root expression, OR M1 for the cosine-rule expression and A1 for 280 or 281 or 280.4 to 280.6.",
)
L(
    "10d",
    4,
    14,
    "18.9 to 20.7… nfww | 4 | M1 for sin31 = BC/12.3 oe or better and sin 41.8[0] = CD/16.5 oe; M2dep on M1 for cos[DBC] = (their(c)² + 6.34² − 10.998²)/(2 × their(c) × 6.34) or M1dep on M1 for 10.998² = their (c)² + 6.34² – 2 × their (c) × 6.34 × cos DBC",
    [
        P("18.9 to 20.7… nfww", 4),
        P("sin31 = BC/12.3 oe or better, and sin 41.8[0] = CD/16.5 oe", 1, "M"),
        P(
            "cos [DBC] = (their (c)² + 6.34² − 10.998²)/(2 × their (c) × 6.34)",
            2,
            "M",
            condition="dep on p2",
        ),
        P(
            "10.998² = their (c)² + 6.34² − 2 × their (c) × 6.34 × cos DBC",
            1,
            "M",
            condition="dep on p2",
        ),
    ],
    rule=best("p1", tot("p2", best("p3", "p4"))),
    tests=[(["p2"], 1), (["p2", "p3"], 3), (["p2", "p4"], 2), (["p2", "p3", "p4"], 3)],
)
L(
    "10e",
    4,
    14,
    "2.05 to 2.24… nfww | 4 | M1 for sin31 = BC/12.3 oe or better or sin 41.8[0] = CD/16.5 oe; M2dep on M1 for dist/their BC = sin(their angle CBD) or dist/their CD = sin(their angle CDB) or M1 for recognition of shortest distance",
    [
        P("2.05 to 2.24… nfww", 4),
        P("sin31 = BC/12.3 oe or better, or sin 41.8[0] = CD/16.5 oe", 1, "M"),
        P(
            "dist/their BC = sin(their angle CBD), or dist/their CD = sin(their angle CDB)",
            2,
            "M",
            condition="dep on p2",
        ),
        P("recognition of shortest distance", 1, "M"),
    ],
    rule=best("p1", tot("p2", best("p3", "p4"))),
    tests=[(["p2"], 1), (["p2", "p3"], 3), (["p2", "p4"], 2), (["p4"], 1)],
)
L("11a", 1, 14, "1 | 1", [P("1", 1)])
L(
    "11b",
    2,
    14,
    "−1/5 or −0.2 | 2 | M1 for 2x – 1 + 3x + 2 = 0 oe isw",
    [P("−1/5 or −0.2", 2), P("2x − 1 + 3x + 2 = 0 oe isw", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)
L(
    "11c",
    2,
    14,
    "9x + 8 final answer | 2 | M1 for 3(3x + 2) + 2",
    [P("9x + 8 final answer", 2), P("3(3x + 2) + 2", 1, "M")],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
)
L(
    "11d",
    4,
    15,
    "(4x² + 5x − 3)/(x(2x − 1)) final answer | 4 | M1 for 1/(2x − 1) and 3(1/x) + 2 oe; B1 for x + 3(2x − 1) + 2x(2x − 1) oe or better isw; B1 for common denominator = x(2x – 1) isw; If 0 scored, SC1 for answer (4x² + 9x + 3)/(x(2x + 1))",
    [
        P("(4x² + 5x − 3)/(x(2x − 1)) final answer", 4),
        P("1/(2x − 1) and 3(1/x) + 2 oe", 1, "M"),
        P("x + 3(2x − 1) + 2x(2x − 1) oe or better isw", 1, "B"),
        P("common denominator = x(2x − 1) isw", 1, "B"),
        P("answer (4x² + 9x + 3)/(x(2x + 1))", 1, "SC", condition="If 0 scored"),
    ],
    rule=best("p1", tot("p2", "p3", "p4"), "p5"),
    tests=[(["p2", "p3", "p4"], 3), (["p3"], 1), (["p5"], 1)],
)
L(
    "11e",
    1,
    15,
    "h(x) indicated | 1",
    [P("h(x) indicated", 1)],
    notes="The det run had merged 12(a) into this leaf.",
)
L(
    "12a",
    2,
    15,
    "Correct sketch (picture: y = tan x for 0° ≤ x ≤ 360°, three sections with asymptotes at 90° and 270°) | 2 | Condone curve touching asymptotes but not crossing; B1 for one section correct or for 3 sections in correct part of graph but with incorrect curvature and no other sections in incorrect part of graph",
    [
        P(
            "Correct sketch of y = tan x for 0° ≤ x ≤ 360°: three sections, through (0, 0), (180, 0) and (360, 0), increasing, approaching the asymptotes x = 90° and x = 270°",
            2,
        ),
        P(
            "one section correct, or 3 sections in correct part of graph but with incorrect curvature and no other sections in incorrect part of graph",
            1,
            "B",
        ),
    ],
    rule=best("p1", "p2"),
    tests=[(["p2"], 1)],
    parent="12",
    create=True,
    notes="Condone curve touching asymptotes but not crossing. The det run merged this part into 11(e).",
)
L(
    "12b",
    2,
    15,
    "30 and 210 final answer | 2 | B1 for each; If 0 scored SC1 for two answers (one acute and one reflex) with a difference of 180",
    [
        P("30 and 210 final answer", 2),
        P("30", 1, "B"),
        P("210", 1, "B"),
        P(
            "two answers (one acute and one reflex) with a difference of 180",
            1,
            "SC",
            condition="If 0 scored",
        ),
    ],
    rule=best("p1", tot("p2", "p3"), "p4"),
    tests=[(["p2"], 1), (["p2", "p3"], 2), (["p4"], 1)],
)
S.write()
