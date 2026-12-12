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
cell(st, "4e_i", "4e", 1, 9, "C6H10O3", [P("C₆H₁₀O₃")],
     notes="Printed C6H10O3 with the numbers as subscripts (and the charge as a superscript where shown); det had split them onto a second line.", tests=[(["p1"], 1)], base_leaf=True)
cell(st, "4c", "4", 1, 9,
     "[drawn displayed formula of ethane: two carbons joined by a C–C single bond, each with three H, every bond shown]",
     [P("displayed formula of ethane: two carbon atoms joined by a C–C single bond, each carbon bonded to three H atoms, all bonds shown")],
     qtype="diagram", base_leaf=True, cls="C11", base_state="det leaf with no answer points: the printed answer is a drawn structure",
     notes="The scheme prints only a drawing of the displayed formula of ethane, every bond drawn; the point describes that drawing.")
A = ["25–35 °C (inclusive)", "anaerobic / absence of oxygen", "yeast"]
cell(st, "4d_i", "4d", 2, 9, "any two of:\n• " + "\n• ".join(A), [P(a) for a in A],
     notes="any two of the three, 1 mark each (det gave the points with no cap).", tests=[(["p1", "p2", "p3"], 2)], base_leaf=True)
write(st)
