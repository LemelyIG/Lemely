from ovl import B, P, S, entry, pt, write

E = []
E.append(entry("4a_ii", "4a", 2, 7,
    "1 mark each for any 2 of:\n• carbon monoxide\n• carbon\n• water",
    [pt("p1", "carbon monoxide"), pt("p2", "carbon"), pt("p3", "water")],
    S(P("p1"), P("p2"), P("p3"), cap=2),
    "1 mark each for any 2 of the three.",
    [(["p1", "p2"], 2), (["p1", "p2", "p3"], 2), (["p3"], 1), ([], 0)]))
E.append(entry("4b_ii", "4b", 2, 7,
    "1 mark each for any 2 of:\n• does not have a fixed composition\n• the properties of a mixture are those of the substances present\n• can be separated (into its components by physical means)\n• (components are) not chemically combined",
    [pt("p1", "does not have a fixed composition"),
     pt("p2", "the properties of a mixture are those of the substances present"),
     pt("p3", "can be separated (into its components by physical means)"),
     pt("p4", "(components are) not chemically combined")],
    S(P("p1"), P("p2"), P("p3"), P("p4"), cap=2),
    "1 mark each for any 2 of the four.",
    [(["p1", "p2"], 2), (["p1", "p2", "p3", "p4"], 2), (["p4"], 1), ([], 0)]))
E.append(entry("5d", "5", 2, 8,
    "222 (2)\nif 2 marks not scored 1 mark for (2 × 32 =) 64 / (7 × 16 =) 112",
    [pt("p1", "222", 2), pt("p2a", "(2 × 32 =) 64"), pt("p2b", "(7 × 16 =) 112")],
    B(P("p1"), S(P("p2a"), P("p2b"), cap=1)),
    "222 scores 2. If 2 marks not scored, 1 mark for (2 × 32 =) 64 / (7 × 16 =) 112.",
    [(["p1"], 2), (["p2a"], 1), (["p2b"], 1), (["p2a", "p2b"], 1), (["p1", "p2a"], 2), ([], 0)]))
E.append(entry("6f", "6", 3, 8,
    "1 mark each for any 3 of:\n• diffusion\n• particles move / collide / travel\n• (movement of) particles is random / in every direction\n• particles spread out [out underlined] / particles mix\n• (particles spread) from higher concentration to lower concentration",
    [pt("p1", "diffusion"),
     pt("p2", "particles move / collide / travel"),
     pt("p3", "(movement of) particles is random / in every direction"),
     pt("p4", "particles spread out / particles mix (out underlined)", underlined_required=["out"]),
     pt("p5", "(particles spread) from higher concentration to lower concentration")],
    S(P("p1"), P("p2"), P("p3"), P("p4"), P("p5"), cap=3),
    "1 mark each for any 3 of the five points. In 'particles spread out', the word out is underlined.",
    [(["p1", "p2", "p3"], 3), (["p1", "p2", "p3", "p4", "p5"], 3), (["p4"], 1), (["p4", "p5"], 2), ([], 0)]))
E.append(entry("7a", "7", 3, 9,
    "1 mark each for any three of:\n• lustrous / shiny\n• high melting point / high boiling point\n• ductile\n• sonorous\n• high density",
    [pt("p1", "lustrous / shiny"),
     pt("p2", "high melting point / high boiling point"),
     pt("p3", "ductile"),
     pt("p4", "sonorous"),
     pt("p5", "high density")],
    S(P("p1"), P("p2"), P("p3"), P("p4"), P("p5"), cap=3),
    "1 mark each for any three of the five points.",
    [(["p1", "p2", "p3"], 3), (["p1", "p2", "p3", "p4", "p5"], 3), (["p5"], 1), (["p2", "p4"], 2), ([], 0)]))
E.append(entry("7f", "7", 2, 9,
    "potassium\nmagnesium\naluminium\ncopper\ngold (2)",
    [pt("p1", "potassium, magnesium, aluminium, copper, gold (in this order, top to bottom as printed)", 2)],
    S(P("p1")),
    "Order printed top to bottom: potassium, magnesium, aluminium, copper, gold (2). No 1-mark partial credit is printed.",
    [(["p1"], 2), ([], 0)]))
E.append(entry("8c_i", "8c", 2, 10,
    "1 mark each for any two of:\n(family of similar compounds with) similar chemical properties (1)\nsame [underlined] functional group (1)\nsame [underlined] general formula (1)\ngradual change in physical properties (1)",
    [pt("p1", "(family of similar compounds with) similar chemical properties"),
     pt("p2", "same functional group (same underlined)", underlined_required=["same"]),
     pt("p3", "same general formula (same underlined)", underlined_required=["same"]),
     pt("p4", "gradual change in physical properties")],
    S(P("p1"), P("p2"), P("p3"), P("p4"), cap=2),
    "1 mark each for any two of the four. The word same is underlined in 'same functional group' and 'same general formula'.",
    [(["p1", "p2"], 2), (["p1", "p2", "p3", "p4"], 2), (["p3"], 1), ([], 0)]))
from fixes_v2 import FIX
E += FIX["0620_s24_ms_32"]
from fixes_v3 import FIX3
E += FIX3["0620_s24_ms_32"]
write("0620_s24_ms_32", E)
