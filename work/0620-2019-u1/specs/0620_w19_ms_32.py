from ovl import P, S, B, cell, write
st = "0620_w19_ms_32"
DET = "det leaf: labelled answer lines lost their labels"
SAME = "Each answer scores only on its own labelled line."

# ---- refused / missing cells ----
FD = ["(flask attached to) condenser", "(fractionating) column", "heat the flask / heat the mixture",
      "idea of different boiling points (of materials in flask)", "ethanol evaporates",
      "different compounds reach the condenser at different times / ethanol collects first in (collection) flask",
      "ethanol turns to liquid (in condenser)", "solids / plant material remain in flask"]
cell(st, "2e", "2", 4, 5, "1 mark each for any four of:\n• " + "\n• ".join(FD) + "\n4", [P(x) for x in FD], qtype="explanation",
     notes="1 mark each for any four of the eight points, max 4.", tests=[(["p1", "p2"], 2)])
cell(st, "4c", "4", 2, 7, "copper < iron < samarium < sodium (2)\nif 2 marks not scored allow 1 mark for 1 consecutive pair reversed 2",
     [P("least reactive → most reactive: copper < iron < samarium < sodium", marks=2),
      P("one consecutive pair reversed: iron < copper < samarium < sodium"),
      P("one consecutive pair reversed: copper < samarium < iron < sodium"),
      P("one consecutive pair reversed: copper < iron < sodium < samarium")],
     rule=B(1, 2, 3, 4), qtype="recall",
     notes="Order from least reactive (first) to most reactive. Fully correct order = 2. If 2 marks not scored, 1 mark for an order "
           "with exactly one consecutive pair reversed (the three possible such orders are listed).",
     tests=[(["p3"], 1)])
cell(st, "5d", "5", 2, 8, "147 (2)\nIf 2 marks not scored: 1 mark for 4 × 1 OR 4 (for H) OR 2 × 35.5 OR 71 for Cl 2",
     [P("relative molecular mass = 147", marks=2), P("hydrogen row: 4 × 1 OR 4"), P("chlorine row: 2 × 35.5 OR 71")],
     rule=B(1, S(2, 3, cap=1)), qtype="calculation",
     notes="Correct answer 147 scores 2. If 2 marks not scored, 1 mark for the hydrogen working (4 × 1 or 4) or the chlorine "
           "working (2 × 35.5 or 71); max 1 from the working.",
     tests=[(["p2", "p3"], 1), (["p2"], 1)])
cell(st, "6a_i", "6a", 1, 9, "pH 9 1", [P("pH 9")],
     notes="The scheme prints the part number as '6(a)(i)i' (misprint for 6(a)(i)). Circle the correct answer: pH 9.",
     base_state="det: part 6(a)(i) misprinted '6(a)(i)i' so det emitted 6a as an empty leaf")
KIN = ["evaporation / molecules escape from surface of ammonia", "diffusion", "molecules in (constant) movement / molecules collide",
       "(movement of) molecules is random / in every direction", "molecules spread out / molecules mix",
       "(molecules spread) from higher concentration to lower concentration",
       "(smell occurs when) molecules hit (the sensory cells in) the nose"]
cell(st, "6a_ii", "6a", 3, 9, "1 mark each for any three of:\n• " + "\n• ".join(KIN) + "\n3", [P(k) for k in KIN], qtype="explanation",
     notes="1 mark each for any three of the seven points, max 3.", tests=[(["p1", "p2"], 2)])
cell(st, "7c", "7", 2, 10, "(B), A, E, C, D, F (2)\nIf 2 marks not scored: 1 mark for 1 consecutive pair reversed 2",
     [P("order: (B), A, E, C, D, F", marks=2),
      P("one consecutive pair reversed: (B), E, A, C, D, F"), P("one consecutive pair reversed: (B), A, C, E, D, F"),
      P("one consecutive pair reversed: (B), A, E, D, C, F"), P("one consecutive pair reversed: (B), A, E, C, F, D")],
     rule=B(1, 2, 3, 4, 5), qtype="recall",
     notes="B is given first on the question paper. Fully correct order = 2. If 2 marks not scored, 1 mark for an order with exactly "
           "one consecutive pair reversed (the four possible such orders after the given B are listed).",
     tests=[(["p2"], 1)])
