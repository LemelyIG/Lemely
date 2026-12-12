from ovl import P, S, B, cell, write
st = "0620_w25_ms_33"
TB = "det refusal: table_cells (the answer is a grid)"
MISS = "no det leaf: the det refusal of the cell before it swallowed this part"
cell(st, "2a", "2", 2, 7, "table rows, each with its own mark:\nnumber of neutrons | 77 (1)\nnumber of nucleons | 131 (1)",
     [P("number of neutrons: 77"), P("number of nucleons: 131")], qtype="table",
     notes="Two separately marked table rows (1 each): neutrons 77; nucleons 131.", tests=[(["p2"], 1)], base_state=TB)
cell(st, "2b", "2", 2, 7,
     "two tables, each with its own mark (change | effect on the volume of xenon):\ntemperature is decreased | decreases (1)\npressure is decreased | Increases (1)",
     [P("temperature is decreased: volume of xenon decreases"), P("pressure is decreased: volume of xenon increases")], qtype="table",
     notes="Two separately marked rows (1 each); the change is repeated on each row so a swapped answer does not score.",
     tests=[(["p1"], 1)], base_state=TB)
cell(st, "4e_i", "4e", 1, 8, "(family of similar) compounds with similar chemical properties / same functional group",
     [P("(family of similar) compounds with similar chemical properties / same functional group")],
     notes="Recovered from the det table refusal that spanned pages 8-9.", base_state=TB)
cell(st, "4e_ii", "4e", 1, 9, "C₈H₁₇OH", [P("C₈H₁₇OH")], base_state=MISS,
     notes="Printed C8H17OH with the numbers as subscripts.")
cell(st, "4e_iii", "4e", 1, 9, "any value –15 to 6 inclusive", [P("any value –15 to 6 inclusive")], base_state=MISS)
cell(st, "4f_i", "4", 1, 9, "carbon dioxide", [P("carbon dioxide")], base_state=MISS)
cell(st, "4f_ii", "4", 1, 9, "(from white to) blue", [P("(from white to) blue")], base_state=MISS)
cell(st, "4g", "4", 3, 9, "aqueous glucose (1)\nAND\nup to two from:\n25–35 °C (1)\nyeast (1)\nabsence of oxygen (1)",
     [P("aqueous glucose"), P("25–35 °C"), P("yeast"), P("absence of oxygen")],
     rule=S(1, S(2, 3, 4, cap=2)), qtype="explanation", base_state=MISS,
     notes="aqueous glucose (1) AND up to two from 25–35 °C, yeast, absence of oxygen (1 each), max 3.",
     tests=[(["p2", "p3", "p4"], 2), (["p1", "p3"], 2)])
cell(st, "4h", "4", 2, 9,
     "[drawn displayed formula of ethanoic acid: CH3 carbon with three H, single bond to the second carbon, which has =O and –O–H]\nCOOH group (1)\nrest of structure (1)",
     [P("COOH group: in the displayed formula of ethanoic acid, the COOH group drawn as a carbon with a C=O double bond and a C–O single bond to an O–H, all bonds shown"),
      P("rest of structure: the CH₃ group drawn as a carbon bonded to three H atoms and by a C–C single bond to the COOH carbon, all bonds shown")],
     qtype="diagram", base_state=MISS,
     notes="The scheme prints a drawing of the displayed formula of ethanoic acid (CH₃–COOH with every bond shown) with the two printed marks 'COOH group (1)' and 'rest of structure (1)'; the points describe what each mark needs in that drawing.",
     tests=[(["p1"], 1)])
cell(st, "5c", "5", 2, 9, "grey-black (1)\nsolid (1)", [P("grey-black"), P("solid")],
     notes="Recovered from the det table refusal that spanned pages 9-10.", base_state=TB, tests=[(["p2"], 1)])
D5 = ["sinks", "effervescence/bubbles/fizzing", "solid gets smaller / disappears", "temperature increases / heat produced", "white solid forms"]
cell(st, "5d_i", "5", 2, 10, "any two from:\n• " + "\n• ".join(D5), [P(d) for d in D5], base_state=MISS,
     notes="any two from the five, 1 mark each.", tests=[(["p1", "p2", "p3"], 2)])
