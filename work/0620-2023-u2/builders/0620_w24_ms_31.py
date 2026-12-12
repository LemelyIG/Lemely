from ovl import B, P, S, entry, pt, rename, write

E = []
E.append(entry("1b", "1", 2, 6,
    "one mark each for any two of:\n• contains two or more different substances not chemically bonded\n• does not have a fixed amount of each substance in it / has variable amounts of each substance in it\n• substances in mixture can be separated by physical methods\n• substances in mixture keep their own chemical properties",
    [pt("p1", "contains two or more different substances not chemically bonded"),
     pt("p2", "does not have a fixed amount of each substance in it / has variable amounts of each substance in it"),
     pt("p3", "substances in mixture can be separated by physical methods"),
     pt("p4", "substances in mixture keep their own chemical properties")],
    S(P("p1"), P("p2"), P("p3"), P("p4"), cap=2),
    "One mark each for any two of the four.",
    [(["p1", "p2"], 2), (["p1", "p2", "p3", "p4"], 2), (["p4"], 1), ([], 0)]))
E.append(entry("3a", "3", 2, 7,
    "one mark each for any two of:\n• (some) metal compounds\n• sewage\n• nitrates",
    [pt("p1", "(some) metal compounds"), pt("p2", "sewage"), pt("p3", "nitrates")],
    S(P("p1"), P("p2"), P("p3"), cap=2),
    "One mark each for any two of the three.",
    [(["p1", "p2"], 2), (["p1", "p2", "p3"], 2), (["p3"], 1), ([], 0)]))
E.append(entry("3d_i", "3d", 2, 8,
    "M1\nheat to melting point OR cool to freezing point of the sample and measure melting point\nOR\ncool to 0 °C and observe if it's freezing OR cool below 0 °C and then allow to warm and observe if it's melting\n\nM2 either:\n(only) pure water melts / freezes at 0 °C / sharp melting point / if not 0 °C then it must be impure\nOR\nimpure water melts / freezes at a lower melting point than 0 °C / melts over a range of temperatures\nOR\ncompare the melting point of the water sample to the melting point of (known) pure water.",
    [pt("m1a", "M1: heat to melting point OR cool to freezing point of the sample and measure melting point"),
     pt("m1b", "M1: cool to 0 °C and observe if it's freezing OR cool below 0 °C and then allow to warm and observe if it's melting",
        underlined_required=["cool"]),
     pt("m2a", "M2: (only) pure water melts / freezes at 0 °C", underlined_required=["pure"]),
     pt("m2d", "M2: sharp melting point / if not 0 °C then it must be impure"),
     pt("m2b", "M2: impure water melts / freezes at a lower melting point than 0 °C", underlined_required=["lower"]),
     pt("m2e", "M2: melts over a range of temperatures"),
     pt("m2c", "M2: compare the melting point of the water sample to the melting point of (known) pure water")],
    S(B(P("m1a"), P("m1b")), B(P("m2a"), P("m2d"), P("m2b"), P("m2e"), P("m2c"))),
    "M1 (method) by either OR route; M2 (interpretation) by any one of the printed OR routes. Printed emphasis: 'heat', 'cool', 'measure' in bold in M1 (the first 'cool' of the second route bold and underlined, so required there). In M2 the first route prints '(only) pure water melts / freezes at 0 °C' with 'pure' bold and underlined, so that alternative needs the word pure ('water freezes at 0 °C' alone does not score); its other '/' alternatives (sharp melting point / if not 0 °C then it must be impure) carry no underline and are separate points. In the second route 'lower' is underlined, so 'impure water melts / freezes at a lower melting point than 0 °C' needs the word lower; 'melts over a range of temperatures' is a separate point.",
    [(["m1a", "m2a"], 2), (["m1b", "m2c"], 2), (["m1a", "m1b"], 1), (["m2a", "m2b", "m2c"], 1), (["m1b", "m2d"], 2), (["m2e"], 1), ([], 0)],
    ))
