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
cell(st, "4a", "4", 1, 8, "C10H18O", [P("C₁₀H₁₈O")],
     notes="Printed C10H18O with the numbers as subscripts (and the charge as a superscript where shown); det had split them onto a second line.", tests=[(["p1"], 1)], base_leaf=True)
cell(st, "7c", "7", 1, 12, "chlorine / Cl2", [P("chlorine / Cl₂")],
     notes="Printed 'chlorine / Cl2' with 2 as a subscript; det had split it onto a second line.", tests=[(["p1"], 1)], base_leaf=True)
cell(st, "4h_i", "4h", 2, 9,
     "[drawn displayed formula of ethanol: H3C–CH2–O–H with every bond shown]\n2 carbons AND 1 OH group (1)\nall structure is correct (1)",
     [P("2 carbons AND 1 OH group: the displayed formula of ethanol shows two carbon atoms and one O–H group"),
      P("all structure is correct: displayed formula of ethanol with a C–C single bond, three H on the first carbon, two H and the O on the second carbon, and the O–H bond, all atoms and all bonds shown")],
     qtype="diagram", base_leaf=True,
     notes="The scheme prints a drawing of the displayed formula of ethanol with the two printed marks '2 carbons AND 1 OH group (1)' and 'all structure is correct (1)'; the points keep those words and describe what the drawing shows.",
     tests=[(["p1"], 1)])
cell(st, "5g", "5", 3, 11,
     "[drawn dot-and-cross diagram: [Na]+ with shells of 2 and 8 crosses; [F]– with shells of 2 and 8, the outer shell 7 dots and 1 cross]\nNa⁺ ion correct (1)\nF⁻ ion correct (1)\nboth charges are correct (1)",
     [P("Na⁺ ion correct: sodium ion drawn with shells of 2 and 8 electrons (no outer electron left)"),
      P("F⁻ ion correct: fluoride ion drawn with shells of 2 and 8 electrons, the outer shell of 8 including the one electron gained from sodium (7 dots and 1 cross)"),
      P("both charges are correct: + on the sodium ion and – on the fluoride ion")],
     qtype="diagram", base_state="det leaf: marking points with the drawing as captions only",
     notes="The scheme prints a dot-and-cross diagram of sodium fluoride with the three printed marks 'Na⁺ ion correct', 'F⁻ ion correct' and 'both charges are correct'; the points describe what the drawing shows for each.",
     tests=[(["p3"], 1)], base_leaf=True)
cell(st, "4h_ii", "4h", 3, 9, "steam (1)\n300 (°C) (1)\n60 (atm) (1)",
     [P("reactant: steam"), P("temperature: 300 (°C)"), P("pressure: 60 (atm)")],
     notes="QP 4(h)(ii): name the other reactant used with ethene and state the temperature and pressure; answer lines 'reactant', 'temperature ... °C' and 'pressure ... atm'. Each answer scores only on its own line.",
     base_state='det leaf: points not tied to the answer line they fill', tests=[(["p2"], 1), (["p3"], 1)], base_leaf=True)
cell(st, "5f_i", "5f", 2, 10, "colourless (1)\nto blue (1)",
     [P("from: colourless"), P("to: blue")],
     notes="QP 5(f)(i): state the colour change when sodium hydroxide is added to water containing thymolphthalein; answer line 'from ... to ...'. colourless scores only as the 'from' colour and blue only as the 'to' colour.",
     base_state="det leaf: the 'from' colour was not labelled", tests=[(["p1"], 1), (["p2"], 1)], base_leaf=True)
write(st)