cell(st, "5d_ii", "5", 2, 10, "calcium hydroxide (1)\nhydrogen (1)", [P("calcium hydroxide"), P("hydrogen")], base_state=MISS)
cell(st, "5e_i", "5", 1, 10, "pH 1 circled", [P("pH 1 circled")], base_state=MISS)
cell(st, "5e_ii", "5", 1, 10, "OH⁻", [P("OH⁻")], base_state=MISS)
cell(st, "5e_iii", "5", 2, 10, "(from) red (1)\n(to) yellow (1)", [P("(from) red"), P("(to) yellow")], base_state=MISS)
cell(st, "5f", "5", 2, 10, "flame test (1)\nred (flame) colour (1)", [P("flame test"), P("red (flame) colour")], base_state=MISS)
cell(st, "5g", "5", 3, 10,
     "[drawn dot-and-cross diagram: [Li]+ with one shell of 2 crosses; [Cl]– with shells of 2, 8 and 8, the outer shell 7 dots and 1 cross]\nLi⁺ ion correct (1)\nCl⁻ ion correct (1)\nboth charges correct (1)",
     [P("Li⁺ ion correct: lithium ion drawn with one shell holding 2 electrons (no outer electron left)"),
      P("Cl⁻ ion correct: chloride ion drawn with shells of 2, 8 and 8 electrons, the outer shell of 8 including the one electron gained from lithium (7 dots and 1 cross)"),
      P("both charges correct: + on the lithium ion and – on the chloride ion")],
     qtype="diagram", base_state=MISS,
     notes="The scheme prints a dot-and-cross diagram of lithium chloride with the three printed marks 'Li⁺ ion correct', 'Cl⁻ ion correct' and 'both charges correct'; the points describe what the drawing shows for each.",
     tests=[(["p3"], 1)])
cell(st, "6b_iii", "6b", 2, 11, "any 2 from:\n• hard(er)\n• strong(er)\n• more resistant to corrosion",
     [P("hard(er)"), P("strong(er)"), P("more resistant to corrosion")],
     notes="any 2 from the three, 1 mark each (det gave the points with no cap).", tests=[(["p1", "p2", "p3"], 2)], base_leaf=True)
cell(st, "6c_i", "6c", 1, 11, "acid rain [Marks column prints 2]", [P("acid rain")],
     notes="The scheme's Marks column prints 2, but the question paper gives 6(c)(i) [1] (Q6 totals 11) and there is one answer; encoded as 1 mark, which brings the paper to 80.",
     base_leaf=True)
cell(st, "7f", "7", 2, 12,
     "lines drawn:\nhydrated CoCl₂ – solid CoCl₂ chemically combined with water\naqueous CoCl₂ – CoCl₂ dissolved in water\nanhydrous CoCl₂ – solid CoCl₂ containing no water",
     [P("hydrated CoCl₂ – solid CoCl₂ chemically combined with water; aqueous CoCl₂ – CoCl₂ dissolved in water; anhydrous CoCl₂ – solid CoCl₂ containing no water", 2)],
     qtype="table", base_state=MISS,
     notes="Matching lines with one 2-mark tariff and no per-line marker or partial credit printed: one all-or-nothing point worth 2.")
cell(st, "4a", "4", 1, 8, "C10H12O", [P("C₁₀H₁₂O")], notes="Printed C10H12O with the numbers as subscripts; det had split them onto a second line.", base_leaf=True)
cell(st, "6b_i", "6b", 1, 11, "the zinc oxide loses oxygen [Marks column prints 2]", [P("the zinc oxide loses oxygen")],
     notes="The scheme's Marks column prints 2, but the question paper gives 6(b)(i) [1] and there is one answer; encoded as 1 mark per the question paper.",
     base_leaf=True)
cell(st, "6d", "6", 2, 11, "W → Fe → Mg → Ba [Marks column prints 1]", [P("W → Fe → Mg → Ba", 2)],
     notes="The scheme's Marks column prints 1, but the question paper gives 6(d) [2] (Q6 totals 11). The scheme prints one order with no partial credit, so it is one all-or-nothing point worth 2.",
     base_leaf=True)
write(st)
