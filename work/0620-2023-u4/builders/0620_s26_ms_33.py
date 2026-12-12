from ovl import B, P, S, entry, pt, write

# The print of this scheme carries no "/" between alternatives (the glyph is missing from the
# rendered page and the text layer); alternatives are written here with " / " restored.
SLASH = "The printed scheme shows no '/' between alternatives (glyph missing in the PDF); ' / ' restored between them here."

E = []
E.append(entry("4a_iv", "4a", 2, 11,
    "liquid (1)\n\n–1 °C is lower than the boiling point but higher than the melting point / –1 °C is between the melting point and boiling point / –1 °C is more than –130 °C AND less than +36 °C\n\nGuidance: Mark independently\nALLOW: molten\nIGNORE: melted\nALLOW: it is between the melting and boiling points\nALLOW: melted but not boiled yet\nIGNORE: values quoted but not used",
    [pt("p1", "physical state: liquid (ALLOW: molten; IGNORE: melted)"),
     pt("p2", "reason: –1 °C is lower than the boiling point but higher than the melting point / –1 °C is between the melting point and boiling point / –1 °C is more than –130 °C AND less than +36 °C (ALLOW: it is between the melting and boiling points; ALLOW: melted but not boiled yet; IGNORE: values quoted but not used)")],
    S(P("p1"), P("p2")),
    "Mark independently: liquid (1); reason (1). " + SLASH,
    [(["p1", "p2"], 2), (["p2"], 1), (["p1"], 1), ([], 0)]))
E.append(entry("4c", "4", 3, 12,
    "(catalytic) addition (1)\n\n1 mark each for any two of:\n• 300 °C\n• 6000 kPa / 60 atm\n• acid (catalyst)\n\nGuidance: ALLOW: hydration\nALLOW: temperature in range 250 °C to 350 °C\nALLOW: pressure in range 50 to 70 atm or 5000 to 7000 kPa\nFor type of catalyst: ALLOW: phosphoric(V) acid as 'acid'; IGNORE: lack of oxidation state but must be correct if used; IGNORE: dilute / conc; IGNORE: H+; ALLOW: H3PO4 without term 'acid' but IGNORE incorrect formulae if name is used",
    [pt("n1", "name of reaction: (catalytic) addition (ALLOW: hydration)"),
     pt("c1", "condition: 300 °C (ALLOW: temperature in range 250 °C to 350 °C)"),
     pt("c2", "condition: 6000 kPa / 60 atm (ALLOW: pressure in range 50 to 70 atm or 5000 to 7000 kPa)"),
     pt("c3", "condition: acid (catalyst) (ALLOW: phosphoric(V) acid as 'acid'; IGNORE: lack of oxidation state but must be correct if used; IGNORE: dilute / conc; IGNORE: H+; ALLOW: H3PO4 without term 'acid' but IGNORE incorrect formulae if name is used)")],
    S(P("n1"), S(P("c1"), P("c2"), P("c3"), cap=2)),
    "(catalytic) addition (1); then 1 mark each for any two of the three conditions. " + SLASH,
    [(["n1", "c1", "c2"], 3), (["n1", "c1", "c2", "c3"], 3), (["c1", "c2", "c3"], 2), (["n1"], 1), (["n1", "c3"], 2), ([], 0)]))
E.append(entry("5a", "5", 2, 13,
    "1 mark each for any two of:\ndoes not have a definite shape / takes the shape of the container (1)\ndoes not have a definite volume / does not have a fixed volume (1)\nspreads everywhere / flows everywhere (1)\ncan be compressed (easily) (1)\n\nGuidance: Read across the lines for the two marking points.\nALLOW: does not have a fixed shape / does not have a rigid shape / fills the available space / fills the container\nIGNORE: no volume\nIGNORE: low density\nIGNORE: references to particle arrangement",
    [pt("p1", "does not have a definite shape / takes the shape of the container (ALLOW: does not have a fixed shape / does not have a rigid shape / fills the available space / fills the container)"),
     pt("p2", "does not have a definite volume / does not have a fixed volume (IGNORE: no volume)"),
     pt("p3", "spreads everywhere / flows everywhere"),
     pt("p4", "can be compressed (easily) (IGNORE: low density)")],
    S(P("p1"), P("p2"), P("p3"), P("p4"), cap=2),
    "1 mark each for any two of the four. Read across the lines for the two marking points. IGNORE: references to particle arrangement. " + SLASH,
    [(["p1", "p2"], 2), (["p1", "p2", "p3", "p4"], 2), (["p4"], 1), (["p3", "p4"], 2), ([], 0)]))
