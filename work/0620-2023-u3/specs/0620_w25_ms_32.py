from ovl import P, S, B, cell, write
st = "0620_w25_ms_32"
TB = "det refusal: table_cells (the answer is a grid)"
cell(st, "2a", "2", 2, 7,
     "table:\nnumber of electrons | 36\nnumber of neutrons | 48",
     [P("number of electrons 36 and number of neutrons 48", 2)],
     qtype="table",
     notes="Table with one 2-mark tariff and no per-row marker or partial credit printed: one all-or-nothing point worth 2 (electrons 36; neutrons 48).",
     tests=[(["p1"], 2)], base_state=TB)
cell(st, "2b", "2", 2, 7,
     "table: change | effect on the volume of krypton\ntemperature is decreased | decreases\npressure is increased | decreases",
     [P("temperature is decreased: decreases; pressure is increased: decreases", 2)],
     qtype="table",
     notes="Table with one 2-mark tariff and no per-row marker or partial credit printed: one all-or-nothing point worth 2 (temperature decreased: volume decreases; pressure increased: volume decreases).",
     tests=[(["p1"], 2)], base_state=TB)
cell(st, "7f", "7", 2, 12,
     "lines drawn:\naqueous MgCl₂ – MgCl₂ dissolved in water\nanhydrous MgCl₂ – solid MgCl₂ containing no water\nhydrated MgCl₂ – solid MgCl₂ chemically combined with water",
     [P("aqueous MgCl₂ – MgCl₂ dissolved in water; anhydrous MgCl₂ – solid MgCl₂ containing no water; hydrated MgCl₂ – solid MgCl₂ chemically combined with water", 2)],
     qtype="table",
     notes="Matching lines with one 2-mark tariff and no per-line marker or partial credit printed: one all-or-nothing point worth 2.",
     tests=[(["p1"], 2)], base_state=TB)
A3 = ["moves", "floats", "melts / turns into a sphere/ball", "effervescence/bubbles/fizzing", "pops / explodes",
      "(yellow-orange) flame", "solid gets smaller / disappears",
      "gets hot / temperature rise / heat produced / temperature (becomes) high(er)"]
cell(st, "5d_i", "5d", 3, 10, "any 3 from:\n• " + "\n• ".join(A3), [P(a) for a in A3],
     notes="any 3 from the eight, 1 mark each (det gave the points with no cap).",
     tests=[(["p1", "p2", "p3", "p4"], 3)], base_leaf=True)
write(st)
