from ovl import P, S, B, cell, write
st = "0620_w19_ms_33"
DET = "det leaf: labelled answer lines lost their labels"
SAME = "Each answer scores only on its own labelled line."

# ---- refused / missing cells ----
cell(st, "2a_iii", "2a", 2, 5,
     "anhydrous copper(II) sulfate turns blue (2)\nIF: 2 marks not scored 1 mark for anhydrous copper sulfate or copper sulfate turns blue\nOR\n"
     "anhydrous cobalt(II) chloride turns pink / red (2)\nIF: 2 marks not scored 1 mark for anhydrous cobalt chloride or cobalt chloride turns pink\n2",
     [P("test: anhydrous copper(II) sulfate; observation: turns blue", marks=2),
      P("(if 2 marks not scored) anhydrous copper sulfate"), P("(if 2 marks not scored) copper sulfate turns blue"),
      P("test: anhydrous cobalt(II) chloride; observation: turns pink / red", marks=2),
      P("(if 2 marks not scored) anhydrous cobalt chloride"), P("(if 2 marks not scored) cobalt chloride turns pink")],
     rule=B(1, S(2, 3, cap=1), 4, S(5, 6, cap=1)), qtype="explanation",
     notes="Question paper lines 'test' and 'observation'. Two alternative tests (best one counts): anhydrous copper(II) sulfate turning "
           "blue = 2, or anhydrous cobalt(II) chloride turning pink / red = 2. If 2 marks not scored, 1 mark for anhydrous copper sulfate "
           "(or anhydrous cobalt chloride) as the test, or for copper sulfate turns blue (or cobalt chloride turns pink); max 1 from these.",
     tests=[(["p2", "p3"], 1), (["p5"], 1), (["p6"], 1)])
MATCH = ["gasoline → fuel for cars", "lubricating fraction → making polishes", "bitumen → making roads"]
cell(st, "2c_i", "2c", 2, 5, "3 correct (2)\n1 or 2 correct (1)\n" + "\n".join(MATCH) + "\n2",
     [P("match: " + m) for m in MATCH] + [P("all three matches correct: " + "; ".join(MATCH), marks=2)],
     rule=B(4, S(1, 2, 3, cap=1)),
     notes="Ladder: all 3 matches correct = 2 marks (award p4 together with p1-p3); 1 or 2 matches correct = 1 mark. "
           "Refinery gas → fuel for heating and cooking is given on the question paper.",
     tests=[(["p1"], 1), (["p1", "p2"], 1), (["p1", "p2", "p3"], 1)],
     base_state="det refusal: unmarked_rows (det emitted 2c as an empty leaf)")
FD = ["idea of (fractional distillation) column", "petroleum heated / petroleum vaporised",
      "petroleum vapour enters at bottom of fractionating column", "temperatures high at bottom of column and low at the top",
      "different fractions / compounds move different distances",
      "vapour turns to liquid in condenser / vapour turns to liquid when it reaches a certain height"]
cell(st, "2c_ii", "2c", 3, 5,
     "(property on which fractional distillation) depends is the boiling point (1)\nAND\n1 mark each for any two of:\n• " + "\n• ".join(FD) + "\n3",
     [P("(property on which fractional distillation) depends is the boiling point")] + [P(x) for x in FD],
     rule=S(1, S(2, 3, 4, 5, 6, 7, cap=2)), qtype="explanation",
     notes="1 mark for boiling point as the property, and 1 mark each for any two of the six description points (max 2 from these).",
     tests=[(["p2", "p3", "p4"], 2), (["p1"], 1)], base_state="det refusal: unmarked_rows (det emitted 2c as an empty leaf)")