E.append(entry("5c", "5", 2, 15,
    "all three correct = 2 marks\none correct = 1 mark\nliquid oxygen changes into solid oxygen: freezing\nsolid copper changes into liquid copper: melting\nbromine gas changes into liquid bromine: condensing",
    [pt("all", "all three correct: liquid oxygen → solid oxygen: freezing; solid copper → liquid copper: melting; bromine gas → liquid bromine: condensing", 2),
     pt("r1", "liquid oxygen changes into solid oxygen: freezing"),
     pt("r2", "solid copper changes into liquid copper: melting"),
     pt("r3", "bromine gas changes into liquid bromine: condensing")],
    B(P("all"), S(P("r1"), P("r2"), P("r3"), cap=1)),
    "All three lines correct scores 2; one correct scores 1 (two correct is not printed separately; it scores 1, as fewer than all three). The candidate draws lines from each statement to a change of state (QP 5(c)).",
    [(["all"], 2), (["r1"], 1), (["r1", "r2"], 1), (["r1", "r2", "r3"], 1), (["all", "r1"], 2), ([], 0)]))
E.append(entry("6b", "6", 2, 16,
    "one mark each for any two of:\n• form coloured compounds / form coloured ions\n• high melting point / high boiling point\n• act as catalysts\n• high density\n\nGuidance: NOTE: apply listing\nALLOW: have variable oxidation numbers / variable oxidation state / more than one ion / form ions of different charges / strong / hard\nALLOW: higher melting point / higher boiling point\nIGNORE: sonorous / shiny\nIGNORE: reactions of transition metals",
    [pt("p1", "form coloured compounds / form coloured ions"),
     pt("p2", "high melting point / high boiling point (ALLOW: higher melting point / higher boiling point)"),
     pt("p3", "act as catalysts"),
     pt("p4", "high density"),
     pt("p5", "[Guidance ALLOW] have variable oxidation numbers / variable oxidation state / more than one ion / form ions of different charges"),
     pt("p6", "[Guidance ALLOW] strong / hard")],
    S(P("p1"), P("p2"), P("p3"), P("p4"), P("p5"), P("p6"), cap=2),
    "One mark each for any two. NOTE: apply listing. IGNORE: sonorous / shiny; IGNORE: reactions of transition metals. p5 and p6 are further creditworthy properties given only in the Guidance ALLOW line, not tied to a bullet; they count toward the two. QP 6(b) asks for properties different from Group I metals. " + SLASH,
    [(["p1", "p2"], 2), (["p1", "p2", "p3", "p4", "p5", "p6"], 2), (["p5"], 1), (["p4", "p6"], 2), ([], 0)],
    status="ok",
    doubts=()))
E.append(entry("6e", "6", 2, 17,
    "172 (2 marks)\nIF 2 marks not scored allow 1 mark for:\nO = 96 OR N = 28",
    [pt("p1", "172", 2), pt("p2a", "O = 96"), pt("p2b", "N = 28")],
    B(P("p1"), S(P("p2a"), P("p2b"), cap=1)),
    "172 scores 2. If 2 marks not scored, 1 mark for O = 96 OR N = 28 (Ti(NO3)2, QP Table 6.1).",
    [(["p1"], 2), (["p2a"], 1), (["p2a", "p2b"], 1), (["p1", "p2b"], 2), ([], 0)]))
E.append(entry("8b", "8", 2, 19,
    "magnesium\nzinc\niron\ncopper\ngold (2)\nif 2 marks not obtained allow 1 mark for 1 pair reversed or complete reversal\n\nGuidance: NOTE: 1 mark for one metal in the wrong order",
    [pt("p1", "magnesium, zinc, iron, copper, gold (most reactive at the top, in this order top to bottom)", 2),
     pt("p2a", "the order magnesium, zinc, iron, copper, gold with 1 pair reversed"),
     pt("p2b", "complete reversal: gold, copper, iron, zinc, magnesium (top to bottom)"),
     pt("p2c", "[Guidance NOTE] the order magnesium, zinc, iron, copper, gold with one metal in the wrong order")],
    B(P("p1"), S(P("p2a"), P("p2b"), P("p2c"), cap=1)),
    "Correct order (most reactive at the top) scores 2. If 2 marks not obtained, 1 mark for 1 pair reversed or complete reversal; the Guidance NOTE also gives 1 mark for one metal in the wrong order.",
    [(["p1"], 2), (["p2a"], 1), (["p2b"], 1), (["p2c"], 1), (["p2a", "p2c"], 1), ([], 0)]))
from fixes_v2 import FIX
E += FIX["0620_s26_ms_33"]
write("0620_s26_ms_33", E)
