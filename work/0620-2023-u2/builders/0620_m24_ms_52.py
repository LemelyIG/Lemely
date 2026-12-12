from ovl import B, P, S, entry, pt, write

E = []
E.append(entry("2a", "2", 3, 6,
    "M1 universal indicator paper turns blue | 1\nand any 2 from: | 2\n• white / brown / yellow / purple vapour / fumes / gas / smoke\n• solid becomes pink\n• solid near mouth of tube",
    [pt("p1", "M1 universal indicator paper turns blue"),
     pt("p2a", "white / brown / yellow / purple vapour / fumes / gas / smoke"),
     pt("p2b", "solid becomes pink"),
     pt("p2c", "solid near mouth of tube")],
    S(P("p1"), S(P("p2a"), P("p2b"), P("p2c"), cap=2)),
    "M1 (1 mark) universal indicator paper turns blue, and any 2 from the three observations (1 mark each). 3 marks.",
    [(["p1", "p2a", "p2b"], 3), (["p1", "p2a", "p2b", "p2c"], 3), (["p2a", "p2b", "p2c"], 2), (["p1"], 1)]))
E.append(entry("3", None, 6, 7,
    "Any 6 from:\nMP1 use a known / measured / stated / fixed volume of dilute sulfuric acid.\nMP2 add a known / measured / stated / fixed mass of zinc\nMP3 measure time to collect a set volume of gas / measure the volume of gas collected in a set time OR time until no more fizzing OR no more gas made OR time until no more solid OR time until no more mass loss OR time until no more gas collected OR measure mass loss / gas volume in set time\nMP4 use of suitable reaction vessel – (conical) flask, test-tube, boiling tube OR gas syringe / inverted measuring cylinder to collect gas\nMP5 repeat but add (a known mass / measure) of copper as well as zinc\nMP6 filter out the copper from the solution, (wash and) dry the copper and weigh the copper\nMP7 copper is a catalyst if mass does not change AND more gas collected in set time / time to collect set volume of gas is less / time to end is less\nmax 6\n(page 8: guidance table per method for MP1-MP6)",
    [pt("p1", "MP1 use a known / measured / stated / fixed volume of dilute sulfuric acid (Ignore amount / mass / moles / excess)"),
     pt("p2", "MP2 add a known / measured / stated / fixed mass of zinc (Ignore amount / volume / moles / excess)"),
     pt("p3", "MP3 measure time to collect a set volume of gas / measure the volume of gas collected in a set time OR time until no more fizzing OR no more gas made OR time until no more solid OR time until no more mass loss OR time until no more gas collected OR measure mass loss / gas volume in set time"),
     pt("p4", "MP4 use of suitable reaction vessel – (conical) flask, test-tube, boiling tube OR gas syringe / inverted measuring cylinder to collect gas"),
     pt("p5", "MP5 repeat but add (a known mass / measure) of copper as well as zinc"),
     pt("p6", "MP6 filter out the copper from the solution, (wash and) dry the copper and weigh the copper"),
     pt("p7", "MP7 copper is a catalyst if mass does not change AND more gas collected in set time / time to collect set volume of gas is less / time to end is less")],
    S(*[P(f"p{i}") for i in range(1, 8)], cap=6),
    "Any 6 from MP1-MP7 (1 mark each), max 6.",
    [([f"p{i}" for i in range(1, 8)], 6), (["p1", "p2", "p3"], 3), ([f"p{i}" for i in range(1, 7)], 6)]))
E[-1]["replace"]["marking_guidance"] = (
    "Guidance table (page 8), by method: time to make a known volume of gas / time to make a known number of bubbles / time to end of reaction / "
    "volume of gas in fixed time / bubbles of gas in fixed time / mass loss.\n"
    "MP1 known / specified / stated / measured VOLUME of sulfuric acid. Ignore amount / mass / moles / excess.\n"
    "MP2 known / specified / stated / measured MASS / WEIGHT of zinc. Ignore amount / volume / moles / excess.\n"
    "MP3 measure time to collect a set volume / amount of gas; measure time for a set number of bubbles; measure time until fizzing stops / no more gas made / "
    "time until all zinc dissolved / time until bubbles stop; measure the volume / amount of gas collected in a set time; count the number of bubbles in a set time; "
    "measure mass loss in a set time or time for set mass loss or time to mass stops changing.\n"
    "MP4 use of suitable reaction vessel – (conical) flask, test-tube, boiling tube (also beaker for the end-of-reaction and mass-loss methods). "
    "Allow gas syringe / inverted measuring cylinder over water (gas volume methods); Allow delivery tube dipping into beaker of water if no suitable reaction vessel (bubble methods); "
    "for time to end of reaction, if collecting gas then allow gas syringe / inverted measuring cylinder.\n"
    "MP5 repeat with copper added.\n"
    "MP6 weigh the copper or even just a visual inspection 'look at copper to see if changed'.")
write("0620_m24_ms_52", E)
