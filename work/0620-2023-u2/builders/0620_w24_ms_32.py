from ovl import B, P, S, entry, pt, rename, write

E = []
E.append(entry("3e", "3", 2, 7,
    "M1 either:\nheat to boiling point of the sample and measure boiling point\nOR\nheat to 100 °C and observe if it's boiling\n\nM2 either:\n(only) pure water boils at 100 °C / sharp boiling point / if not 100 °C then it must be impure\nOR\nimpure water boils at a higher boiling point then 100 °C / boils over a range of temperatures\nOR\ncompare the boiling point of the water sample to the boiling point of (known) pure water",
    [pt("m1a", "M1: heat to boiling point of the sample and measure boiling point"),
     pt("m1b", "M1: heat to 100 °C and observe if it's boiling", underlined_required=["heat"]),
     pt("m2a", "M2: (only) pure water boils at 100 °C", underlined_required=["pure"]),
     pt("m2d", "M2: sharp boiling point / if not 100 °C then it must be impure"),
     pt("m2b", "M2: impure water boils at a higher boiling point then 100 °C / boils over a range of temperatures"),
     pt("m2c", "M2: compare the boiling point of the water sample to the boiling point of (known) pure water")],
    S(B(P("m1a"), P("m1b")), B(P("m2a"), P("m2d"), P("m2b"), P("m2c"))),
    "M1 (method) by either OR route; M2 (interpretation) by any one of the printed OR routes. Printed emphasis: 'heat' and 'measure' in bold in the first M1 route; 'heat' underlined in the second M1 route, so required there. In M2 the first route prints '(only) pure water boils at 100 °C' with 'pure' underlined, so that alternative needs the word pure ('water boils at 100 °C' alone does not score); its other '/' alternatives (sharp boiling point / if not 100 °C then it must be impure) carry no underline and are a separate point. Nothing else in M2 is underlined.",
    [(["m1a", "m2a"], 2), (["m1b", "m2c"], 2), (["m1a", "m1b"], 1), (["m2a", "m2b", "m2c"], 1), (["m1b", "m2d"], 2), ([], 0)],
    ))
E.append(entry("4b", "4", 2, 8,
    "190 (2)\nif two marks not scored one mark for 80 (for O)\nOR 14 (for H)",
    [pt("p1", "190", 2), pt("p2a", "80 (for O)"), pt("p2b", "14 (for H)")],
    B(P("p1"), S(P("p2a"), P("p2b"), cap=1)),
    "190 scores 2. If two marks not scored, one mark for 80 (for O) OR 14 (for H).",
    [(["p1"], 2), (["p2a"], 1), (["p2a", "p2b"], 1), (["p1", "p2b"], 2), ([], 0)]))
E.append(entry("4e_i", "4e", 3, 8,
    "one mark each for any three of:\n• larger alkane molecules\n• using high temperatures\n• using catalyst\n• smaller molecules (also produced)",
    [pt("p1", "larger alkane molecules"), pt("p2", "using high temperatures", underlined_required=["high"]),
     pt("p3", "using catalyst"), pt("p4", "smaller molecules (also produced)")],
    S(P("p1"), P("p2"), P("p3"), P("p4"), cap=3),
    "One mark each for any three of the four. 'high' is underlined in the print.",
    [(["p1", "p2", "p3"], 3), (["p1", "p2", "p3", "p4"], 3), (["p4"], 1), ([], 0)]))
E.append(entry("6a", "6", 3, 10,
    "one mark each for any three of:\n• malleable\n• ductile\n• electrical conductor\n• thermal conductor",
    [pt("p1", "malleable"), pt("p2", "ductile"), pt("p3", "electrical conductor"), pt("p4", "thermal conductor")],
    S(P("p1"), P("p2"), P("p3"), P("p4"), cap=3),
    "One mark each for any three of the four.",
    [(["p1", "p2", "p3"], 3), (["p1", "p2", "p3", "p4"], 3), (["p4"], 1), ([], 0)]))
E.append(entry("6d", "6", 2, 10,
    "silver < copper < lanthanum < cerium (2)\nif two marks not scored: one mark for one pair reversed OR reverse order",
    [pt("p1", "silver < copper < lanthanum < cerium", 2),
     pt("p2a", "the order silver < copper < lanthanum < cerium with one pair reversed"),
     pt("p2b", "reverse order: cerium < lanthanum < copper < silver")],
    B(P("p1"), S(P("p2a"), P("p2b"), cap=1)),
    "Correct order scores 2. If two marks not scored: one mark for one pair reversed OR reverse order.",
    [(["p1"], 2), (["p2a"], 1), (["p2b"], 1), (["p2a", "p2b"], 1), ([], 0)]))
E.append(rename('3d_i', '3d_ii', 'to kill', '8388da26e67906cbac35ec0cad4933bf0c5746e0f2cd9a6989b1a17c78f91992', 7, '3(d)(i)  to kill (harmful) microbes   [second row printed as 3(d)(i)]', 'The scheme prints two rows labelled 3(d)(i); the second (kill microbes) answers QP 3(d)(ii), why chlorine is added to drinking water.'))
from fixes_v2 import FIX
E += FIX["0620_w24_ms_32"]
write("0620_w24_ms_32", E)
