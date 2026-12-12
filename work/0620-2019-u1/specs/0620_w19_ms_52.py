from ovl import P, S, B, cell, write
st = "0620_w19_ms_52"
ERR = ["heat losses", "use of a measuring cylinder", "imprecise thermometer / temperature not accurate",
       "experiment only done once", "readings taken every 30 s"]
IMP = ["use a lid / lag the apparatus", "use a pipette / burette", "use more accurate / precise thermometer",
       "repeat and average / compare", "more frequent readings to give smoother graph"]
cell(st, "1f", "1", 4, 4,
     "two sources of error: (2)\ne.g. heat losses / use of a measuring cylinder / imprecise thermometer / temperature not accurate / "
     "experiment only done once / readings taken every 30 s\ntwo improvements: (2)\ne.g. use a lid / lag the apparatus / use a pipette / "
     "burette / use more accurate / precise thermometer / repeat and average / compare / more frequent readings to give smoother graph",
     [P("source of error: " + e) for e in ERR] + [P("improvement: " + i) for i in IMP],
     rule=S(S(1, 2, 3, 4, 5, cap=2), S(6, 7, 8, 9, 10, cap=2)), qtype="explanation",
     notes="Two marks for two sources of error and two marks for two improvements (question paper lines: source of error 1, improvement 1, "
           "source of error 2, improvement 2; [4]). The printed lists are examples ('e.g.'), so other valid sources of error or improvements also score. "
           "A source of error scores only on a source-of-error line and an improvement only on an improvement line.",
     tests=[(["p1", "p2", "p3"], 2), (["p6"], 1), (["p1", "p6", "p7", "p8"], 3)])
PLAN = ["add dilute nitric acid to the mixture", "in named container", "stir",
        "until reaction stops / fizzing stops / excess acid", "filter", "wash residue with water",
        "dry residue between pressed filter papers / drier"]
cell(st, "3", None, 6, 7, "any 6 from: (max 6)\n• " + "\n• ".join(PLAN), [P(p) for p in PLAN], qtype="explanation",
     notes="Plan: 1 mark each for any 6 of the seven points, max 6.",
     tests=[(["p1", "p2", "p3"], 3), (["p7"], 1)], base_leaf=True,
     base_state="det leaf: marks cell 'max 6' read as a minted 1 (reconcile refused the stem)")
write(st)
