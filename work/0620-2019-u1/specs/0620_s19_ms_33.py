from ovl import P, S, B, cell, write
st = "0620_s19_ms_33"
DET = "det leaf: "
UNM = "det refusal: unmarked_rows (second row printed without its (1))"
cell(st, "2c_i", "2c", 2, 5, "2 (Fe) (1)\n3 (Cl2)",
     [P("blank before Fe: 2 (Fe)"), P("blank before Cl₂: 3 (Cl₂)")], qtype="equation", base_state=UNM,
     notes="Equation printed as '.....Fe + .....Cl₂ → Fe₂Cl₆' [2]. 1 mark for 2 in front of Fe and 1 mark for 3 in front of Cl₂; each "
           "scores only in its own blank. The mark scheme prints (1) only on the first row; the second row is the second mark of the "
           "2-mark tariff (print omission).",
     tests=[(["p1"], 1), (["p2"], 1)])
CT = [("chlorine", "more"), ("hydrogen", "more"), ("magnesium", "more"), ("oxygen", "more"), ("sodium", "more"),
      ("carbon", "less"), ("silicon", "less"), ("calcium", "less")]
cell(st, "3a_iii", "3a", 2, 5,
     "any two differences e.g.:\n• more chlorine / hydrogen / magnesium / oxygen / sodium in oceans than in biosphere ORA\n"
     "• less carbon / silicon / calcium in oceans ORA",
     [P(f"{w} {e} in oceans" + (" than in biosphere" if w == "more" else "") + " (or reverse argument)") for e, w in CT],
     qtype="comparison", base_leaf=True,
     base_state=DET + "each printed bullet (a list of elements) stored as one point, so two differences from the same bullet scored only 1",
     notes="Any two differences, 1 mark each, max 2 (question paper lines 1 and 2 are interchangeable). Each element named in the "
           "printed bullets is a separate difference: more chlorine / hydrogen / magnesium / oxygen / sodium in the oceans than in the "
           "biosphere, or less carbon / silicon / calcium in the oceans; the reverse argument (ORA, e.g. more carbon in the biosphere) "
           "is allowed. The printed list is examples ('e.g.').",
     tests=[(["p1", "p5"], 2), (["p6"], 1)])
cell(st, "3b_ii", "3b", 2, 5,
     "anhydrous copper(II) sulfate / white copper(II) sulfate (1)\nturns blue (1)\nOR\n"
     "anhydrous cobalt(II) chloride / blue cobalt(II) chloride (1)\nturns pink / red (1)",
     [P("test: anhydrous copper(II) sulfate / white copper(II) sulfate"), P("observations: turns blue"),
      P("test: anhydrous cobalt(II) chloride / blue cobalt(II) chloride"), P("observations: turns pink / red")],
     rule=B(S(1, 2), S(3, 4)), qtype="recall", base_leaf=True, base_state=DET + "labelled lines (test / observations) not named",
     notes="Two alternative tests (OR): copper(II) sulfate route or cobalt(II) chloride route; marks come from one route only, so the "
           "observation must belong to the test given. The question paper has labelled lines 'test' and 'observations'; each answer "
           "scores only on its own line.",
     tests=[(["p1", "p4"], 1), (["p3", "p4"], 2)])
cell(st, "4a", "4", 4, 6,
     "solid:\nparticles arranged regularly / particles ordered / lattice (1)\nparticles (only) vibrating (1)\ngas:\n"
     "particles arranged irregularly / particles randomly arranged (1)\n"
     "particles moving fast / particles moving randomly / particles moving in any direction (1)",
     [P("solid chlorine: particles arranged regularly / particles ordered / lattice"),
      P("solid chlorine: particles (only) vibrating"),
      P("chlorine gas: particles arranged irregularly / particles randomly arranged"),
      P("chlorine gas: particles moving fast / particles moving randomly / particles moving in any direction")],
     qtype="explanation", base_leaf=True, base_state=DET + "'solid:' / 'gas:' labels kept on only the first point of each pair",
     notes="The question paper has labelled lines 'solid chlorine' and 'chlorine gas'. Arrangement and motion for the solid score only on "
           "the solid chlorine line; arrangement and motion for the gas score only on the chlorine gas line.")
