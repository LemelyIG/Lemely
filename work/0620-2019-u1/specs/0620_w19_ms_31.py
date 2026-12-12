from ovl import P, S, B, cell, write
st = "0620_w19_ms_31"
DET = "det leaf: labelled answer lines lost their labels"
SAME = "Each answer scores only on its own labelled line."

# ---- refused cells ----
MATCH = ["fuel oil → fuel for ships", "bitumen → making roads", "naphtha → making chemicals"]
cell(st, "2b_iii", "2b", 2, 5, "3 correct (2)\n1 or 2 correct (1)\nfuel oil → fuel for ships\nbitumen → making roads\nnaphtha → making chemicals 2",
     [P("match: " + m) for m in MATCH] + [P("all three matches correct: " + "; ".join(MATCH), marks=2)],
     rule=B(4, S(1, 2, 3, cap=1)), qtype="recall",
     notes="Ladder: all 3 matches correct = 2 marks (award p4 together with p1-p3); 1 or 2 matches correct = 1 mark. "
           "Refinery gas → fuel for heating and cooking is given on the question paper.",
     tests=[(["p1"], 1), (["p1", "p2"], 1), (["p1", "p2", "p3"], 1)])
COND = ["oxygen absent / anaerobic", "room temperature / stated temperature between 5 °C and 40 °C (inclusive)", "pH near neutral",
        "presence of water / aqueous solution", "purify by distillation"]
cell(st, "2e", "2", 4, 5, "glucose / sugar (1)\nyeast (1)\nAND\n1 mark each for any two of:\n• " + "\n• ".join(COND) + "\n4",
     [P("glucose / sugar"), P("yeast")] + [P(c) for c in COND], rule=S(1, 2, S(3, 4, 5, 6, 7, cap=2)), qtype="explanation",
     notes="1 mark for glucose / sugar, 1 mark for yeast, and 1 mark each for any two of the five conditions (max 2 from the conditions).",
     tests=[(["p3", "p4", "p5"], 2), (["p1", "p2"], 2)])
cell(st, "4d", "4", 2, 7, "manganese < uranium < lanthanum < calcium (2)\nif 2 marks not scored allow 1 mark for 1 consecutive pair reversed 2",
     [P("least reactive → most reactive: manganese < uranium < lanthanum < calcium", marks=2),
      P("one consecutive pair reversed: uranium < manganese < lanthanum < calcium"),
      P("one consecutive pair reversed: manganese < lanthanum < uranium < calcium"),
      P("one consecutive pair reversed: manganese < uranium < calcium < lanthanum")],
     rule=B(1, 2, 3, 4), qtype="recall",
     notes="Order from least reactive (first) to most reactive. Fully correct order = 2. If 2 marks not scored, 1 mark for an order "
           "with exactly one consecutive pair reversed (the three possible such orders are listed).",
     tests=[(["p2"], 1), (["p4"], 1)])
KIN = ["evaporation / molecules escape from surface of the liquids", "diffusion", "molecules in (constant) movement / molecules collide",
       "(movement of) molecules is random / in every direction", "molecules spread out / molecules mix",
       "(molecules spread) from higher concentration to lower", "concentration", "molecules react (when they collide)"]
cell(st, "6a_ii", "6a", 3, 9, "1 mark each for any three of:\n• " + "\n• ".join(KIN) + "\n3", [P(k) for k in KIN], qtype="explanation",
     notes="1 mark each for any three of the eight points, max 3. The bullet 'concentration' is printed as its own bullet.",
     tests=[(["p1", "p2"], 2)])
cell(st, "6c", "6", 3, 9,
     "1 mark each for any three of:\n[aluminium] white precipitate (1) | (precipitate) does not dissolve / (precipitate) insoluble / white precipitate remains (1)\n"
     "[zinc] white precipitate (1) | (precipitate) dissolves / (precipitate) soluble (in excess) / colourless solution (1)\n3",
     [P("aluminium (Al³⁺), small volume of aqueous ammonia: white precipitate"),
      P("aluminium (Al³⁺), excess aqueous ammonia: (precipitate) does not dissolve / (precipitate) insoluble / white precipitate remains"),
      P("zinc (Zn²⁺), small volume of aqueous ammonia: white precipitate"),
      P("zinc (Zn²⁺), excess aqueous ammonia: (precipitate) dissolves / (precipitate) soluble (in excess) / colourless solution")],
     qtype="table",
     notes="Table of four cells (rows aluminium and zinc; columns small volume / excess of aqueous ammonia). 1 mark each for any "
           "three correct cells, max 3. Each observation scores only in its own cell.",
     tests=[(["p1", "p3"], 2)], base_state="det refusal: table_cells")
