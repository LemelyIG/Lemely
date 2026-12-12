from ovl import P, S, B, cell, write
st = "0620_s19_ms_31"
DET = "det leaf: "
cell(st, "2b", "2", 2, 4, "2 (C) (1)\nO2 (1)",
     [P("blank before C: 2 (C)"), P("second blank (other reactant): O₂")], qtype="equation", base_leaf=True,
     base_state=DET + "equation blanks not named",
     notes="Equation printed as '....C + ..... → 2CO'. 1 mark for 2 in the blank before C and 1 mark for O₂ in the second blank; "
           "each answer scores only in its own blank.")
cell(st, "4a", "4", 4, 6,
     "solid:\nparticles touching / particles close together (1)\nparticles (only) vibrating / not moving from place to place (1)\n"
     "gas:\nparticles far apart (1)\nparticles moving fast / particles moving randomly / particles moving in any direction (1)",
     [P("solid iodine: particles touching / particles close together"),
      P("solid iodine: particles (only) vibrating / not moving from place to place"),
      P("iodine gas: particles far apart"),
      P("iodine gas: particles moving fast / particles moving randomly / particles moving in any direction")],
     qtype="explanation", base_leaf=True, base_state=DET + "'solid:' / 'gas:' labels kept on only the first point of each pair",
     notes="The question paper has labelled lines 'solid iodine' and 'iodine gas'. Separation and motion for the solid score only on "
           "the solid iodine line; separation and motion for the gas score only on the iodine gas line.")
cell(st, "4d_i", "4d", 2, 6, "2 (Na2S2O3) (1)\n2 (NaI) (1)",
     [P("blank before Na₂S₂O₃: 2 (Na₂S₂O₃)"), P("blank before NaI: 2 (NaI)")], qtype="equation", base_leaf=True,
     base_state=DET + "equation blanks not named",
     notes="Equation printed as '.....Na₂S₂O₃ + I₂ → Na₂S₄O₆ + .....NaI'. 1 mark for 2 in front of Na₂S₂O₃ and 1 mark for 2 in front "
           "of NaI; each scores only in its own blank.")
cell(st, "4e", "4", 2, 6, "add (acidified aqueous) silver nitrate (1)\nyellow precipitate (1)",
     [P("test: add (acidified aqueous) silver nitrate"), P("observations: yellow precipitate")], qtype="recall", base_leaf=True,
     base_state=DET + "labelled lines (test / observations) not named",
     notes="The question paper has labelled lines 'test' and 'observations'; each answer scores only on its own line.")
cell(st, "5a_ii", "5a", 1, 7, "[drawing: displayed formula of ethene, H₂C=CH₂ with all atoms and bonds shown] 1",
     [P("displayed formula of ethene: two carbon atoms joined by a double bond (C=C), each carbon atom joined to two hydrogen atoms "
        "by single bonds (C₂H₄ with all atoms and all bonds shown)")],
     qtype="diagram", base_leaf=True, base_state="det leaf: no answer points (the answer is a drawing)",
     notes="The mark scheme shows the displayed formula of ethene as a drawing: H₂C=CH₂ with the C=C double bond and four C–H single "
           "bonds all drawn. All atoms and all bonds must be shown.")
cell(st, "6c", "6", 2, 8,
     "160 (2 marks)\nif 2 marks not scored 1 mark for S = (1 × 32) = 32 OR O (= 4 × 16) = 64",
     [P("sulfur row: S = (1 × 32) = 32"), P("oxygen row: O (= 4 × 16) = 64"), P("relative formula mass = 160", marks=2)],
     rule=B(S(1, 2, cap=1), 3), qtype="calculation",
     base_state="det refusal: unmarked_rows (fallback mark row with no mark beside it)",
     notes="Correct relative formula mass 160 scores 2. If 2 marks are not scored, 1 mark for either the sulfur row (1 × 32 = 32) "
           "or the oxygen row (4 × 16 = 64) in the table; max 1 for the rows.",
     tests=[(["p1"], 1), (["p1", "p2"], 1), (["p3"], 2)])
cell(st, "8d", "8", 2, 10,
     "tungsten < nickel < iron < magnesium (2)\nif 2 marks not scored 1 mark for one consecutive pair reversed",
     [P("tungsten < nickel < iron < magnesium (least reactive first)", marks=2),
      P("order with one consecutive pair reversed (nickel < tungsten < iron < magnesium / tungsten < iron < nickel < magnesium / "
        "tungsten < nickel < magnesium < iron)")],
     rule=B(1, 2), qtype="recall",
     base_state="det refusal: unmarked_rows (fallback mark row with no mark beside it)",
     notes="Order least reactive to most reactive. Fully correct order scores 2. If 2 marks are not scored, 1 mark for an order that "
           "differs from the correct one only by one pair of neighbouring metals swapped.",
     tests=[(["p2"], 1)])
write(st)
