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
cell(st, "7d_ii", "7d", 1, 10, "CnH2n+1OH", [P("CₙH₂ₙ₊₁OH")],
     notes="Printed CnH2n+1OH with the numbers and n terms as subscripts. The det parser had split the subscripts onto a second line; the formula is written inline with subscripts intact.", tests=[(["p1"], 1)], base_leaf=True)
cell(st, "4c", "4", 4, 8, "solid tin\nseparation: touching / close together (1)\nmotion: vibrating (1)\nliquid tin\nseparation: close together (1)\nmotion: sliding (over each other) OR moving over each other (1)",
     [P("solid tin: separation: touching / close together"), P("solid tin: motion: vibrating"), P("liquid tin: separation: close together"), P("liquid tin: motion: sliding (over each other) OR moving over each other")],
     notes="Two state headings (solid tin / liquid tin) each govern two printed rows; the heading is repeated on every row it governs so an answer for the wrong state does not score.",
     tests=[(["p1", "p2", "p3", "p4"], 4), (["p3"], 1)], base_leaf=True)
cell(st, "7a_iii", "7a", 2, 9, 'orange (1)\ncolourless (1)',
     [P("from: orange"), P("to: colourless")],
     notes="QP 7(a)(iii): describe the colour change when excess fumaric acid is added to aqueous bromine; answer line 'from ... to ...'. orange scores only as the 'from' colour and colourless only as the 'to' colour.",
     base_state='det leaf: points not tied to the answer line they fill', tests=[(["p1"], 1), (["p2"], 1)], base_leaf=True)

cell(st, "8c_i", "8c", 2, 10, "protons: 30 (1)\nelectrons: 37 (1)",
     [P("number of protons: 30"), P("number of neutrons: 37")],
     notes="QP 8(c)(i): deduce the number of protons and neutrons in the zinc ion ⁶⁷₃₀Zn²⁺; answer lines 'number of protons' and 'number of neutrons'. The scheme prints the second line as 'electrons: 37', a misprint: 37 is the neutron number (67 − 30); the ion has 28 electrons.",
     base_state="det leaf: copied the scheme's misprinted 'electrons' label", tests=[(["p1"], 1), (["p2"], 1)], base_leaf=True)
write(st)