cell(st, "7b", "7", 2, 10, "(C), A, F, D, B, E (2)\nif 2 marks not scored 1 mark for 1 consecutive pair reversed 2",
     [P("order: (C), A, F, D, B, E", marks=2),
      P("one consecutive pair reversed: (C), F, A, D, B, E"), P("one consecutive pair reversed: (C), A, D, F, B, E"),
      P("one consecutive pair reversed: (C), A, F, B, D, E"), P("one consecutive pair reversed: (C), A, F, D, E, B")],
     rule=B(1, 2, 3, 4, 5), qtype="recall",
     notes="C is given first on the question paper. Fully correct order = 2. If 2 marks not scored, 1 mark for an order with exactly "
           "one consecutive pair reversed (the four possible such orders after the given C are listed).",
     tests=[(["p3"], 1)])
PROP = ["high density ORA for Mg", "forms coloured compounds ORA for Mg",
        "forms ions with different charges / has variable oxidation number ORA for Mg", "forms complex ions ORA for Mg",
        "copper is catalyst ORA for Mg",
        "reference to difference in chemical properties e.g. magnesium reacts with dilute acid / copper does not react with dilute acid"]
cell(st, "7c", "7", 2, 10, "1 mark each for any two of:\n• " + "\n• ".join(PROP) + "\n2",
     [P(p, accept=["the reverse argument stated for magnesium (ORA for Mg)"]) if "ORA" in p else P(p) for p in PROP],
     qtype="comparison",
     notes="1 mark each for any two of the six properties, max 2 (question paper lines 1 and 2, interchangeable). "
           "'ORA for Mg' = the opposite statement made about magnesium is accepted.",
     tests=[(["p1"], 1)])

# ---- det leaves corrected ----
cell(st, "1b_ii", "1b", 4, 4,
     "solid:\nparticles arranged regularly / particles ordered (1)\nparticles touching / particles close together (1)\n"
     "liquid:\nparticles arranged irregularly / particles randomly arranged (1)\nparticles close together / particles touching (1)\n4",
     [P("solid sodium (arrangement): particles arranged regularly / particles ordered"),
      P("solid sodium (separation): particles touching / particles close together"),
      P("liquid sodium (arrangement): particles arranged irregularly / particles randomly arranged"),
      P("liquid sodium (separation): particles close together / particles touching")],
     base_leaf=True, base_state=DET, qtype="explanation",
     notes="Question paper lines 'solid sodium' and 'liquid sodium'. " + SAME, tests=[(["p1", "p2"], 2)])
cell(st, "2b_i", "2b", 2, 5, "2 (O₂) (1)\n2 (H₂O) (1)\n2",
     [P("blank before O₂: 2"), P("blank before H₂O: 2")], base_leaf=True, base_state=DET, qtype="equation",
     notes="CH₄ + 2O₂ → CO₂ + 2H₂O. " + "Each number scores only in its own blank.", tests=[(["p1"], 1)])
cell(st, "3c", "3", 2, 6, "decreases (rate) / slower (rate) (1)\nincreases (rate) faster (rate) (1)\n2",
     [P("decreasing the temperature: decreases (rate) / slower (rate)"),
      P("increasing the concentration of hydrochloric acid: increases (rate) / faster (rate)")],
     base_leaf=True, base_state=DET,
     notes="Question paper bullets: decreasing the temperature; increasing the concentration of hydrochloric acid. " + SAME +
           " The second row is printed 'increases (rate) faster (rate)' without the slash; either word scores.",
     tests=[(["p1"], 1)])
cell(st, "4c_iii", "4c", 1, 7, "basic (no mark alone)\nAND\nsodium is a metal (1)\n1",
     [P("basic AND sodium is a metal")], base_leaf=True, base_state="det leaf: 'no mark alone' condition left inside point text",
     qtype="explanation",
     notes="One mark needs both: the oxide is basic and the reason that sodium is a metal. 'basic' alone scores no mark.")
cell(st, "5b", "5", 2, 8, "potassium iodide (1)\npotassium bromide (1)\n2",
     [P("reactant blank (bromine + ...): potassium iodide"), P("product blank (iodine + ...): potassium bromide")],
     base_leaf=True, base_state=DET, qtype="equation",
     notes="Word equation: bromine + potassium iodide → iodine + potassium bromide. " + "Each name scores only in its own blank.",
     tests=[(["p1"], 1)])
cell(st, "5c_ii", "5c", 2, 8, "2 (NH₃) (1)\n3 (F₂) (1)\n2",
     [P("blank before NH₃: 2"), P("blank before F₂: 3")], base_leaf=True, base_state=DET, qtype="equation",
     notes="2NH₃ + 3F₂ → N₂ + 6HF. Each number scores only in its own blank.", tests=[(["p1"], 1)])
write(st)
