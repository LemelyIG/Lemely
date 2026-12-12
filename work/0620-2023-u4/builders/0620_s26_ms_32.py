from ovl import B, P, S, entry, pt, write

E = []
E.append(entry("3b_iii", "3b", 2, 10,
    "steeper gradient with line starting at (0,0) (1)\nline levels off at 40 cm3 AND not hitting original line before it's reached 40 cm3 and before 40s (1)\n"
    "Guidance: NOTE: starts at (0,0) away from y-axis by (1,5) (within half a small square). No more than 2 squares high following the original line. "
    "ALLOW: overshoot 1 small square at 40 cm3 AND return ½ small square. ALLOW: splitting and rejoining lines if either line could be ok.",
    [pt("p1", "steeper gradient with line starting at (0,0)", tolerance="starts at (0,0) away from y-axis by (1,5) (within half a small square)"),
     pt("p2", "line levels off at 40 cm3 AND not hitting original line before it's reached 40 cm3 and before 40 s",
        accept=["overshoot 1 small square at 40 cm3 AND return ½ small square"])],
    S(P("p1"), P("p2")),
    "Line drawn on the grid; the printed scheme states both marking points in words. "
    "1 mark: steeper gradient with line starting at (0,0). 1 mark: line levels off at 40 cm3, not hitting the original line before 40 cm3, and before 40 s. "
    "Guidance (whole part): starts at (0,0) away from y-axis by (1,5) (within half a small square); no more than 2 squares high following the original line; "
    "ALLOW overshoot 1 small square at 40 cm3 AND return ½ small square; ALLOW splitting and rejoining lines if either line could be ok. "
    "The 'No more than 2 squares high' line is a drawing tolerance, not a deduction for extra answers, so no penalty node is used.",
    [(["p1", "p2"], 2), (["p1"], 1), (["p2"], 1), ([], 0)]))
E[-1]["replace"]["marking_guidance"] = (
    "NOTE: starts at (0,0) away from y-axis by (1,5) (within half a small square). "
    "No more than 2 squares high following the original line. "
    "ALLOW: overshoot 1 small square at 40 cm3 AND return ½ small square. "
    "ALLOW: splitting and rejoining lines if either line could be ok.")
E.append(entry("4b_i", "4b", 3, 12,
    "fermentation (1)\n1 mark each for any two of:\n• 25–35 °C (inclusive of these values)\n• yeast\n• absence of oxygen / anaerobic\n"
    "Guidance: NOTE: independent marks. ALLOW: 25–40 °C / room temperature. IGNORE: warm temperature. REJECT: if range given but one of the figures is outside the range. "
    "ALLOW: zymase. IGNORE: catalyst / enzymes. ALLOW: no air / no oxygen. REJECT: presence of oxygen (this marking point only). ALLOW: pH 7 / neutral pH (extra marking point)",
    [pt("p1", "fermentation"),
     pt("c1", "25–35 °C (inclusive of these values)", accept=["25–40 °C", "room temperature"]),
     pt("c2", "yeast", accept=["zymase"]),
     pt("c3", "absence of oxygen / anaerobic", accept=["no air", "no oxygen"]),
     pt("c4", "pH 7 / neutral pH (extra marking point, from the guidance)")],
    S(P("p1"), S(P("c1"), P("c2"), P("c3"), P("c4"), cap=2)),
    "Independent marks. 1 mark for fermentation, then any two of the conditions, 1 mark each; the guidance allows pH 7 / neutral pH as an extra marking point in that pool. "
    "Temperature: IGNORE warm temperature; REJECT if a range is given but one of the figures is outside the range. Yeast: IGNORE catalyst / enzymes. "
    "Oxygen: REJECT presence of oxygen (this marking point only).",
    [(["p1", "c1", "c2"], 3), (["p1", "c1", "c2", "c3", "c4"], 3), (["c1", "c2", "c3"], 2), (["p1", "c4"], 2), ([], 0)]))
E.append(entry("5a", "5", 2, 13,
    "1 mark each for any two of:\n• has a definite volume / fixed volume\n• takes the shape of its container / no fixed shape\n• flows over a surface / can be poured over a surface\n• cannot be compressed\n"
    "Guidance: ALLOW: volume does not change. ALLOW: shape changes. ALLOW: can flow. IGNORE: references to particle arrangement",
    [pt("p1", "has a definite volume / fixed volume", accept=["volume does not change"]),
     pt("p2", "takes the shape of its container / no fixed shape", accept=["shape changes"]),
     pt("p3", "flows over a surface / can be poured over a surface", accept=["can flow"]),
     pt("p4", "cannot be compressed")],
    S(P("p1"), P("p2"), P("p3"), P("p4"), cap=2),
    "1 mark each for any two of the four. IGNORE references to particle arrangement.",
    [(["p1", "p2"], 2), (["p1", "p2", "p3", "p4"], 2), (["p4"], 1), ([], 0)]))
