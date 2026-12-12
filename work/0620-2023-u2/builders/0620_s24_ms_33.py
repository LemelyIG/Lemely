from ovl import B, P, S, entry, pt, rename, write

E = []
E.append(entry("5d", "5", 2, 7,
    "164 (2)\nif 2 marks not scored 1 mark for (4 × 16 =) 64 for O",
    [pt("p1", "164", 2), pt("p2", "(4 × 16 =) 64 for O")],
    B(P("p1"), S(P("p2"), cap=1)),
    "164 scores 2. If 2 marks not scored, 1 mark for (4 × 16 =) 64 for O.",
    [(["p1"], 2), (["p2"], 1), (["p1", "p2"], 2), ([], 0)]))
E.append(entry("6d", "6", 3, 8,
    "1 mark each for any 3 of:\n• diffusion\n• particles move / collide / travel\n• (movement of) particles is random / in every direction\n• particles spread out / particles mix\n• particles hit filter paper\n• (particles spread) from higher concentration to lower concentration",
    [pt("p1", "diffusion"),
     pt("p2", "particles move / collide / travel"),
     pt("p3", "(movement of) particles is random / in every direction"),
     pt("p4", "particles spread out / particles mix"),
     pt("p5", "particles hit filter paper"),
     pt("p6", "(particles spread) from higher concentration to lower concentration")],
    S(P("p1"), P("p2"), P("p3"), P("p4"), P("p5"), P("p6"), cap=3),
    "1 mark each for any 3 of the six points.",
    [(["p1", "p2", "p3"], 3), (["p1", "p2", "p3", "p4", "p5", "p6"], 3), (["p6"], 1), (["p4", "p5"], 2), ([], 0)]))
E.append(entry("7a", "7", 3, 8,
    "1 mark each for any three of:\n• lustrous / shiny\n• malleable\n• sonorous\n• conducts electricity / conducts heat",
    [pt("p1", "lustrous / shiny"),
     pt("p2", "malleable"),
     pt("p3", "sonorous"),
     pt("p4", "conducts electricity / conducts heat")],
    S(P("p1"), P("p2"), P("p3"), P("p4"), cap=3),
    "1 mark each for any three of the four points.",
    [(["p1", "p2", "p3"], 3), (["p1", "p2", "p3", "p4"], 3), (["p4"], 1), (["p2", "p4"], 2), ([], 0)]))
E.append(entry("7d", "7", 2, 8,
    "calcium\naluminium\nzinc\niron\ncopper (2)",
    [pt("p1", "calcium, aluminium, zinc, iron, copper (in this order, top to bottom as printed)", 2)],
    S(P("p1")),
    "Order printed top to bottom: calcium, aluminium, zinc, iron, copper (2). No 1-mark partial credit is printed.",
    [(["p1"], 2), ([], 0)]))
E.append(rename('2b', '2f', 'H2', '244d4231067380de594d170f1c76ee98ec7eb7c545e1373cbfe9b185b2b6e362', 5, '2(b)  H2 (1)\n2 (NaH) (1)   [second row printed as 2(b)]', 'The scheme prints two rows labelled 2(b); the second (H2, 2 NaH) answers QP 2(f), sodium + hydrogen -> sodium hydride.'))
from fixes_v2 import FIX
E += FIX["0620_s24_ms_33"]
from fixes_v3 import FIX3
E += FIX3["0620_s24_ms_33"]
write("0620_s24_ms_33", E)
