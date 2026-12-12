from ovl import B, P, S, entry, pt, write

E = []
E.append(entry("2a_iii", "2a", 2, 6,
    "liquid (1)\n–1 °C is lower than the boiling point but higher than the melting point / –1 °C is between the melting point and boiling point / –1 °C is more than –7 °C AND less than +59 °C (1)\n"
    "Guidance: Mark independently. ALLOW molten. IGNORE melted. ALLOW: it is between the melting and boiling points. ALLOW: melted but not boiled yet. IGNORE: values quoted but not used",
    [pt("p1", "liquid", accept=["molten"]),
     pt("p2", "–1 °C is lower than the boiling point but higher than the melting point / –1 °C is between the melting point and boiling point / –1 °C is more than –7 °C AND less than +59 °C",
        accept=["it is between the melting and boiling points", "melted but not boiled yet"])],
    S(P("p1"), P("p2")),
    "Mark independently: 1 mark for liquid (ALLOW molten; IGNORE melted), 1 mark for the reason (ALLOW it is between the melting and boiling points / melted but not boiled yet; IGNORE values quoted but not used).",
    [(["p1", "p2"], 2), (["p1"], 1), (["p2"], 1), ([], 0)]))
E.append(entry("3b_v", "3b", 2, 7,
    "steeper gradient with line starting at (0,0) (1)\nline levels off at 35 cm3 AND not hitting original line before it's reached 35 cm3 AND before 35 s (1)\n"
    "Guidance: Starts at (0,0) away from y-axis by (1,5) (within half a small square). No more than 2 squares high following the original line. "
    "ALLOW: overshoot 1 small square at 35 cm3 AND return ½ small square. ALLOW splitting and rejoining lines if either line could be ok.",
    [pt("p1", "steeper gradient with line starting at (0,0)", tolerance="starts at (0,0) away from y-axis by (1,5) (within half a small square)"),
     pt("p2", "line levels off at 35 cm3 AND not hitting original line before it's reached 35 cm3 AND before 35 s",
        accept=["overshoot 1 small square at 35 cm3 AND return ½ small square"])],
    S(P("p1"), P("p2")),
    "Line drawn on the Figure 3.1 grid for the repeat at a higher temperature; the printed scheme states both marking points in words. "
    "1 mark: steeper gradient with line starting at (0,0). 1 mark: line levels off at 35 cm3, not hitting the original line before 35 cm3, and before 35 s. "
    "Guidance (whole part): starts at (0,0) away from y-axis by (1,5) (within half a small square); no more than 2 squares high following the original line; "
    "ALLOW overshoot 1 small square at 35 cm3 AND return ½ small square; ALLOW splitting and rejoining lines if either line could be ok. "
    "The 'No more than 2 squares high' line is a drawing tolerance, not a deduction for extra answers, so no penalty node is used.",
    [(["p1", "p2"], 2), (["p1"], 1), (["p2"], 1), ([], 0)]))
E[-1]["replace"]["marking_guidance"] = (
    "Starts at (0,0) away from y-axis by (1,5) (within half a small square). "
    "No more than 2 squares high following the original line. "
    "ALLOW: overshoot 1 small square at 35 cm3 AND return ½ small square. "
    "ALLOW splitting and rejoining lines if either line could be ok.")
E.append(entry("4b_i", "4b", 4, 9,
    "property: have different boiling points (1)\nhow it works: (any 3 points)\n• heat / vaporise / use high temp / temp over 200 °C\n• temperature gradient (in column) OR (column) cooler at top ora OR low bp at top OR high bp at bottom (of column)\n• condensing (of gas) [condensing underlined]\n• (collection as) liquids\n"
    "Guidance: IGNORE melting points. ALLOW chamber(s) for column",
    [pt("p1", "property: have different boiling points"),
     pt("h1", "how it works: heat / vaporise / use high temp / temp over 200 °C (high in bold)"),
     pt("h2", "how it works: temperature gradient (in column) OR (column) cooler at top ora OR low bp at top OR high bp at bottom (of column)",
        accept=["chamber(s) for column"]),
     pt("h3", "how it works: condensing (of gas) (condensing underlined)", underlined_required=["condensing"]),
     pt("h4", "how it works: (collection as) liquids")],
    S(P("p1"), S(P("h1"), P("h2"), P("h3"), P("h4"), cap=3)),
    "Property: 1 mark for different boiling points (IGNORE melting points). How it works: any 3 of the four points, 1 mark each. "
    "'high' is bold in the first point; 'condensing' is underlined in the third point. ALLOW chamber(s) for column.",
    [(["p1", "h1", "h2", "h3"], 4), (["p1", "h1", "h2", "h3", "h4"], 4), (["h1", "h2", "h3", "h4"], 3), (["p1", "h4"], 2), ([], 0)]))
