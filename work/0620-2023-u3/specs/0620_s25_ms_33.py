from ovl import P, S, B, cell, write
st = "0620_s25_ms_33"
TB = "det refusal: table_cells (the answer is a grid)"
HOW = ["petroleum is heated / vapourised / evaporated",
       "fractionating column has a temperature gradient / column is hot at bottom and cold at top",
       "fractions condense (when they get to their boiling points)", "fractions are piped off as liquids"]
cell(st, "3a_ii", "3a", 2, 8, "1 mark each for any 2 of:\n• " + "\n• ".join(HOW), [P(h) for h in HOW],
     qtype="explanation", notes="1 mark each for any 2 of the four points.", tests=[(["p4"], 1)])
cell(st, "3a_iv", "3a", 2, 8,
     "bitumen – making roads\nlubricating oil – waxes and polishes\nnaphtha – chemical feedstock\nall 3 correct = 2 marks\n1 correct = 1 mark",
     [P("all three correct: bitumen – making roads; lubricating oil – waxes and polishes; naphtha – chemical feedstock", 2),
      P("one or two of: bitumen – making roads; lubricating oil – waxes and polishes; naphtha – chemical feedstock", 1)],
     rule=B(1, 2), notes="All 3 pairings correct = 2 marks; 1 correct = 1 mark (credit the 2-mark or the 1-mark point, not both).",
     tests=[(["p2"], 1)])
cell(st, "3b_i", "3b", 2, 9,
     "displayed formula of ethanoic acid\n[drawn: H3C–C(=O)–O–H with every bond shown]\nwhole molecule correct = 2 marks\nno covalent bond between O-H = 1 mark",
     [P("displayed formula of ethanoic acid: whole molecule correct", 2),
      P("displayed formula of ethanoic acid with no covalent bond between O-H", 1)],
     rule=B(1, 2),
     notes="The scheme names the answer in words: the displayed formula of ethanoic acid (drawn beside it: CH₃ with three C–H bonds, C=O, O–H, every bond shown). "
           "Whole molecule correct = 2 marks; no covalent bond between O-H = 1 mark.",
     tests=[(["p2"], 1)])
cell(st, "4a_ii", "4a", 3, 10,
     "table: rows ¹⁴₇N and ¹⁵₇N; columns protons / neutrons / electrons\n¹⁴₇N: 7 | 7 | 7\n¹⁵₇N: 7 | 8 | 7\n(1) under each column",
     [P("protons: 7 (for ¹⁴₇N) and 7 (for ¹⁵₇N)"), P("neutrons: 7 (for ¹⁴₇N) and 8 (for ¹⁵₇N)"),
      P("electrons: 7 (for ¹⁴₇N) and 7 (for ¹⁵₇N)")],
     qtype="table", notes="One mark per column of the table, both rows correct: protons 7, 7; neutrons 7, 8; electrons 7, 7.",
     tests=[(["p2"], 1)], base_state=TB)
cell(st, "8a_ii", "8a", 2, 13,
     "1 mark each for any two of:\n• increase the concentration (of the acid)\n• add a catalyst\n• increase (surface) area of metal / smaller pieces of metal",
     [P("increase the concentration (of the acid)"), P("add a catalyst"), P("increase (surface) area of metal / smaller pieces of metal")],
     notes="1 mark each for any two of the three.", tests=[(["p3"], 1)])
cell(st, "8d", "8", 2, 13,
     "1 mark each for any 2 of:\n• malleable\n• ductile\n• good electrical conductor\n• high melting point / high boiling point",
     [P("malleable"), P("ductile"), P("good electrical conductor"), P("high melting point / high boiling point")],
     notes="1 mark each for any 2 of the four.", tests=[(["p4"], 1)])
cell(st, "3e_i", "3e", 1, 9, "C7H12O4", [P("C₇H₁₂O₄")],
     notes="Printed C7H12O4 with the numbers as subscripts (and the charge as a superscript where shown); det had split them onto a second line.", tests=[(["p1"], 1)], base_leaf=True)
cell(st, "2a_i", "2a", 1, 7, "magnesium sulfate", [P("magnesium sulfate")],
     notes="The scheme prints 2(a)(i), (a)(ii) and (a)(iii) as three 1-mark rows; det had merged them into one 3-mark leaf.", base_leaf=True)
cell(st, "2a_ii", "2a", 1, 7, "15.2 (g)", [P("15.2 (g)")], base_state="det merged this row into 2a_i")
cell(st, "2a_iii", "2a", 1, 7, "4th box down ticked (sodium hydroxide)", [P("4th box down ticked (sodium hydroxide)")],
     base_state="det merged this row into 2a_i")
cell(st, "7a", "7", 2, 12, "sedimentation / filtration (1)\nchlorination / adding chlorine (1)",
     [P("first stage, between impure water and addition of carbon: sedimentation / filtration"),
      P("third stage, between addition of carbon and drinking water: chlorination / adding chlorine")],
     notes="QP 7(a), Fig. 7.1: impure water → [first stage] → addition of carbon (given) → [third stage] → drinking water. Each answer scores only in its own box.",
     base_state="det leaf: flow-chart boxes not tied to their place", tests=[(["p1"], 1), (["p2"], 1)], base_leaf=True)
write(st)