cell(st, "4c", "4", 2, 7, "gold < copper < tin < sodium (2)\nif 2 marks not scored: 1 mark for 1 consecutive pair reversed 2",
     [P("least reactive → most reactive: gold < copper < tin < sodium", marks=2),
      P("one consecutive pair reversed: copper < gold < tin < sodium"),
      P("one consecutive pair reversed: gold < tin < copper < sodium"),
      P("one consecutive pair reversed: gold < copper < sodium < tin")],
     rule=B(1, 2, 3, 4),
     notes="Order from least reactive (first) to most reactive. Fully correct order = 2. If 2 marks not scored, 1 mark for an order "
           "with exactly one consecutive pair reversed (the three possible such orders are listed).",
     tests=[(["p2"], 1)])
cell(st, "6a", "6", 2, 9,
     "sodium carbonate + calcium hydroxide → sodium hydroxide + calcium carbonate\n"
     "if 2 marks not scored 1 mark for a correct name of one of the carbonates or calcium hydroxide 2",
     [P("sodium carbonate + calcium hydroxide → sodium hydroxide + calcium carbonate (all three missing names correct)", marks=2),
      P("(if 2 marks not scored) reactant: sodium carbonate"), P("(if 2 marks not scored) reactant: calcium hydroxide"),
      P("(if 2 marks not scored) product: calcium carbonate")],
     rule=B(1, S(2, 3, 4, cap=1)), qtype="equation",
     notes="Word equation for Na₂CO₃ + Ca(OH)₂ → 2NaOH + CaCO₃; sodium hydroxide is printed on the question paper. The names in bold "
           "(sodium carbonate, calcium hydroxide, calcium carbonate) are the answers: all correct = 2. If 2 marks not scored, 1 mark for "
           "one correct name of a carbonate or of calcium hydroxide. The two reactant blanks are interchangeable; calcium carbonate goes "
           "in the product blank.",
     tests=[(["p2", "p3"], 1), (["p4"], 1)])
cell(st, "6b", "6", 3, 9,
     "1 mark each for any three of:\n[chromium(III), Cr³⁺] green ppt (1) | (ppt) soluble / (ppt) dissolves (1)\n"
     "[iron(II), Fe²⁺] green ppt (1) | (ppt) insoluble (1)\n3",
     [P("chromium(III) (Cr³⁺), small volume of aqueous sodium hydroxide: green ppt"),
      P("chromium(III) (Cr³⁺), excess aqueous sodium hydroxide: (ppt) soluble / (ppt) dissolves"),
      P("iron(II) (Fe²⁺), small volume of aqueous sodium hydroxide: green ppt"),
      P("iron(II) (Fe²⁺), excess aqueous sodium hydroxide: (ppt) insoluble")],
     qtype="table",
     notes="Table of four cells (rows chromium(III) and iron(II); columns small volume / excess of aqueous sodium hydroxide). 1 mark "
           "each for any three correct cells, max 3. Each observation scores only in its own cell.",
     tests=[(["p1", "p3"], 2)], base_state="det refusal: table_cells")
KIN = ["evaporation / molecules escape from aqueous ammonia", "diffusion", "molecules in (constant) movement / molecules collide",
       "(movement of) molecules is random / in every direction", "molecules spread out / molecules mix",
       "(molecules spread) from higher concentration to lower concentration", "(ammonia) molecules react with litmus"]
cell(st, "6c", "6", 3, 9, "1 mark each for any three of:\n• " + "\n• ".join(KIN) + "\n3", [P(k) for k in KIN], qtype="explanation",
     notes="1 mark each for any three of the seven points, max 3.", tests=[(["p1", "p2"], 2)])
cell(st, "7c", "7", 2, 10, "(D), F, A, C, E, B (2)\nif 2 marks not scored: 1 mark for 1 consecutive pair of letters reversed 2",
     [P("order: (D), F, A, C, E, B", marks=2),
      P("one consecutive pair reversed: (D), A, F, C, E, B"), P("one consecutive pair reversed: (D), F, C, A, E, B"),
      P("one consecutive pair reversed: (D), F, A, E, C, B"), P("one consecutive pair reversed: (D), F, A, C, B, E")],
     rule=B(1, 2, 3, 4, 5),
     notes="D is given first on the question paper. Fully correct order = 2. If 2 marks not scored, 1 mark for an order with exactly "
           "one consecutive pair of letters reversed (the four possible such orders after the given D are listed).",
     tests=[(["p5"], 1)])

