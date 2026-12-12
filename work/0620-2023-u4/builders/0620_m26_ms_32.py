from ovl import B, P, S, entry, pt, write

E = []
E.append(entry("2c_i", "2c", 2, 8,
    "1 mark each for any two of:\n• 25–35 °C (inclusive of these values)\n• anaerobic / absence of oxygen\n• yeast",
    [pt("p1", "25–35 °C (inclusive of these values)"),
     pt("p2", "anaerobic / absence of oxygen"),
     pt("p3", "yeast")],
    S(P("p1"), P("p2"), P("p3"), cap=2),
    "1 mark each for any two of the three.",
    [(["p1", "p2"], 2), (["p1", "p2", "p3"], 2), (["p3"], 1), ([], 0)]))
E.append(entry("3b", "3", 2, 9,
    "one mark each for any two of:\n• high densities\n• high melting point / high boiling point\n• form coloured compounds",
    [pt("p1", "high densities"),
     pt("p2", "high melting point / high boiling point"),
     pt("p3", "form coloured compounds")],
    S(P("p1"), P("p2"), P("p3"), cap=2),
    "One mark each for any two of the three. QP 3(b) asks for two other properties of transition elements (besides use as a catalyst).",
    [(["p1", "p2"], 2), (["p1", "p2", "p3"], 2), (["p2"], 1), ([], 0)]))
E.append(entry("4f", "4", 2, 10,
    "all four correct = 2 marks\ntwo or three correct = 1 mark\n\noxide | acidic or basic\ncalcium oxide | basic\ncarbon dioxide | acidic\nmanganese(IV) oxide | basic\nsulfur dioxide | acidic",
    [pt("all", "all four rows correct: calcium oxide: basic; carbon dioxide: acidic; manganese(IV) oxide: basic; sulfur dioxide: acidic", 2),
     pt("some", "two or three of the four rows correct (calcium oxide: basic; carbon dioxide: acidic; manganese(IV) oxide: basic; sulfur dioxide: acidic)")],
    B(P("all"), P("some")),
    "Table answer (QP Table 4.2). All four rows correct = 2 marks; two or three rows correct = 1 mark; one or no row correct = 0. The mark is by count of correct rows, not per row, so the rows are not separate points: a per-row capped sum cannot give 0 for one correct row.",
    [(["all"], 2), (["some"], 1), (["all", "some"], 2), ([], 0)],
    cls="table_cells",
    base_state="det refusal (parse_with_refusals: table_cells); overlay creates the refused leaf"))
E.append(entry("5a_iv", "5a", 2, 11,
    "310 (2 marks)\nIF 2 marks not scored allow 1 mark for:\nP = (2 × 31 =) 62 OR O = (8 × 16 =) 128 (1)",
    [pt("p1", "310", 2), pt("p2a", "P = (2 × 31 =) 62"), pt("p2b", "O = (8 × 16 =) 128")],
    B(P("p1"), S(P("p2a"), P("p2b"), cap=1)),
    "310 scores 2. If 2 marks not scored, 1 mark for P = (2 × 31 =) 62 OR O = (8 × 16 =) 128 (Ca3P2O8, QP Table 5.1).",
    [(["p1"], 2), (["p2a"], 1), (["p2a", "p2b"], 1), (["p1", "p2b"], 2), ([], 0)]))
E.append(entry("5c_ii", "5c", 2, 11,
    "any two of:\nacid rain\n(photochemical) smog\nrespiratory problems",
    [pt("p1", "acid rain"),
     pt("p2", "(photochemical) smog"),
     pt("p3", "respiratory problems")],
    S(P("p1"), P("p2"), P("p3"), cap=2),
    "Any two of the three, 1 mark each (2 marks).",
    [(["p1", "p2"], 2), (["p1", "p2", "p3"], 2), (["p3"], 1), ([], 0)]))
write("0620_m26_ms_32", E)
