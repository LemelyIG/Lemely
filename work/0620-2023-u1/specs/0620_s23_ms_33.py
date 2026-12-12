from ovl import P, S, B, cell, write
st = "0620_s23_ms_33"
cell(st, "3a_i", "3a", 2, 6, "1 mark each for any two of:\n• plastics\n• phosphates\n• microbes",
     [P("plastics"), P("phosphates"), P("microbes")], notes="1 mark each for any two of the three.", tests=[(["p3"], 1)])
cell(st, "3d", "3", 2, 6, "4(H2O) (1)\n(4) H2 (1)",
     [P("4(H₂O)"), P("(4) H₂")], qtype="equation",
     notes="1 mark for 4 (H₂O); 1 mark for (4) H₂.", tests=[(["p1"], 1)])
cell(st, "5a", "5", 2, 8,
     "1 mark each for any two of:\n• nickel has a high melting point / boiling point\n• nickel has a high density\n• nickel is strong / hard",
     [P("nickel has a high melting point / boiling point"), P("nickel has a high density"), P("nickel is strong / hard")],
     notes="1 mark each for any two of the three.", tests=[(["p2"], 1)])
cell(st, "5c", "5", 2, 8,
     "gold < nickel < lanthanum < magnesium (1)\nif 2 marks not scored: 1 mark for 1 pair reversed (consecutive) OR\nmagnesium < lanthanum < nickel < gold",
     [P("gold < nickel < lanthanum < magnesium", 2), P("order with 1 pair reversed (consecutive)", 1),
      P("magnesium < lanthanum < nickel < gold", 1)],
     rule=B(1, 2, 3),
     notes="Full order gold < nickel < lanthanum < magnesium scores the 2 marks (the scheme prints '(1)' beside it, but the cell is worth 2 and the next line reads 'if 2 marks not scored'); if 2 marks not scored: 1 mark for 1 pair reversed (consecutive) OR the whole order reversed (magnesium < lanthanum < nickel < gold).",
     tests=[(["p2"], 1), (["p3"], 1)])
cell(st, "6b", "6", 2, 8, "filter (off excess magnesium) (1)\nheat until point of crystallisation / heat until form saturated solution",
     [P("filter (off excess magnesium)"), P("heat until point of crystallisation / heat until form saturated solution")],
     qtype="explanation",
     notes="1 mark for filtering off the excess magnesium; 1 mark for heating until the point of crystallisation / until a saturated solution forms (the second row carries no printed (1); the cell's 2 marks leave it 1).",
     tests=[(["p1"], 1)])
cell(st, "7c", "7", 2, 9, "116 (2)\nif 2 marks not scored 1 mark for 32 (for O)\nOR 12 (for H)",
     [P("116", 2), P("32 (for O) OR 12 (for H)", 1)], qtype="calculation", rule=B(1, 2),
     notes="116 (2); if 2 marks not scored, 1 mark for 32 (for O) OR 12 (for H).", tests=[(["p2"], 1)])
cell(st, "7d", "7", 2, 9,
     "1 mark each for any two of:\n• 25–35 °C (inclusive of these values)\n• yeast\n• absence of oxygen / anaerobic",
     [P("25–35 °C (inclusive of these values)"), P("yeast"), P("absence of oxygen / anaerobic")],
     notes="1 mark each for any two of the three conditions.", tests=[(["p2"], 1)])
cell(st, "8a", "8", 2, 10,
     "1 mark each for any 2 of:\n• not malleable / brittle\n• not ductile\n• poor electrical conductor\n• low melting point / low boiling point",
     [P("not malleable / brittle"), P("not ductile"), P("poor electrical conductor"), P("low melting point / low boiling point")],
     notes="1 mark each for any 2 of the four properties.", tests=[(["p4"], 1)])
cell(st, "8b", "8", 2, 10,
     "1 mark each for two of:\n• planting (more) trees\n• reduction in livestock farming\n• decreasing use of fossil fuels / increasing use of hydrogen / renewable energy",
     [P("planting (more) trees"), P("reduction in livestock farming"),
      P("decreasing use of fossil fuels / increasing use of hydrogen / renewable energy")],
     notes="1 mark each for two of the three.", tests=[(["p3"], 1)],
     base_leaf=True, cls="C12", base_state="det leaf kept the lead-in '1 mark each for two of:' inside its first point and has no cap")
cell(st, "8c_v", "8c", 3, 10,
     "1 mark each for any 3 of:\n• copper sulfate dissolves / particles go into solution\n• diffusion\n• particles in (constant) movement / particles collide / molecules travel\n• (movement of) particles is random/particles (move) in every direction\n• particles spread out / particles mix\n• (particles spread) from higher concentration to lower concentration / down concentration gradient",
     [P("copper sulfate dissolves / particles go into solution"), P("diffusion"),
      P("particles in (constant) movement / particles collide / molecules travel"),
      P("(movement of) particles is random / particles (move) in every direction"), P("particles spread out / particles mix"),
      P("(particles spread) from higher concentration to lower concentration / down concentration gradient")],
     qtype="explanation", notes="1 mark each for any 3 of the six points.", tests=[(["p1", "p2"], 2)])
cell(st, "7b_i", "7b", 1, 9, "CnH2n+1OH", [P("CₙH₂ₙ₊₁OH")],
     notes="Printed CnH2n+1OH with the numbers and n terms as subscripts. The det parser had split the subscripts onto a second line; the formula is written inline with subscripts intact.", tests=[(["p1"], 1)], base_leaf=True)
cell(st, "4d_ii", "4d", 4, 7,
     "product at anode: bromine (1)\nobservations at anode: red-brown fumes / brown gas / (red-brown) bubbles (1)\nproduct at cathode: lead (1)\nobservations at anode: grey solid / grey deposit / silver solid / silver deposit (1)",
     [P("product at anode: bromine"), P("observations at anode: red-brown fumes / brown gas / (red-brown) bubbles"),
      P("product at cathode: lead"),
      P("observations at cathode (printed as 'observations at anode'): grey solid / grey deposit / silver solid / silver deposit")],
     notes="The fourth row is printed 'observations at anode' but it follows 'product at cathode: lead' and the question asks for the negative electrode, so it is the cathode observation (a misprint in the scheme). Printed text kept; the point is labelled for the cathode.",
     tests=[(["p1", "p2", "p3", "p4"], 4), (["p4"], 1)], base_leaf=True)
write(st)