PROPS = ["conducts electricity / conducts heat", "malleable", "ductile", "shiny / lustrous"]
cell(st, "7d_i", "7d", 3, 10, "1 mark each for any three of:\n• " + "\n• ".join(PROPS) + "\n3", [P(x) for x in PROPS],
     notes="1 mark each for any three of the four properties, max 3 (question paper lines 1, 2, 3 are interchangeable).",
     tests=[(["p1", "p2"], 2)])

# ---- det leaves corrected ----
cell(st, "1b_ii", "1b", 4, 4,
     "liquid:\nparticles sliding over each other / particles moving slower than in gas (1)\nparticles close together / particles touching (1)\n"
     "gas:\nparticles moving rapidly / particles moving randomly (1)\nparticles far apart (1)\n4",
     [P("liquid mercury (motion): particles sliding over each other / particles moving slower than in gas"),
      P("liquid mercury (separation): particles close together / particles touching"),
      P("mercury gas (motion): particles moving rapidly / particles moving randomly"),
      P("mercury gas (separation): particles far apart")],
     base_leaf=True, base_state=DET, qtype="explanation",
     notes="Question paper lines 'liquid mercury' and 'mercury gas'. " + SAME, tests=[(["p1", "p2"], 2)])
cell(st, "2b_i", "2b", 2, 5, "4 (H₂) (1)\n2 (H₂O) (1)\n2",
     [P("blank before H₂: 4"), P("blank before H₂O: 2")], base_leaf=True, base_state=DET, qtype="equation",
     notes="CO₂ + 4H₂ → CH₄ + 2H₂O. Each number scores only in its own blank.", tests=[(["p1"], 1)])
cell(st, "6b_iv", "6b", 1, 9, "acidic oxide (no mark alone)\nAND\nnitrogen is a non-metal 1",
     [P("acidic oxide AND nitrogen is a non-metal")], base_leaf=True,
     base_state="det leaf: 'no mark alone' condition left inside point text", qtype="explanation",
     notes="One mark needs both: acidic oxide and the reason that nitrogen is a non-metal. 'acidic oxide' alone scores no mark.")
cell(st, "7a_i", "7a", 2, 10, "positive electrode: chlorine / Cl₂ (1)\nnegative electrode: hydrogen / H₂ (1)\n2",
     [P("positive electrode: chlorine / Cl₂"), P("negative electrode: hydrogen / H₂")], base_leaf=True,
     base_state="det leaf: formulae without subscripts", notes=SAME, tests=[(["p1"], 1)])
cell(st, "7b", "7", 2, 10, "(hydrochloric acid + zinc) → zinc chloride (1) + hydrogen (1) 2",
     [P("product: zinc chloride"), P("product: hydrogen")], base_leaf=True,
     base_state="det leaf: second point kept the '+' sign of the equation", qtype="equation",
     notes="Word equation zinc + hydrochloric acid → zinc chloride + hydrogen. The two product blanks are interchangeable.",
     tests=[(["p1"], 1)])
cell(st, "7d_ii", "7d", 2, 10,
     "(alloy is) harder / more durable / more resistant to wear ORA for copper (1)\n(alloy is) stronger ORA for copper\n"
     "(alloy is) more resistant to corrosion ORA for copper (1)\n2",
     [P("(alloy is) harder / more durable / more resistant to wear ORA for copper", accept=["the reverse argument stated for pure copper (ORA)"]),
      P("(alloy is) stronger ORA for copper", accept=["the reverse argument stated for pure copper (ORA)"]),
      P("(alloy is) more resistant to corrosion ORA for copper", accept=["the reverse argument stated for pure copper (ORA)"])],
     rule=S(1, B(2, 3)),
     base_leaf=True, base_state="det leaf: unmarked 'stronger' line merged into the corrosion point", qtype="comparison",
     notes="Two marks. The scheme prints two blocks: 'harder / more durable / more resistant to wear' (1), then, after a gap, "
           "'stronger' and 'more resistant to corrosion' on two lines sharing one (1). Read as printed: 1 mark for the first block "
           "and 1 mark for either line of the second block, so 'stronger' and 'more resistant to corrosion' together score 1. "
           "'ORA for copper' = the opposite statement made about pure copper is accepted.",
     tests=[(["p2", "p3"], 1), (["p1", "p2"], 2)],
     doubts=["'stronger' line has no (1) of its own; read as sharing the corrosion line's mark (layout groups them)"])
write(st)
