from ovl import P, S, B, cell, write
st = "0620_s19_ms_52"
DET = "det leaf: "
cell(st, "1d", "1", 3, 4,
     "M1 extrapolation of graph line shown 1\nM2 value from graph given 1\nM3 s 1",
     [P("M1 extrapolation of graph line shown"), P("M2 value from graph given"), P("M3 unit: s")],
     qtype="graph_read", base_leaf=True, base_state=DET + "M3 row 's' lost its meaning (the unit of the time read from the graph)",
     notes="M3 is for giving the unit of the deduced time, seconds (s).")
cell(st, "1f", "1", 3, 5,
     "apparatus: 1\nM1 gas syringe / measuring cylinder over water\n(must relate to measurements)\nmeasurements: 1\nM2 volume of gas\nM3 time 1",
     [P("apparatus: M1 gas syringe / measuring cylinder over water (must relate to measurements)"),
      P("measurements: M2 volume of gas"), P("measurements: M3 time")],
     qtype="explanation", base_leaf=True, base_state=DET + "labels split across points; no note on the labelled lines",
     notes="The question paper has labelled lines 'apparatus' and 'measurements'. M1 scores for the apparatus on the apparatus line, "
           "and only if the apparatus relates to the measurements stated (printed: must relate to measurements). "
           "M2 (volume of gas) and M3 (time) score on the measurements line.")
cell(st, "2i", "2", 3, 6,
     "iron(III) / Fe3+ 1\nammonium / NH4+ 1\nsulfate / SO42– 1\nFeNH4(SO4)2 scores all 3",
     [P("iron(III) / Fe³⁺"), P("ammonium / NH₄⁺"), P("sulfate / SO₄²⁻"), P("FeNH₄(SO₄)₂ (scores all 3)", marks=3)],
     rule=B(S(1, 2, 3), 4), qtype="recall", base_leaf=True,
     base_state=DET + "leaf marks 4 (should be 3, QP [3]); the 'FeNH4(SO4)2 scores all 3' row was stored as an extra 1-mark point",
     notes="1 mark for each ion. The formula FeNH₄(SO₄)₂ alone scores all 3 marks.",
     tests=[(["p1", "p2"], 2), (["p4"], 3), (["p1", "p4"], 3)])
cell(st, "3", None, 6, 7,
     "Any six points from: 6\nM1 crush / powder azurite / ore / lumps\nM2 using a suitable method e.g. pestle and / or mortar, hammer\n"
     "M3 heat | add (dilute) acid\nM4 in crucible / test-tube / boiling tube / etc. | suitable strong acid named\n"
     "M5 with carbon / coke / iron / zinc / aluminium / magnesium / CO / hydrogen | electrolysis (of solution) | add iron / zinc / magnesium / aluminium\n"
     "M6 reduction / redox / displacement | at negative electrode / cathode | displacement / redox\nM7 brown / pink (solid forms)",
     [P("M1 crush / powder azurite / ore / lumps"),
      P("M2 using a suitable method e.g. pestle and / or mortar, hammer"),
      P("heating route M3: heat"),
      P("heating route M4: in crucible / test-tube / boiling tube / etc."),
      P("heating route M5: with carbon / coke / iron / zinc / aluminium / magnesium / CO / hydrogen"),
      P("heating route M6: reduction / redox / displacement"),
      P("acid route M3: add (dilute) acid"),
      P("acid route M4: suitable strong acid named"),
      P("acid route (electrolysis) M5: electrolysis (of solution)"),
      P("acid route (electrolysis) M6: at negative electrode / cathode"),
      P("acid route (displacement) M5: add iron / zinc / magnesium / aluminium"),
      P("acid route (displacement) M6: displacement / redox"),
      P("M7 brown / pink (solid forms)")],
     rule=S(1, 2, B(S(3, 4, 5, 6), S(7, 8, B(S(9, 10), S(11, 12)))), 13, cap=6), qtype="explanation",
     base_state="det refusal: table_cells (M3-M6 printed as a table with alternative method columns)",
     notes="Any six of M1-M7. M1, M2 and M7 are common to all methods. M3-M6 are printed in alternative columns: "
           "heat the (crushed) azurite in a crucible/tube with a reducing agent (reduction); or add acid (named strong acid) "
           "and then either electrolyse the solution (copper at the cathode) or add a more reactive metal (displacement). "
           "M3-M6 score from one method only (the best one).",
     tests=[(["p1", "p2", "p3", "p4", "p5", "p6", "p13"], 6), (["p3", "p7", "p8"], 2), (["p7", "p8", "p9", "p10", "p11", "p12"], 4),
            (["p1", "p2", "p7", "p8", "p11", "p12"], 6)])
write(st)