E.append(entry("4b_ii", "4b", 4, 9,
    "substances needed:\n• (aqueous) glucose\n• yeast\nconditions: any two of:\n• absence of oxygen\n• 25–45 °C\n• aqueous / in water",
    [pt("s1", "substances needed: (aqueous) glucose"),
     pt("s2", "substances needed: yeast"),
     pt("c1", "conditions: absence of oxygen"),
     pt("c2", "conditions: 25–45 °C"),
     pt("c3", "conditions: aqueous / in water")],
    S(P("s1"), P("s2"), S(P("c1"), P("c2"), P("c3"), cap=2)),
    "Substances needed: 1 mark each for (aqueous) glucose and yeast. Conditions: any two of the three, 1 mark each.",
    [(["s1", "s2", "c1", "c2"], 4), (["s1", "s2", "c1", "c2", "c3"], 4), (["c1", "c2", "c3"], 2), (["s2", "c3"], 2), ([], 0)]))
E.append(entry("4c_ii", "4c", 2, 9,
    "132 (2)\nif two marks not scored one mark for 48 (for O) OR 12 (for H)",
    [pt("p1", "132", 2), pt("p2a", "48 (for O)"), pt("p2b", "12 (for H)")],
    B(P("p1"), S(P("p2a"), P("p2b"), cap=1)),
    "132 scores 2. If two marks not scored, one mark for 48 (for O) OR 12 (for H).",
    [(["p1"], 2), (["p2a"], 1), (["p2a", "p2b"], 1), (["p1", "p2b"], 2), ([], 0)]))
E.append(entry("6a", "6", 3, 10,
    "one mark each for any three of:\n• malleable\n• ductile\n• high melting point / high boiling point\n• good thermal conductor",
    [pt("p1", "malleable"), pt("p2", "ductile"), pt("p3", "high melting point / high boiling point"), pt("p4", "good thermal conductor")],
    S(P("p1"), P("p2"), P("p3"), P("p4"), cap=3),
    "One mark each for any three of the four.",
    [(["p1", "p2", "p3"], 3), (["p1", "p2", "p3", "p4"], 3), (["p4"], 1), ([], 0)]))
E.append(entry("6e", "6", 2, 10,
    "niobium < copper < chromium < magnesium (2)\nif two marks not scored: one mark for one pair reversed OR reverse order",
    [pt("p1", "niobium < copper < chromium < magnesium", 2),
     pt("p2a", "the order niobium < copper < chromium < magnesium with one pair reversed"),
     pt("p2b", "reverse order: magnesium < chromium < copper < niobium")],
    B(P("p1"), S(P("p2a"), P("p2b"), cap=1)),
    "Correct order scores 2. If two marks not scored: one mark for one pair reversed OR reverse order.",
    [(["p1"], 2), (["p2a"], 1), (["p2b"], 1), (["p2a", "p2b"], 1), ([], 0)]))
E.append(entry("7a_iv", "7a", 2, 11,
    "one mark each for any two of:\n• evaporate some of the water / heat to the point of crystallisation / heat until crystals seen\n• filter off crystals / pick out crystals\n• dry crystals with filter paper",
    [pt("p1", "evaporate some of the water / heat to the point of crystallisation / heat until crystals seen"),
     pt("p2", "filter off crystals / pick out crystals"),
     pt("p3", "dry crystals with filter paper")],
    S(P("p1"), P("p2"), P("p3"), cap=2),
    "One mark each for any two of the three.",
    [(["p1", "p2"], 2), (["p1", "p2", "p3"], 2), (["p3"], 1), ([], 0)]))
E.append(rename('2d_i', '2d_ii', '4ᵗʰ box', '4deb11c09e2961c7b6e2dd8fe5e5965808bc0b59fb17804ab65d38926a3522e1', 7, '2(d)(i)  4th box down ticked (giant covalent)   [second row printed as 2(d)(i)]', 'The scheme prints two rows labelled 2(d)(i); the second (giant covalent statement) answers QP 2(d)(ii), structure and bonding in graphite.'))
from fixes_v2 import FIX
E += FIX["0620_w24_ms_31"]
write("0620_w24_ms_31", E)