E.append(entry("5c", "5", 2, 14,
    "all three correct = 2 marks\none correct = 1 mark\nliquid nitrogen turns into solid nitrogen: freezing\nliquid cobalt changes into cobalt gas: evaporating\nsteam changes into liquid water: condensing",
    [pt("p1", "all three correct: liquid nitrogen turns into solid nitrogen → freezing; liquid cobalt changes into cobalt gas → evaporating; steam changes into liquid water → condensing", 2),
     pt("p2a", "liquid nitrogen turns into solid nitrogen: freezing"),
     pt("p2b", "liquid cobalt changes into cobalt gas: evaporating"),
     pt("p2c", "steam changes into liquid water: condensing")],
    B(P("p1"), S(P("p2a"), P("p2b"), P("p2c"), cap=1)),
    "Matching statements to changes of state. All three correct = 2 marks; one correct = 1 mark. The print gives no separate tariff for two correct, so one or two correct score 1.",
    [(["p1"], 2), (["p2a"], 1), (["p2a", "p2b"], 1), (["p1", "p2c"], 2), ([], 0)]))
E.append(entry("6b_ii", "6b", 2, 15,
    "1 mark each for any two of:\nhigh melting point / high boiling point (1)\nconducts electricity when molten / conducts electricity when in aqueous solution (1)\nsoluble in water (1)\n"
    "Guidance: ALLOW: solid at rtp for first mark. IGNORE: does not conduct when solid. REJECT: conducts when solid. ALLOW: forms aqueous solution. IGNORE: conducts heat when molten or aqueous / reference to colour / brittle",
    [pt("p1", "high melting point / high boiling point", accept=["solid at rtp"]),
     pt("p2", "conducts electricity when molten / conducts electricity when in aqueous solution"),
     pt("p3", "soluble in water", accept=["forms aqueous solution"])],
    S(P("p1"), P("p2"), P("p3"), cap=2),
    "1 mark each for any two of the three. ALLOW solid at rtp for the first mark. Conductivity: IGNORE does not conduct when solid; REJECT conducts when solid. "
    "IGNORE conducts heat when molten or aqueous / reference to colour / brittle.",
    [(["p1", "p2"], 2), (["p1", "p2", "p3"], 2), (["p3"], 1), ([], 0)]))
E.append(entry("6e", "6", 2, 16,
    "93 (2 marks)\nIF 2 marks not scored allow 1 mark for:\nO = 32 OR H = 2",
    [pt("p1", "93", 2), pt("p2a", "O = 32"), pt("p2b", "H = 2")],
    B(P("p1"), S(P("p2a"), P("p2b"), cap=1)),
    "93 scores 2. If 2 marks not scored, 1 mark for O = 32 OR H = 2.",
    [(["p1"], 2), (["p2a"], 1), (["p2a", "p2b"], 1), (["p1", "p2b"], 2), ([], 0)]))
E.append(entry("6f_ii", "6f", 2, 16,
    "1 mark each for any two of:\n• chromium\n• iron\n• carbon",
    [pt("p1", "chromium"), pt("p2", "iron"), pt("p3", "carbon")],
    S(P("p1"), P("p2"), P("p3"), cap=2),
    "1 mark each for any two of the three.",
    [(["p1", "p2"], 2), (["p1", "p2", "p3"], 2), (["p3"], 1), ([], 0)]))
E.append(entry("7d", "7", 3, 17,
    "sedimentation and filtration – to remove solids\naddition of carbon – to remove tastes / odours\nchlorination – to kill microbes [kill underlined]\n"
    "Guidance: ALLOW: insoluble substances. ALLOW: to remove colour. ALLOW: to kill bacteria [kill underlined]",
    [pt("p1", "sedimentation and filtration – to remove solids", accept=["insoluble substances"]),
     pt("p2", "addition of carbon – to remove tastes / odours", accept=["to remove colour"]),
     pt("p3", "chlorination – to kill microbes (kill underlined)", accept=["to kill bacteria"], underlined_required=["kill"])],
    S(P("p1"), P("p2"), P("p3")),
    "One mark per stage (3 lines, 3 marks): what happens at each stage of water treatment (QP 7(d)). 'kill' is underlined in both the answer and the ALLOW (to kill bacteria).",
    [(["p1", "p2", "p3"], 3), (["p1"], 1), (["p2", "p3"], 2), ([], 0)]))
from fixes_v2 import FIX
E += FIX["0620_s26_ms_32"]
write("0620_s26_ms_32", E)
