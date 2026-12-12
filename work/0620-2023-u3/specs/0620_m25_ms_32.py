from ovl import P, S, B, cell, write
st = "0620_m25_ms_32"
cell(st, "2a", "2", 2, 6,
     "calcium > cobalt > tin > platinum (2)\nif 2 marks are not scored: 1 mark for 1 pair reversed (consecutive) OR\nplatinum > tin > cobalt > calcium",
     [P("calcium > cobalt > tin > platinum", 2), P("order with 1 pair reversed (consecutive)", 1),
      P("platinum > tin > cobalt > calcium", 1)],
     rule=B(1, 2, 3),
     notes="calcium > cobalt > tin > platinum (2); if 2 marks are not scored: 1 mark for 1 pair reversed (consecutive) OR the whole order reversed (platinum > tin > cobalt > calcium).",
     tests=[(["p2"], 1), (["p3"], 1)])
cell(st, "8d", "8", 2, 11, "60 (2)\nIf 2 marks are not scored 1 mark for H = (4 × 1) = 4 or O = (2 × 16) = 32",
     [P("60", 2), P("H = (4 × 1) = 4 or O = (2 × 16) = 32", 1)], qtype="calculation", rule=B(1, 2),
     notes="60 (2); if 2 marks are not scored, 1 mark for H = (4 × 1) = 4 or O = (2 × 16) = 32.", tests=[(["p2"], 1)])
write(st)
