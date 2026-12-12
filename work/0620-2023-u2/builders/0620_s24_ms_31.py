from ovl import B, P, S, entry, pt, write

E = []
E.append(entry("6f", "6", 3, 8,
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
E.append(entry("7a", "7", 3, 9,
    "1 mark each for any 3 of:\n• lustrous / shiny\n• malleable\n• ductile\n• sonorous\n• conducts electricity / conducts heat",
    [pt("p1", "lustrous / shiny"),
     pt("p2", "malleable"),
     pt("p3", "ductile"),
     pt("p4", "sonorous"),
     pt("p5", "conducts electricity / conducts heat")],
    S(P("p1"), P("p2"), P("p3"), P("p4"), P("p5"), cap=3),
    "1 mark each for any 3 of the five points.",
    [(["p1", "p2", "p3"], 3), (["p1", "p2", "p3", "p4", "p5"], 3), (["p5"], 1), (["p2", "p4"], 2), ([], 0)]))
E.append(entry("7c", "7", 2, 9,
    "sodium\ncalcium\niron\ncopper\nsilver(2)",
    [pt("p1", "sodium, calcium, iron, copper, silver (in this order, top to bottom as printed)", 2)],
    S(P("p1")),
    "Order printed top to bottom: sodium, calcium, iron, copper, silver (2). No 1-mark partial credit is printed.",
    [(["p1"], 2), ([], 0)]))
from fixes_v2 import FIX
E += FIX["0620_s24_ms_31"]
from fixes_v3 import FIX3
E += FIX3["0620_s24_ms_31"]
write("0620_s24_ms_31", E)
