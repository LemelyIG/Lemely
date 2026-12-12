from ovl import P, S, B, cell, write
st = "0620_s23_ms_32"
cell(st, "3a_i", "3a", 2, 7, "1 mark each for any two of:\nplastics\nsewage\nmicrobes",
     [P("plastics"), P("sewage"), P("microbes")],
     notes="1 mark each for any two of the three.", tests=[(["p3"], 1)])
cell(st, "5c", "5", 2, 9,
     "silver<chromium<beryllium <magnesium (1)\nif 2 marks not scored: 1 mark for 1 pair reversed (consecutive) OR\nmagnesium<beryllium<chromium<silver",
     [P("silver<chromium<beryllium<magnesium", 2), P("order with 1 pair reversed (consecutive)", 1),
      P("magnesium<beryllium<chromium<silver", 1)],
     rule=B(1, 2, 3),
     notes="Full order silver<chromium<beryllium<magnesium scores the 2 marks (the scheme prints '(1)' beside it, but the cell is worth 2 and the next line reads 'if 2 marks not scored'); if 2 marks not scored: 1 mark for 1 pair reversed (consecutive) OR the whole order reversed (magnesium<beryllium<chromium<silver).",
     tests=[(["p2"], 1), (["p3"], 1)])
cell(st, "7b_i", "7b", 1, 10, "[drawn displayed formula: H and H on the left carbon, C=C, H and H on the right carbon]",
     [P("displayed formula of ethene: two carbon atoms joined by a C=C double bond, each carbon bonded to two H atoms, all bonds shown")],
     notes="The scheme prints this answer as a drawing of the displayed formula of ethene (C=C with two H on each carbon, every bond drawn); the point text describes that drawing.",
     base_leaf=True, cls="C11", base_state="det leaf with no answer points: the printed answer is a drawn structure")
cell(st, "7f", "7", 2, 10, "102 (2)\nIf 2 marks not scored 1 mark for 60 (for C)\nOR 10 (for H)",
     [P("102", 2), P("60 (for C) OR 10 (for H)", 1)], qtype="calculation", rule=B(1, 2),
     notes="102 (2); if 2 marks not scored, 1 mark for 60 (for C) OR 10 (for H).", tests=[(["p2"], 1)])
cell(st, "8a", "8", 2, 10,
     "1 mark each for any 2 of:\n• poor thermal conductor / poor conductor of heat\n• poor electrical conductor\n• not malleable / brittle\n• not ductile\n• low melting point / low boiling point",
     [P("poor thermal conductor / poor conductor of heat"), P("poor electrical conductor"), P("not malleable / brittle"),
      P("not ductile"), P("low melting point / low boiling point")],
     notes="1 mark each for any 2 of the five properties.", tests=[(["p5"], 1)])
cell(st, "8c_ii", "8c", 2, 11, "1 mark each for any two of:\n• catalytic converters\n• low sulfur fuels\n• flue gas desulfurisation",
     [P("catalytic converters"), P("low sulfur fuels"), P("flue gas desulfurisation")],
     notes="1 mark each for any two of the three.", tests=[(["p2"], 1)])
cell(st, "8c_iii", "8c", 3, 11,
     "1 mark each for any 3 of:\n• diffusion\n• molecules in (constant) movement / molecules collide / molecules travel\n• (movement of) molecules is random / molecules (move) in every direction\n• molecules spread out / molecules mix\n• molecules hit filter paper / reach filter paper\n• (molecules spread) from higher concentration to lower concentration / down concentration gradient",
     [P("diffusion"), P("molecules in (constant) movement / molecules collide / molecules travel"),
      P("(movement of) molecules is random / molecules (move) in every direction"), P("molecules spread out / molecules mix"),
      P("molecules hit filter paper / reach filter paper"),
      P("(molecules spread) from higher concentration to lower concentration / down concentration gradient")],
     qtype="explanation", notes="1 mark each for any 3 of the six points.", tests=[(["p1", "p2"], 2)])
cell(st, "7c_ii", "7c", 1, 10, "C8H18", [P("C₈H₁₈")],
     notes="Printed C8H18 with the numbers and n terms as subscripts. The det parser had split the subscripts onto a second line; the formula is written inline with subscripts intact.", tests=[(["p1"], 1)], base_leaf=True)
cell(st, "8b_ii", "8b", 1, 11, "CnH2n+2", [P("CₙH₂ₙ₊₂")],
     notes="Printed CnH2n+2 with the numbers and n terms as subscripts. The det parser had split the subscripts onto a second line; the formula is written inline with subscripts intact.", tests=[(["p1"], 1)], base_leaf=True)
write(st)
