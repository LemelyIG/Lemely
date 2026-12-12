from ovl import P, S, B, cell, write
st = "0620_s25_ms_32"
TB = "det refusal: table_cells (the answer is a grid)"
cell(st, "3a_ii", "3a", 3, 8,
     "table: rows ³¹₁₅P and ³²₁₅P; columns protons / neutrons / electrons\n³¹₁₅P: 15 | 16 | 15\n³²₁₅P: 15 | 17 | 15\n(1) under each column",
     [P("protons: 15 (for ³¹₁₅P) and 15 (for ³²₁₅P)"), P("neutrons: 16 (for ³¹₁₅P) and 17 (for ³²₁₅P)"),
      P("electrons: 15 (for ³¹₁₅P) and 15 (for ³²₁₅P)")],
     qtype="table", notes="One mark per column of the table, both rows correct: protons 15, 15; neutrons 16, 17; electrons 15, 15.",
     tests=[(["p2"], 1)], base_state=TB)
HOW = ["petroleum is heated / vapourised / evaporated",
       "fractionating column has a temperature gradient / column is hot at bottom and cold at top",
       "fractions condense (when they get to their boiling points)", "fractions are piped off as liquids"]
cell(st, "4a_ii", "4a", 4, 9,
     "separation technique: fractional distillation (1)\nhow it works: (1 mark for any 2 points) (2)\n• " + "\n• ".join(HOW) + "\nproperty: have different boiling points (1) ('different' underlined)",
     [P("separation technique: fractional distillation"),
      P("how it works: all four of: " + "; ".join(HOW), 2),
      P("how it works: any two or three of: " + "; ".join(HOW), 1),
      P("property: have different boiling points", underlined_required=["different"])],
     rule=S(1, B(2, 3), 4), qtype="explanation",
     notes="separation technique: fractional distillation (1). How it works: 1 mark for any 2 of the four points (petroleum heated / vapourised; "
           "column has a temperature gradient, hot at bottom and cold at top; fractions condense at their boiling points; fractions piped off as liquids), "
           "so all four = 2 and two or three = 1 (credit the 2-mark or the 1-mark point, not both). Property: have different boiling points (1), 'different' underlined.",
     tests=[(["p2", "p3"], 2), (["p3"], 1), (["p1", "p3", "p4"], 3)])
cell(st, "4a_iii", "4a", 2, 9,
     "kerosene – jet fuel\nbitumen – making roads\ngasoline – fuel for cars\nAll 3 correct = 2 marks\n1 correct = 1 mark",
     [P("all three correct: kerosene – jet fuel; bitumen – making roads; gasoline – fuel for cars", 2),
      P("one or two of: kerosene – jet fuel; bitumen – making roads; gasoline – fuel for cars", 1)],
     rule=B(1, 2), notes="All 3 pairings correct = 2 marks; 1 correct = 1 mark (credit the 2-mark or the 1-mark point, not both).",
     tests=[(["p2"], 1)])
cell(st, "4b_ii", "4b", 2, 10,
     "1 mark for any 2 points:\n• high temperature / 300 (°C)\n• high pressure / 6000 kPa / 60 atm\n• acid catalyst ('acid' underlined)",
     [P("high temperature / 300 (°C)"), P("high pressure / 6000 kPa / 60 atm"), P("acid catalyst", underlined_required=["acid"])],
     notes="Two conditions, 1 mark each for any 2 of the three. The scheme prints '1 mark for any 2 points' on a 2-mark cell (the question asks for two conditions, [2]); read as 1 mark each, the only reading that reaches the cell's 2 marks.",
     tests=[(["p3"], 1)])
cell(st, "5a_iii", "5a", 2, 10,
     "1 mark each for any 2 of:\n• evaporate to point of crystallisation OR evaporate until saturated solution is formed OR heat until crystals just appear ('point of crystallisation', 'saturated', 'crystals just', 'appear' underlined)\n• filter off crystals / pick out crystals\n• dry with filter paper",
     [P("evaporate to point of crystallisation OR evaporate until saturated solution is formed OR heat until crystals just appear",
        underlined_required=["point of crystallisation", "saturated", "crystals just", "appear"]),
      P("filter off crystals / pick out crystals"), P("dry with filter paper")],
     qtype="explanation", notes="1 mark each for any 2 of the three.", tests=[(["p2"], 1)])
cell(st, "6a_ii", "6a", 2, 11,
     "1 mark each for any two of:\n• decrease temperature\n• decrease concentration (of acid)\n• decrease (surface) area of metal / larger pieces of metal",
     [P("decrease temperature"), P("decrease concentration (of acid)"), P("decrease (surface) area of metal / larger pieces of metal")],
     notes="1 mark each for any two of the three.", tests=[(["p3"], 1)])
cell(st, "7b", "7", 1, 11, "⇌", [P("⇌")], notes="The reversible-reaction sign ⇌.",
     base_state="det refusal: other (the answer is the single symbol ⇌)")
cell(st, "8a", "8", 2, 12,
     "addition of carbon – to remove tastes / odours\nsedimentation – to remove solids\nchlorination – to kill microbes\nall 3 correct = 2 marks\n1 correct = 1 mark",
     [P("all three correct: addition of carbon – to remove tastes / odours; sedimentation – to remove solids; chlorination – to kill microbes", 2),
      P("one or two of: addition of carbon – to remove tastes / odours; sedimentation – to remove solids; chlorination – to kill microbes", 1)],
     rule=B(1, 2), notes="All 3 pairings correct = 2 marks; 1 correct = 1 mark (credit the 2-mark or the 1-mark point, not both).",
     tests=[(["p2"], 1)])
cell(st, "4b_i", "4b", 2, 9,
     "[drawn displayed formula of ethanol: H3C–CH2–O–H with every bond shown]\nwhole molecule correct = 2 marks\nno covalent bond between O-H = 1 mark",
     [P("whole molecule correct: displayed formula of ethanol with a C–C single bond, three H on the first carbon, two H and the O on the second carbon, and the O–H bond, all atoms and all bonds shown", 2),
      P("no covalent bond between O-H: the displayed formula of ethanol is otherwise correct but the O–H bond is not drawn", 1)],
     rule=B(1, 2), qtype="diagram", base_state="det refusal: unmarked_rows (the answer is a drawn structure)",
     notes="The scheme prints a drawing of the displayed formula of ethanol with 'whole molecule correct = 2 marks' and 'no covalent bond between O-H = 1 mark'; the points keep those words and describe the drawing. Credit one of the two, not both.",
     tests=[(["p2"], 1), (["p1", "p2"], 2)])
cell(st, "3c", "3", 2, 8, "Ca = (3 × 40) = 120 OR P = (2 × 31) = 62 (1)\n310 (1)",
     [P("310", 2), P("Ca = (3 × 40) = 120 OR P = (2 × 31) = 62")], rule=B(1, 2), qtype="calculation",
     notes="Calculation: the correct answer 310 scores 2 with or without working; otherwise 1 for either working step (120 for Ca or 62 for P).",
     tests=[(["p2"], 1)], base_leaf=True)
write(st)
