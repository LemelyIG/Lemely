from ovl import P, S, B, cell, write
st = "0620_w23_ms_32"
cell(st, "2a", "2", 2, 6,
     "one mark each for any two of:\n• does not have a fixed composition\n• the properties of a mixture are those of the substances present\n• can be separated (into its components by physical means)\n• (components) are not chemically combined",
     [P("does not have a fixed composition"), P("the properties of a mixture are those of the substances present"),
      P("can be separated (into its components by physical means)"), P("(components) are not chemically combined")],
     notes="One mark each for any two of the four.", tests=[(["p4"], 1)])
cell(st, "4a", "4", 2, 7,
     "one mark each for any two of:\n• has a definite shape / does not take the shape of the container\n• has a definite volume / fixed volume\n• does not spread over surface / does not flow",
     [P("has a definite shape / does not take the shape of the container"), P("has a definite volume / fixed volume"),
      P("does not spread over surface / does not flow")],
     notes="One mark each for any two of the three properties.", tests=[(["p2"], 1)])
cell(st, "5d", "5", 2, 9, "mercury < tin < iron < strontium (2)\nif two marks not scored, one mark if one pair reversed (consecutive)",
     [P("mercury < tin < iron < strontium", 2), P("order with one pair reversed (consecutive)", 1)],
     rule=B(1, 2), notes="mercury < tin < iron < strontium (2); if two marks not scored, one mark if one pair reversed (consecutive).",
     tests=[(["p2"], 1)])
cell(st, "7b", "7", 2, 10, "150 (2)\nif two marks not scored, one mark for H = (6 × 1) = 6 OR O = (6 × 16) = 96",
     [P("150", 2), P("H = (6 × 1) = 6 OR O = (6 × 16) = 96", 1)], qtype="calculation", rule=B(1, 2),
     notes="150 (2); if two marks not scored, one mark for H = (6 × 1) = 6 OR O = (6 × 16) = 96.", tests=[(["p2"], 1)])
cell(st, "7d_iii", "7d", 2, 10, "one mark each for any two of:\n• 300 °C\n• 6000 kPa / 60 atm\n• (acid) catalyst",
     [P("300 °C"), P("6000 kPa / 60 atm"), P("(acid) catalyst")],
     notes="One mark each for any two of the three conditions.", tests=[(["p3"], 1)])
write(st)
