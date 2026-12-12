from ovl import P, S, B, cell, write
st = "0620_s23_ms_31"
cell(st, "5a", "5", 2, 10,
     "1 mark each for any two of:\n• iron has a high(er) melting point / boiling point\n• iron has a high(er) density\n• iron is strong(er)\n• hard(er)",
     [P("iron has a high(er) melting point / boiling point"), P("iron has a high(er) density"), P("iron is strong(er)"), P("hard(er)")],
     notes="1 mark each for any two of the four properties.", tests=[(["p4"], 1)])
cell(st, "5d", "5", 2, 11,
     "lead<nickel<iron<magnesium (2)\nif 2 marks not scored: 1 mark for 1 pair adjacent reversed OR magnesium<iron<nickel<lead",
     [P("lead<nickel<iron<magnesium", 2), P("order with 1 pair adjacent reversed", 1), P("magnesium<iron<nickel<lead", 1)],
     rule=B(1, 2, 3), notes="lead<nickel<iron<magnesium (2); if 2 marks not scored: 1 mark for 1 pair adjacent reversed OR the whole order reversed (magnesium<iron<nickel<lead).",
     tests=[(["p3"], 1), (["p2"], 1)])
cell(st, "7d", "7", 2, 12, "88 (2)\nIf 2 marks not scored 1 mark for 32 (for O) OR 8 (for H)",
     [P("88", 2), P("32 (for O) OR 8 (for H)", 1)], qtype="calculation", rule=B(1, 2),
     notes="88 (2); if 2 marks not scored, 1 mark for 32 (for O) OR 8 (for H).", tests=[(["p2"], 1)])
cell(st, "8a", "8", 2, 12,
     "1 mark each for any 2 of:\n• poor thermal conductor / poor conductor of heat\n• not malleable / brittle\n• not ductile\n• low melting point / low boiling point",
     [P("poor thermal conductor / poor conductor of heat"), P("not malleable / brittle"), P("not ductile"), P("low melting point / low boiling point")],
     notes="1 mark each for any 2 of the four properties.", tests=[(["p3"], 1)])
cell(st, "8c_iv", "8c", 3, 13,
     "1 mark each for any 3 of:\n• evaporation (of ammonia)\n• diffusion (molecules)\n• molecules in (constant) movement / molecules collide / hit / molecules travel / molecules move (rapidly)\n• (movement of) molecules is random / in every direction\n• molecules spread out / molecules mix\n• molecules hit / reach litmus paper\n• (molecules spread) from higher concentration to lower concentration / down concentration gradient",
     [P("evaporation (of ammonia)"), P("diffusion (molecules)"),
      P("molecules in (constant) movement / molecules collide / hit / molecules travel / molecules move (rapidly)"),
      P("(movement of) molecules is random / in every direction"), P("molecules spread out / molecules mix"),
      P("molecules hit / reach litmus paper"),
      P("(molecules spread) from higher concentration to lower concentration / down concentration gradient")],
     qtype="explanation", notes="1 mark each for any 3 of the seven points.", tests=[(["p1", "p2"], 2)])
cell(st, "7a_iii", "7a", 2, 12, 'orange (1)\nto colourless (1)',
     [P("from: orange"), P("to: colourless")],
     notes="QP 7(a)(iii): describe the colour change when excess mesaconic acid is added to aqueous bromine; answer line 'from ... to ...'. orange scores only as the 'from' colour and colourless only as the 'to' colour.",
     base_state='det leaf: points not tied to the answer line they fill', tests=[(["p1"], 1), (["p2"], 1)], base_leaf=True)
write(st)
