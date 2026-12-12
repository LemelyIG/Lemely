from ovl import P, S, B, cell, write
st = "0620_s25_ms_31"
cell(st, "3a_ii", "3a", 3, 8,
     "table: rows ³³₁₆S and ³⁶₁₆S; columns protons / neutrons / electrons\n³³₁₆S: 16 | 17 | 16\n³⁶₁₆S: 16 | 20 | 16\n(1) under each column",
     [P("protons: 16 (for ³³₁₆S) and 16 (for ³⁶₁₆S)"), P("neutrons: 17 (for ³³₁₆S) and 20 (for ³⁶₁₆S)"),
      P("electrons: 16 (for ³³₁₆S) and 16 (for ³⁶₁₆S)")],
     qtype="table", notes="One mark per column of the table, both rows correct: protons 16, 16; neutrons 17, 20; electrons 16, 16.",
     tests=[(["p2"], 1)], cls="C10", base_state="det refusal: table_cells (the answer is a grid)")
cell(st, "5a_ii", "5a", 2, 10,
     "1 mark each for any two of:\nincrease temperature (1)\nadd a catalyst (1)\nincrease (surface) area of metal / smaller pieces of metal (1)",
     [P("increase temperature"), P("add a catalyst"), P("increase (surface) area of metal / smaller pieces of metal")],
     notes="1 mark each for any two of the three.", tests=[(["p3"], 1)])
write(st)
