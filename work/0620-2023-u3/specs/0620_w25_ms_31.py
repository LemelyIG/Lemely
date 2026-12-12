from ovl import P, S, B, cell, write
st = "0620_w25_ms_31"
TB = "det refusal: table_cells (the answer is a grid)"
cell(st, "2a", "2", 2, 7,
     "table:\nnumber of protons | 18\nnumber of neutrons | 22",
     [P("number of protons 18 and number of neutrons 22", 2)],
     qtype="table",
     notes="Table with one 2-mark tariff and no per-row marker or partial credit printed: one all-or-nothing point worth 2 (protons 18; neutrons 22).",
     tests=[(["p1"], 2)], base_state=TB)
cell(st, "2c", "2", 2, 7,
     "table: change | effect on the volume of argon\ntemperature is increased | increases\npressure is increased | decreases",
     [P("temperature is increased: increases; pressure is increased: decreases", 2)],
     qtype="table",
     notes="Table with one 2-mark tariff and no per-row marker or partial credit printed: one all-or-nothing point worth 2 (temperature increased: volume increases; pressure increased: volume decreases).",
     tests=[(["p1"], 2)], base_state=TB)
cell(st, "7a", "7", 2, 11,
     "the decomposition of an ionic compound (when molten or in aqueous solution)\nby the passage of an electric current",
     [P("the decomposition of an ionic compound (when molten or in aqueous solution)"),
      P("by the passage of an electric current")],
     qtype="recall",
     notes="Two printed rows with no (1) markers on a 2-mark cell; one mark per row, the only reading that reaches the cell's marks.",
     tests=[(["p1"], 1), (["p1", "p2"], 2)])
cell(st, "7f", "7", 2, 12,
     "lines drawn:\naqueous CuSO₄ – CuSO₄ dissolved in water\nhydrated CuSO₄ – solid CuSO₄ chemically combined with water\nanhydrous CuSO₄ – solid CuSO₄ containing no water",
     [P("aqueous CuSO₄ – CuSO₄ dissolved in water; hydrated CuSO₄ – solid CuSO₄ chemically combined with water; anhydrous CuSO₄ – solid CuSO₄ containing no water", 2)],
     qtype="table",
     notes="Matching lines with one 2-mark tariff and no per-line marker or partial credit printed: one all-or-nothing point worth 2.",
     tests=[(["p1"], 2)], base_state=TB)
A3 = ["moves", "floats / (moves) on the surface", "melts / turns into sphere/ball", "effervescence/fizzing/bubbles",
      "pops / explodes", "(lilac) flame", "solid gets smaller / disappears", "temperature increases / heat produced"]
cell(st, "4h_ii", "4h", 2, 9,
     "any two from:\n• fills landfill\n• accumulates in oceans\n• forms toxic / acidic gases on burning",
     [P("fills landfill"), P("accumulates in oceans"), P("forms toxic / acidic gases on burning")],
     qtype="recall", notes="any two from the three, 1 mark each (det gave the points with no cap).",
     tests=[(["p1", "p2", "p3"], 2)], base_leaf=True)
cell(st, "5e_i", "5e", 3, 10,
     "any three from:\n• " + "\n• ".join(A3), [P(a) for a in A3],
     qtype="recall", notes="any three from the eight, 1 mark each (det gave the points with no cap).",
     tests=[(["p1", "p2", "p3", "p4"], 3)], base_leaf=True)
cell(st, "3a_ii", "3a", 1, 8, "SO42–", [P("SO₄²⁻")],
     notes="Printed SO42– with the numbers as subscripts (and the charge as a superscript where shown); det had split them onto a second line.", tests=[(["p1"], 1)], base_leaf=True)
cell(st, "4a", "4", 1, 8, "C10H16O2", [P("C₁₀H₁₆O₂")],
     notes="Printed C10H16O2 with the numbers as subscripts (and the charge as a superscript where shown); det had split them onto a second line.", tests=[(["p1"], 1)], base_leaf=True)
cell(st, "4f_i", "4f", 1, 9, "C7H16", [P("C₇H₁₆")],
     notes="Printed C7H16 with the numbers as subscripts (and the charge as a superscript where shown); det had split them onto a second line.", tests=[(["p1"], 1)], base_leaf=True)
cell(st, "5h", "5", 3, 10,
     "[drawn dot-and-cross diagram: [K]+ with shells of 2, 8 and 8 crosses; [Cl]– with shells of 2, 8 and 8, the outer shell 7 dots and 1 cross]\nK⁺ ion correct (1)\nCl⁻ ion correct (1)\nboth charges correct (1)",
     [P("K⁺ ion correct: potassium ion drawn with shells of 2, 8 and 8 electrons (no outer electron left)"),
      P("Cl⁻ ion correct: chloride ion drawn with shells of 2, 8 and 8 electrons, the outer shell of 8 including the one electron gained from potassium (7 dots and 1 cross)"),
      P("both charges correct: + on the potassium ion and – on the chloride ion")],
     qtype="diagram", base_state="det leaf: marking points with the drawing as captions only",
     notes="The scheme prints a dot-and-cross diagram of potassium chloride with the three printed marks 'K⁺ ion correct', 'Cl⁻ ion correct' and 'both charges correct'; the points describe what the drawing shows for each.",
     tests=[(["p3"], 1)], base_leaf=True)
write(st)