E.append(entry("5a", "5", 2, 10,
    "1 mark each for any two of:\n• has a definite shape / does not take the shape of the container\n• has a definite volume / fixed volume\n• does not spread over surface / does not flow\n• cannot be compressed\n"
    "Guidance: Read across the lines for the two marking points. ALLOW: has a fixed shape / rigid shape / fixed form. IGNORE: hardness and strength. IGNORE: references to particle arrangement",
    [pt("p1", "has a definite shape / does not take the shape of the container", accept=["has a fixed shape", "rigid shape", "fixed form"]),
     pt("p2", "has a definite volume / fixed volume"),
     pt("p3", "does not spread over surface / does not flow"),
     pt("p4", "cannot be compressed")],
    S(P("p1"), P("p2"), P("p3"), P("p4"), cap=2),
    "1 mark each for any two of the four. Read across the lines for the two marking points. IGNORE hardness and strength; IGNORE references to particle arrangement.",
    [(["p1", "p2"], 2), (["p1", "p2", "p3", "p4"], 2), (["p4"], 1), ([], 0)]))
E.append(entry("5c", "5", 2, 12,
    "all three correct = 2 marks\none correct = 1 mark\ncarbon dioxide gas turns into liquid carbon dioxide: condensing\nice turns into water: melting\nliquid nitrogen changes into nitrogen gas: boiling",
    [pt("p1", "all three correct: carbon dioxide gas turns into liquid carbon dioxide → condensing; ice turns into water → melting; liquid nitrogen changes into nitrogen gas → boiling", 2),
     pt("p2a", "carbon dioxide gas turns into liquid carbon dioxide: condensing"),
     pt("p2b", "ice turns into water: melting"),
     pt("p2c", "liquid nitrogen changes into nitrogen gas: boiling")],
    B(P("p1"), S(P("p2a"), P("p2b"), P("p2c"), cap=1)),
    "Line-matching (QP 5(c)). All three correct = 2 marks; one correct = 1 mark. The print gives no separate tariff for two correct, so one or two correct score 1.",
    [(["p1"], 2), (["p2a"], 1), (["p2a", "p2b"], 1), (["p1", "p2a"], 2), ([], 0)]))
E.append(entry("6b", "6", 2, 13,
    "one mark each for any two of:\n• high densities\n• high melting point / high boiling point\n• act as catalysts\n"
    "Guidance: ALLOW solid at room temperature. ALLOW as additional marking points: • variable oxidation number / ions • malleable • ductile • sonorous • (good) conductor of heat / electricity • shiny • hard • strong",
    [pt("p1", "high densities"),
     pt("p2", "high melting point / high boiling point", accept=["solid at room temperature"]),
     pt("p3", "act as catalysts"),
     pt("x1", "variable oxidation number / ions (additional marking point)"),
     pt("x2", "malleable (additional marking point)"),
     pt("x3", "ductile (additional marking point)"),
     pt("x4", "sonorous (additional marking point)"),
     pt("x5", "(good) conductor of heat / electricity (additional marking point; heat / electricity in bold)"),
     pt("x6", "shiny (additional marking point)"),
     pt("x7", "hard (additional marking point)"),
     pt("x8", "strong (additional marking point)")],
    S(P("p1"), P("p2"), P("p3"), P("x1"), P("x2"), P("x3"), P("x4"), P("x5"), P("x6"), P("x7"), P("x8"), cap=2),
    "One mark each for any two of the three printed answers or the eight points the guidance allows as additional marking points. ALLOW solid at room temperature (beside the high melting / boiling point line).",
    [(["p1", "p2"], 2), (["p1", "x2", "x5"], 2), (["x8"], 1), (["p3"], 1), ([], 0)]))
E.append(entry("6e", "6", 2, 14,
    "183 (2 marks)\nIF 2 marks not scored allow 1 mark for:\nN = 28 OR\nO = 96",
    [pt("p1", "183", 2), pt("p2a", "N = 28"), pt("p2b", "O = 96")],
    B(P("p1"), S(P("p2a"), P("p2b"), cap=1)),
    "183 scores 2. If 2 marks not scored, 1 mark for N = 28 OR O = 96.",
    [(["p1"], 2), (["p2a"], 1), (["p2a", "p2b"], 1), (["p1", "p2b"], 2), ([], 0)]))
from fixes_v2 import FIX
E += FIX["0620_s26_ms_31"]
write("0620_s26_ms_31", E)
