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
write(st)
