from ovl import P, S, B, cell, write
st = "0620_w23_ms_33"
cell(st, "2a", "2", 2, 5,
     "one mark each for any two of:\n• (substance containing) atoms / ions of two or more (different) elements\n• (atoms) bonded / chemically combined\n• cannot be separated (into its components by physical means)",
     [P("(substance containing) atoms / ions of two or more (different) elements"), P("(atoms) bonded / chemically combined"),
      P("cannot be separated (into its components by physical means)")],
     notes="One mark each for any two of the three.", tests=[(["p3"], 1)])
cell(st, "4a", "4", 2, 7,
     "one mark each for any two of:\n• does not have a definite shape / takes the shape of the container\n• does not have a definite volume / does not have a fixed volume\n• spreads everywhere / flows everywhere\n• can be compressed (easily)",
     [P("does not have a definite shape / takes the shape of the container"),
      P("does not have a definite volume / does not have a fixed volume"), P("spreads everywhere / flows everywhere"),
      P("can be compressed (easily)")],
     notes="One mark each for any two of the four properties.", tests=[(["p4"], 1)])
cell(st, "5d", "5", 2, 8, "gold < copper < cerium < rubidium (2)\nif two marks not scored, one mark if one pair reversed (consecutive)",
     [P("gold < copper < cerium < rubidium", 2), P("order with one pair reversed (consecutive)", 1)],
     rule=B(1, 2), notes="gold < copper < cerium < rubidium (2); if two marks not scored, one mark if one pair reversed (consecutive).",
     tests=[(["p2"], 1)])
cell(st, "7b_ii", "7b", 2, 10,
     "one mark each for any two of:\n• 25–45 °C (inclusive of these values)\n• yeast\n• absence of oxygen / anaerobic",
     [P("25–45 °C (inclusive of these values)"), P("yeast"), P("absence of oxygen / anaerobic")],
     notes="One mark each for any two of the three conditions.", tests=[(["p2"], 1)])
cell(st, "7d", "7", 2, 10, "100 (2)\nIf two marks not scored, one mark for H = (8 × 1) = 8 OR O = (2 × 16) = 32",
     [P("100", 2), P("H = (8 × 1) = 8 OR O = (2 × 16) = 32", 1)], qtype="calculation", rule=B(1, 2),
     notes="100 (2); if two marks not scored, one mark for H = (8 × 1) = 8 OR O = (2 × 16) = 32.", tests=[(["p2"], 1)])
cell(st, "7e", "7", 2, 10,
     "one mark each for any two of:\n• fills up landfill sites\n• accumulates in oceans\n• forms toxic gases when burned",
     [P("fills up landfill sites"), P("accumulates in oceans"), P("forms toxic gases when burned")],
     notes="One mark each for any two of the three.", tests=[(["p3"], 1)])
cell(st, "7f", "7", 1, 10, "[drawn displayed formula: H and H on the left carbon, C=C, H and H on the right carbon]",
     [P("displayed formula of ethene: two carbon atoms joined by a C=C double bond, each carbon bonded to two H atoms, all bonds shown")],
     notes="The scheme prints this answer as a drawing of the displayed formula of ethene (C=C with two H on each carbon, every bond drawn); the point text describes that drawing.",
     base_leaf=True, cls="C11", base_state="det leaf with no answer points: the printed answer is a drawn structure")
cell(st, "4c", "4", 4, 7, "solid nitrogen\narrangement: regular / fixed pattern (1)\nseparation: touching / close together (1)\nnitrogen gas\narrangement: irregular / no (particular) arrangement (1)\nseparation: far apart / long way from each other (1)",
     [P("solid nitrogen: arrangement: regular / fixed pattern"), P("solid nitrogen: separation: touching / close together"), P("nitrogen gas: arrangement: irregular / no (particular) arrangement"), P("nitrogen gas: separation: far apart / long way from each other")],
     notes="Two state headings (solid nitrogen / nitrogen gas) each govern two printed rows; the heading is repeated on every row it governs so an answer for the wrong state does not score.",
     tests=[(["p1", "p2", "p3", "p4"], 4), (["p3"], 1)], base_leaf=True)
cell(st, "8b", "8", 2, 11, "protons: 17 (1)\nelectrons: 20 (1)",
     [P("number of protons: 17"), P("number of neutrons: 20")],
     notes="QP 8(b): deduce the number of protons and neutrons in the chloride ion shown; answer lines 'number of protons' and 'number of neutrons'. The scheme prints the second line as 'electrons: 20', a misprint: 20 is the neutron number (37 − 17); the ion has 18 electrons.",
     base_state="det leaf: copied the scheme's misprinted 'electrons' label", tests=[(["p1"], 1), (["p2"], 1)], base_leaf=True)
write(st)
