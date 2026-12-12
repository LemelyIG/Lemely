from ovl import P, S, B, cell, write
import sys
st = sys.argv[1] if len(sys.argv) > 1 else "0620_w19_ms_53"
DET = "det leaf: labelled answer lines lost their labels"

cell(st, "1b", "1", 2, 4, "yellow 1\norange / pink / red 1",
     [P("from: yellow"), P("to: orange / pink / red")], base_leaf=True, base_state=DET,
     notes="Question paper answer line reads 'from ... to ...'. The first colour scores only on the 'from' blank and the second only on the 'to' blank.",
     tests=[(["p1"], 1), (["p2"], 1)])
cell(st, "1d_i", "1d", 1, 4, "(Experiment) 3 (needed smallest)\nand\n(Experiment) 2 (needed largest) 1",
     [P("smallest volume: (Experiment) 3 and largest volume: (Experiment) 2")], base_leaf=True, base_state=DET,
     notes="One mark needs both blanks correct ('and' in the scheme): Experiment 3 on the 'smallest volume' sentence and Experiment 2 on the 'largest volume' sentence.")
cell(st, "1d_iii", "1d", 1, 4, "most concentrated S\nR\nleast concentrated T 1",
     [P("most concentrated: S; middle: R; least concentrated: T")], base_leaf=True, base_state=DET,
     notes="One mark for the whole order on the three labelled lines: most concentrated S, then R, least concentrated T.")
cell(st, "1e", "1", 2, 4, "no effect / none 1\nconcentration of reactants not affected / unchanged / same 1",
     [P("effect on the results: no effect / none"), P("reason: concentration of reactants not affected / unchanged / same")],
     base_leaf=True, base_state=DET, qtype="explanation",
     notes="Question paper lines 'effect on the results' and 'reason'; each answer scores only on its own line.",
     tests=[(["p1"], 1), (["p2"], 1)])

METH = [("thermometric", "measure temperature (change)", "highest temperature (change) is most concentrated",
         "add (excess) hydrochloric acid"),
        ("precipitation of metallic hydroxide", "measure mass / height of precipitate", "most precipitate is most concentrated",
         "add (xs aqueous) copper sulfate (for example)"),
        ("gas produced", "measure volume of gas made", "largest volume is most concentrated", "add an ammonium salt or aluminium"),
        ("evaporation", "mass of solid", "most mass is most concentrated", "evaporate solution"),
        ("pH meter", "measure pH", "highest pH is most concentrated", "pH meter"),
        ("dissolving", "measure time taken for solid to dissolve", "shortest time is most concentrated",
         "aluminium / aluminium oxide / zinc / zinc oxide")]
pts, routes = [], []
for m, a, b, c in METH:
    n = len(pts)
    pts += [P(f"MP1 measurement to be taken ({m}): {a}"), P(f"MP2 use of results to draw conclusion ({m}): {b}"),
            P(f"MP3 reactant / method ({m}): {c}")]
    routes.append(S(n + 1, n + 2, n + 3))
printed = ("MP1 measurement to be taken\nMP2 use of results to draw conclusion\nMP3 reactant / method 3\n" +
           "\n".join(f"{m}\n• {a}\n• {b}\n• {c}" for m, a, b, c in METH))
cell(st, "1g", "1", 3, 5, printed, pts, rule=B(*routes), qtype="explanation", base_leaf=True,
     base_state="det leaf: all six methods packed into one MP3 point",
     notes="Three marks for one alternative method (no indicator): MP1 the measurement to be taken, MP2 how the results show the order "
           "of concentration, MP3 the reactant / method. The scheme lists six methods, each giving its own MP1, MP2 and MP3; the "
           "candidate is marked on the method they describe (best single method).",
     tests=[(["p1", "p2"], 2), (["p1", "p5", "p9"], 1), (["p16"], 1)])

PLAN = ["known volume / amount of (distilled) water", "initial temperature (of water before solid is added)",
        "add measured mass / stated mass of potassium nitrate or ammonium chloride", "stir / mix / dissolve / swirl / shake",
        "final temperature of solution / temperature every 30 s",
        "repeat with (same mass of) other solid (and volume / amount of water) OR measured mass of other solid",
        "greater temperature change / decrease OR lowest final temperature is larger energy change / calculate energy change per gram"]
cell(st, "3", None, 6, 7, "any six from: max 6\n• " + "\n• ".join(PLAN), [P(p) for p in PLAN], qtype="explanation",
     notes="Plan: 1 mark each for any six of the seven points, max 6.", tests=[(["p1", "p2", "p3"], 3), (["p7"], 1)],
     base_leaf=True, base_state="det leaf: marks cell 'max 6' read as a minted 1 (reconcile refused the stem)")
write(st)
