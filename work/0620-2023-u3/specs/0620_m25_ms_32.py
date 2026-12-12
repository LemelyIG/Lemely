from ovl import P, S, B, cell, write
st = "0620_m25_ms_32"
cell(st, "2a", "2", 2, 6,
     "calcium > cobalt > tin > platinum (2)\nif 2 marks are not scored: 1 mark for 1 pair reversed (consecutive) OR\nplatinum > tin > cobalt > calcium",
     [P("calcium > cobalt > tin > platinum", 2), P("order with 1 pair reversed (consecutive)", 1),
      P("platinum > tin > cobalt > calcium", 1)],
     rule=B(1, 2, 3),
     notes="calcium > cobalt > tin > platinum (2); if 2 marks are not scored: 1 mark for 1 pair reversed (consecutive) OR the whole order reversed (platinum > tin > cobalt > calcium).",
     tests=[(["p2"], 1), (["p3"], 1)])
cell(st, "8d", "8", 2, 11, "60 (2)\nIf 2 marks are not scored 1 mark for H = (4 × 1) = 4 or O = (2 × 16) = 32",
     [P("60", 2), P("H = (4 × 1) = 4 or O = (2 × 16) = 32", 1)], qtype="calculation", rule=B(1, 2),
     notes="60 (2); if 2 marks are not scored, 1 mark for H = (4 × 1) = 4 or O = (2 × 16) = 32.", tests=[(["p2"], 1)])
cell(st, "4a_ii", "4a", 1, 8, "C6H10O4", [P("C₆H₁₀O₄")],
     notes="Printed C6H10O4 with the numbers as subscripts (and the charge as a superscript where shown); det had split them onto a second line.", tests=[(["p1"], 1)], base_leaf=True)
cell(st, "6e", "6", 1, 10, "CO32–", [P("CO₃²⁻")],
     notes="Printed CO32– with the numbers as subscripts (and the charge as a superscript where shown); det had split them onto a second line.", tests=[(["p1"], 1)], base_leaf=True)
cell(st, "4b_ii", "4b", 1, 8,
     "[drawn displayed formula: H3C–CH2Cl with every bond shown: left carbon with three H, right carbon with two H and Cl, C–C single bond]",
     [P("displayed formula of chloroethane: two carbon atoms joined by a C–C single bond, one carbon bonded to three H atoms, the other to two H atoms and one Cl atom, all bonds shown")],
     qtype="diagram", base_leaf=True, cls="C11", base_state="det leaf with no answer points: the printed answer is a drawn structure",
     notes="The scheme prints only a drawing of the displayed formula of chloroethane (the substitution product of ethane and chlorine), every bond drawn; the point describes that drawing.")
A = ["cobalt has a high melting point / boiling point / lithium has a low melting point / boiling point",
     "cobalt has a high density / lithium has a low density", "cobalt is strong/hard / lithium is weak/soft"]
cell(st, "2b", "2", 2, 6, "any two of:\n• " + "\n• ".join(A), [P(a) for a in A],
     notes="any two of the three, 1 mark each (det gave the points with no cap).", tests=[(["p1", "p2", "p3"], 2)], base_leaf=True)
cell(st, "4d", "4", 3, 8, "fuel for cars (1)\nkerosene / paraffin (1)\n(making) roads (1)",
     [P("use of gasoline / petrol: fuel for cars"), P("name of the component used as jet fuel: kerosene / paraffin"), P("use of bitumen: (making) roads")],
     qtype="table",
     notes="QP 4(d), Table 4.1 (name | use): the row 'gasoline / petrol' needs its use, the row with use 'jet fuel' needs its name, and the row 'bitumen' needs its use. Each answer scores only in its own cell.",
     base_state="det leaf: table cells not tied to their rows", tests=[(["p1"], 1), (["p2"], 1), (["p3"], 1)], base_leaf=True)
write(st)
