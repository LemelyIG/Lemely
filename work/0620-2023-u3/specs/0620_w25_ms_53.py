from ovl import P, S, B, cell, write
st = "0620_w25_ms_53"
cell(st, "1b", "1", 4, 6,
     "M1 y-axis scale is linear, and points extend above half-way up the scale\nM2 AND M3 all points plotted correctly\nM4 best-fit line correctly drawn\n[Marks column prints 5]",
     [P("M1 y-axis scale is linear, and points extend above half-way up the scale"),
      P("M2 AND M3 all points plotted correctly", 2),
      P("M4 best-fit line correctly drawn")],
     qtype="graph_draw",
     notes="The mark scheme's Marks column prints 5, but the question paper gives 1(b) [4] and the scheme lists M1-M4 only (M2 AND M3 = 2 marks for all points plotted correctly); with 5 the scheme totals 41 against a paper max of 40. Encoded as 4 marks: M1 (1), M2+M3 all points plotted correctly (2), M4 (1).",
     tests=[(["p1", "p2", "p3"], 4), (["p2"], 2)], base_leaf=True)
B3 = ["colourless (when acid added)", "(becomes) green solution (after standing)", "effervescence"]
cell(st, "2b_i", "2b", 2, 7, "any two from:\n• " + "\n• ".join(B3), [P(b) for b in B3],
     notes="any two from the three, 1 mark each (det gave the points with no cap).",
     tests=[(["p1", "p2", "p3"], 2)], base_leaf=True)
M3 = ["MP1 find mass of duralumin", "MP2 add (dilute) nitric acid", "MP3 acid in excess", "MP4 heat/warm", "MP5 filter",
      "MP6 wash (the residue/solid/aluminium with distilled water) and dry the residue and then find the mass (of the aluminium)",
      "MP7 percentage aluminium = (mass of aluminium ÷ mass alloy) × 100"]
cell(st, "3", None, 6, 8, "any six from:\n" + "\n".join(M3), [P(m) for m in M3], qtype="explanation",
     notes="Plan: any six from MP1-MP7, 1 mark each, max 6 (det gave the points with no cap).",
     tests=[(["p1", "p2", "p3", "p4", "p5", "p6", "p7"], 6)], base_leaf=True)
cell(st, "2g", "2", 2, 8, 'M1 iron(III) / Fe³⁺ (1)\nM2 nitrate / NO₃⁻ (1)\nFe(NO3)3 = 2',
     [P('M1 iron(III) / Fe³⁺'), P('M2 nitrate / NO₃⁻'), P('Fe(NO₃)₃', 2)], rule=B(S(1, 2), 3),
     notes="The scheme prints the two ion marks (1 each) and then 'Fe(NO3)3 = 2': the correct formula alone scores both marks. Encoded as best(cation + anion, formula worth 2).",
     tests=[(["p3"], 2), (["p1"], 1), (["p2"], 1)], base_leaf=True)
write(st)