# ---- det leaves corrected ----
cell(st, "1b_ii", "1b", 4, 4,
     "solid:\nparticles (only) vibrating (1)\nparticles close together / particles touching (1)\n"
     "gas:\nparticles moving rapidly / particles moving randomly (1)\nparticles far apart (1)\n4",
     [P("solid carbon dioxide (motion): particles (only) vibrating"),
      P("solid carbon dioxide (separation): particles close together / particles touching"),
      P("carbon dioxide gas (motion): particles moving rapidly / particles moving randomly"),
      P("carbon dioxide gas (separation): particles far apart")],
     base_leaf=True, base_state=DET, qtype="explanation",
     notes="Question paper lines 'solid carbon dioxide' and 'carbon dioxide gas'. " + SAME, tests=[(["p1", "p2"], 2)])
cell(st, "2b_i", "2b", 2, 5, "2 (CH₄) (1)\n4 (H₂) (1)\n2",
     [P("blank before CH₄: 2"), P("blank before H₂: 4")], base_leaf=True, base_state=DET, qtype="equation",
     notes="2CH₄ + O₂ → 2CO + 4H₂. Each number scores only in its own blank.", tests=[(["p1"], 1)])
cell(st, "3d", "3", 2, 6, "decreases rate / reaction slower (1)\nincreases rate / reaction faster (1)\n2",
     [P("decreasing the concentration of the acid: decreases rate / reaction slower"),
      P("using smaller pieces of magnesium carbonate: increases rate / reaction faster")],
     base_leaf=True, base_state=DET,
     notes="Question paper bullets: decreasing the concentration of the acid; using smaller pieces of magnesium carbonate. " + SAME,
     tests=[(["p1"], 1)])
cell(st, "5b_i", "5b", 2, 8, "4 (Li) (1)\n2 (Li₂O) (1)\n2",
     [P("blank before Li: 4"), P("blank before Li₂O: 2")], base_leaf=True, base_state=DET, qtype="equation",
     notes="4Li + O₂ → 2Li₂O. Each number scores only in its own blank.", tests=[(["p1"], 1)])
cell(st, "5b_ii", "5b", 1, 8, "basic (oxide)\nAND\nLi is a metal 1",
     [P("basic (oxide) AND Li is a metal")], base_leaf=True, base_state="det leaf: AND condition kept as raw text",
     qtype="explanation", notes="One mark needs both: basic (oxide) and the reason that lithium is a metal.")
cell(st, "5b_iv", "5b", 2, 8, "36\nif 2 marks not scored: 1 mark for C = 2 × 12 OR 24 2",
     [P("relative molecular mass = 36", marks=2), P("carbon row: C = 2 × 12 OR 24")], rule=B(1, 2), base_leaf=True,
     base_state="det leaf: fallback method mark merged into the 2-mark answer point", qtype="calculation",
     notes="Correct answer 36 scores 2. If 2 marks not scored, 1 mark for the carbon working C = 2 × 12 or 24.",
     tests=[(["p2"], 1)])
cell(st, "7a", "7", 2, 10, "positive electrode: oxygen / O₂ (1)\nnegative electrode: aluminium / Al (1)\n2",
     [P("positive electrode: oxygen / O₂"), P("negative electrode: aluminium / Al")], base_leaf=True,
     base_state="det leaf: formulae without subscripts", notes=SAME, tests=[(["p1"], 1)])
cell(st, "7b", "7", 3, 10, "strong (1)\ndensity (1)\ncorrosion (1)\n3",
     [P("'relatively ...' blank: strong"), P("'has a low ...' blank: density"), P("'resistance to ...' blank: corrosion")],
     base_leaf=True, base_state=DET,
     notes="Three blanks in the sentences, filled from the given word list: aircraft - relatively strong; low density; food containers - "
           "resistance to corrosion. Each word scores only in its own blank.", tests=[(["p1"], 1)])
write(st)
