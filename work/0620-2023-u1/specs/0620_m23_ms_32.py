from ovl import P, S, B, cell, write
st = "0620_m23_ms_32"
cell(st, "4d", "4", 2, 6, "niobium < nickel < iron < magnesium (2)\n1 mark if one pair reversed",
     [P("niobium < nickel < iron < magnesium", 2), P("order with one pair reversed", 1)],
     rule=B(1, 2), notes="Correct order (2); 1 mark if one pair reversed.", tests=[(["p2"], 1)])
cell(st, "4e", "4", 2, 6, "411 (2)\nif 2 marks not scored 1 mark for P = (4 × 31) = 124",
     [P("411", 2), P("P = (4 × 31) = 124", 1)], qtype="calculation",
     rule=B(1, 2), notes="411 (2); if 2 marks not scored, 1 mark for P = (4 × 31) = 124.", tests=[(["p2"], 1)])
cell(st, "6a_iv", "6a", 2, 8,
     "1 mark each for any two of:\n• (when mixture is heated) water boils off first / water boils off before crotyl alcohol\n• (because) water has a lower boiling point / crotyl alcohol has a higher boiling point\n• water reaches the condenser first / water condenses first",
     [P("(when mixture is heated) water boils off first / water boils off before crotyl alcohol"),
      P("(because) water has a lower boiling point / crotyl alcohol has a higher boiling point"),
      P("water reaches the condenser first / water condenses first")],
     qtype="explanation", notes="1 mark each for any two of the three points.", tests=[(["p1", "p3"], 2)])
cell(st, "6b", "6", 2, 8,
     "1 mark each for any two of:\n• 25–35 °C (inclusive of these values)\n• anaerobic / absence of oxygen\n• yeast",
     [P("25–35 °C (inclusive of these values)"), P("anaerobic / absence of oxygen"), P("yeast")],
     notes="1 mark each for any two of the three conditions.", tests=[(["p2"], 1)])
cell(st, "7a_ii", "7a", 4, 9,
     "1 mark each for any four of:\nthe production of carbon monoxide\n• carbon burns in oxygen / air\n• to form carbon dioxide\n• carbon dioxide reduced by carbon / reacts with carbon to form carbon monoxide\nthe role of carbon monoxide\n• iron(III) oxide reduced by carbon monoxide\nthe role of calcium carbonate, added to the blast furnace\n• calcium carbonate decomposes to calcium oxide\n• calcium oxide reacts with impurities / silicon(IV) oxide (in iron ore)\n• slag formed / calcium silicate formed",
     [P("the production of carbon monoxide: carbon burns in oxygen / air"),
      P("the production of carbon monoxide: to form carbon dioxide"),
      P("the production of carbon monoxide: carbon dioxide reduced by carbon / reacts with carbon to form carbon monoxide"),
      P("the role of carbon monoxide: iron(III) oxide reduced by carbon monoxide"),
      P("the role of calcium carbonate, added to the blast furnace: calcium carbonate decomposes to calcium oxide"),
      P("the role of calcium carbonate, added to the blast furnace: calcium oxide reacts with impurities / silicon(IV) oxide (in iron ore)"),
      P("the role of calcium carbonate, added to the blast furnace: slag formed / calcium silicate formed")],
     qtype="explanation", notes="1 mark each for any four of the seven points (headings printed in italics are lead-ins, not marks).",
     tests=[(["p1", "p2", "p3"], 3)])
cell(st, "7a_iii", "7a", 2, 9, "arrangement: irregular / no (particular) arrangement (1)\nmotion: sliding over each other",
     [P("arrangement: irregular / no (particular) arrangement"), P("motion: sliding over each other")],
     notes="Two rows, 2 marks: 1 for arrangement, 1 for motion (the printed (1) after the motion row is missing; the 2-mark total gives it 1).",
     tests=[(["p1"], 1)])
cell(st, "7d_ii", "7d", 2, 10,
     "1 mark each for any 2 of:\n• evaporate to point of crystallisation / evaporate until saturated solution formed\n• leave to crystalise\n• filter off crystals / pick out crystals\n• dry with filter paper",
     [P("evaporate to point of crystallisation / evaporate until saturated solution formed"), P("leave to crystalise"),
      P("filter off crystals / pick out crystals"), P("dry with filter paper")],
     notes="1 mark each for any 2 of the four steps.", tests=[(["p4"], 1)])
cell(st, "6c", "6", 1, 8, "CnH2n", [P("CₙH₂ₙ")],
     notes="Printed CnH2n with the numbers and n terms as subscripts. The det parser had split the subscripts onto a second line; the formula is written inline with subscripts intact.", tests=[(["p1"], 1)], base_leaf=True)
write(st)
