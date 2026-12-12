from ovl import B, P, S, entry, pt, write

E = []
E.append(entry("4b", "4", 2, 7,
    "133 (2)\nif two marks not scored one mark for 48 (for O) OR 11 (for H)",
    [pt("p1", "133", 2), pt("p2a", "48 (for O)"), pt("p2b", "11 (for H)")],
    B(P("p1"), S(P("p2a"), P("p2b"), cap=1)),
    "133 scores 2. If two marks not scored, one mark for 48 (for O) OR 11 (for H).",
    [(["p1"], 2), (["p2a"], 1), (["p2a", "p2b"], 1), (["p1", "p2b"], 2), ([], 0)]))
E.append(entry("4d_i", "4d", 4, 8,
    "substances required:\n• ethene (1)\n• steam / water (1)\n\n• conditions: one mark each for any two of:\n• 300 °C\n• 6000 kPa / 60 atm (pressure)\n• acid catalyst",
    [pt("s1", "substances required: ethene"),
     pt("s2", "substances required: steam / water"),
     pt("c1", "conditions: 300 °C"),
     pt("c2", "conditions: 6000 kPa / 60 atm (pressure)"),
     pt("c3", "conditions: acid catalyst", underlined_required=["acid"])],
    S(P("s1"), P("s2"), S(P("c1"), P("c2"), P("c3"), cap=2)),
    "Substances required: ethene (1), steam / water (1). Conditions: one mark each for any two of the three. 'acid' is underlined in the print.",
    [(["s1", "s2", "c1", "c2"], 4), (["s1", "s2", "c1", "c2", "c3"], 4), (["c1", "c2", "c3"], 2), (["s2", "c3"], 2), ([], 0)]))
E.append(entry("6d", "6", 2, 10,
    "niobium < copper < manganese < calcium (2)\nif two marks not scored: one mark for one pair reversed OR reverse order",
    [pt("p1", "niobium < copper < manganese < calcium", 2),
     pt("p2a", "the order niobium < copper < manganese < calcium with one pair reversed"),
     pt("p2b", "reverse order: calcium < manganese < copper < niobium")],
    B(P("p1"), S(P("p2a"), P("p2b"), cap=1)),
    "Correct order scores 2. If two marks not scored: one mark for one pair reversed OR reverse order.",
    [(["p1"], 2), (["p2a"], 1), (["p2b"], 1), (["p2a", "p2b"], 1), ([], 0)]))
E.append(entry("7a_iii", "7a", 2, 10,
    "one mark each for any two of:\n• heat to point of crystallisation / heat to form saturated solution\n• filter off crystals / pick out crystals\n• dry with filter paper",
    [pt("p1", "heat to point of crystallisation / heat to form saturated solution"),
     pt("p2", "filter off crystals / pick out crystals"),
     pt("p3", "dry with filter paper")],
    S(P("p1"), P("p2"), P("p3"), cap=2),
    "One mark each for any two of the three.",
    [(["p1", "p2"], 2), (["p1", "p2", "p3"], 2), (["p3"], 1), ([], 0)]))
from fixes_v2 import FIX
E += FIX["0620_w24_ms_33"]
from fixes_v3 import FIX3
E += FIX3["0620_w24_ms_33"]
write("0620_w24_ms_33", E)
