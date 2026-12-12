from ovl import P, S, B, cell, write
st = "0620_w23_ms_31"
cell(st, "4a", "4", 2, 7,
     "1 mark each for any two of:\n• has a definite volume / fixed volume\n• takes the shape of its container\n• flows over a surface / can be poured over a surface",
     [P("has a definite volume / fixed volume"), P("takes the shape of its container"),
      P("flows over a surface / can be poured over a surface")],
     notes="1 mark each for any two of the three properties.", tests=[(["p3"], 1)])
cell(st, "5d", "5", 2, 9, "mercury < tin < iron < magnesium (2)\n1 mark if one pair reversed",
     [P("mercury < tin < iron < magnesium", 2), P("order with one pair reversed", 1)],
     rule=B(1, 2), notes="mercury < tin < iron < magnesium (2); 1 mark if one pair reversed.", tests=[(["p2"], 1)])
cell(st, "7b_i", "7b", 2, 10, "72 (2)\nIf 2 marks not scored 1 mark for H = (4 × 1) =4 OR O = (2 × 16) = 32",
     [P("72", 2), P("H = (4 × 1) = 4 OR O = (2 × 16) = 32", 1)], qtype="calculation", rule=B(1, 2),
     notes="72 (2); if 2 marks not scored, 1 mark for H = (4 × 1) = 4 OR O = (2 × 16) = 32.", tests=[(["p2"], 1)])
cell(st, "4c", "4", 4, 8, "liquid bromine:\narrangement: irregular / no (particular) arrangement (1)\nmotion: sliding / moving (over each other) (1)\nbromine gas:\narrangement: irregular / no (particular) arrangement (1)\nmotion: fast / rapid / move everywhere (1)",
     [P("liquid bromine: arrangement: irregular / no (particular) arrangement"), P("liquid bromine: motion: sliding / moving (over each other)"), P("bromine gas: arrangement: irregular / no (particular) arrangement"), P("bromine gas: motion: fast / rapid / move everywhere")],
     notes="Two state headings (liquid bromine / bromine gas) each govern two printed rows; the heading is repeated on every row it governs so an answer for the wrong state does not score.",
     tests=[(["p1", "p2", "p3", "p4"], 4), (["p3"], 1)], base_leaf=True)
cell(st, "8c", "8", 2, 11, "protons: 35 (1)\nelectrons: 44 (1)",
     [P("number of protons: 35"), P("number of neutrons: 44")],
     notes="QP 8(c): deduce the number of protons and neutrons in the bromide ion shown; answer lines 'number of protons' and 'number of neutrons'. The scheme prints the second line as 'electrons: 44', a misprint: 44 is the neutron number (79 − 35); the ion has 36 electrons.",
     base_state="det leaf: copied the scheme's misprinted 'electrons' label", tests=[(["p1"], 1), (["p2"], 1)], base_leaf=True)
write(st)