cell(st, "4d", "4", 2, 6, "10 (C) (1)\n16 (HCl)",
     [P("blank before C: 10 (C)"), P("blank before HCl: 16 (HCl)")], qtype="equation", base_state=UNM,
     notes="Equation printed as 'C₁₀H₁₆ + 8Cl₂ → .....C + .....HCl' [2]. 1 mark for 10 in front of C and 1 mark for 16 in front of HCl; "
           "each scores only in its own blank. The mark scheme prints (1) only on the first row; the second row is the second mark of the "
           "2-mark tariff (print omission).",
     tests=[(["p1"], 1), (["p2"], 1)])
cell(st, "5d_iii", "5d", 1, 7, "[drawing: displayed formula of ethanol, CH₃CH₂OH with all atoms and bonds shown] 1",
     [P("displayed formula of ethanol: two carbon atoms joined by a single C–C bond; one carbon has three C–H bonds, the other has two "
        "C–H bonds and a C–O bond, and the oxygen has an O–H bond (C₂H₅OH with all atoms and all bonds shown)")],
     qtype="diagram", base_leaf=True, base_state="det leaf: no answer points (the answer is a drawing)",
     notes="The mark scheme shows the displayed formula of ethanol as a drawing: H–C(H)(H)–C(H)(H)–O–H with every bond drawn, "
           "including the O–H bond. All atoms and all bonds must be shown.")
cell(st, "6c", "6", 2, 8, "161 (2)\nif 2 marks not scored 1 mark for O = (4 × 16) = 64 OR 1 mark for S = (1 × 32) = 32",
     [P("oxygen row: O = (4 × 16) = 64"), P("sulfur row: S = (1 × 32) = 32"), P("relative formula mass = 161", marks=2)],
     rule=B(S(1, 2, cap=1), 3), qtype="calculation", base_state="det refusal: unmarked_rows (fallback mark row with no mark beside it)",
     notes="Correct relative formula mass 161 scores 2. If 2 marks are not scored, 1 mark for either the oxygen row (4 × 16 = 64) or "
           "the sulfur row (1 × 32 = 32) in the table; max 1 for the rows.",
     tests=[(["p1"], 1), (["p1", "p2"], 1), (["p3"], 2)])
cell(st, "7c", "7", 3, 9, "aluminium (1)\nammonia (1)\nred AND blue (in correct spaces) (1)",
     [P("blank 1 (... foil): aluminium"), P("blank 2 (gas produced): ammonia"),
      P("blank 3 (damp ... litmus paper): red AND blank 4 (turns ...): blue (both in correct spaces)")],
     qtype="recall", base_leaf=True, base_state=DET + "sentence blanks not named",
     notes="Sentences: 'Aqueous sodium hydroxide and (1) foil are added... The (2) produced turns damp (3) litmus paper (4).' "
           "1 mark for aluminium in blank 1, 1 mark for ammonia in blank 2, and 1 mark only if red is in blank 3 AND blue is in blank 4. "
           "Each word scores only in its own blank.")
cell(st, "8b", "8", 2, 9, "bismuth < lead < zinc < chromium (2)\nif 2 marks not scored allow 1 mark for 1 consecutive pair reversed",
     [P("bismuth < lead < zinc < chromium (least reactive first)", marks=2),
      P("order with one consecutive pair reversed (lead < bismuth < zinc < chromium / bismuth < zinc < lead < chromium / "
        "bismuth < lead < chromium < zinc)")],
     rule=B(1, 2), qtype="recall", base_state="det refusal: unmarked_rows (fallback mark row with no mark beside it)",
     notes="Order least reactive to most reactive. Fully correct order scores 2. If 2 marks are not scored, allow 1 mark for an order "
           "that differs from the correct one only by one pair of neighbouring metals swapped.",
     tests=[(["p2"], 1)])
write(st)
