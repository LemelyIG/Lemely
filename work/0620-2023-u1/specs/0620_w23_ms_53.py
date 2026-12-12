from ovl import P, S, B, cell, write
st = "0620_w23_ms_53"
cell(st, "2j", "2", 2, 7, "hydrochloric acid / HCl (2)\nor\nhydrogen (ions) / H+ (1)\nchloride (ions) / Cl– (1)",
     [P("hydrochloric acid / HCl", 2), P("hydrogen (ions) / H⁺"), P("chloride (ions) / Cl⁻")],
     rule=B(1, S(2, 3)),
     notes="hydrochloric acid / HCl (2); or hydrogen (ions) / H⁺ (1) and chloride (ions) / Cl⁻ (1).",
     tests=[(["p2"], 1), (["p2", "p3"], 2)])
V = "MP1 known / stated volume of hydrogen peroxide"
M = "MP2 add known / stated mass of catalyst"
C3 = "MP3 reaction done in a suitable container (test-tube / boiling tube / flask)"
C4 = "MP3 reaction done in a suitable container (test-tube / boiling tube / flask / beaker)"
T = "MP6 repeat at higher / different temperature(s)"
routes = [
    ("volume of gas in set time", [V, M, C3, "MP4 collect gas made in suitable graduated container",
                                   "MP5 measure volume after set time", T, "MP7 higher volume (in set time) is faster rate"]),
    ("time to get set volume of gas", [V, M, C3, "MP4 collect gas made in suitable graduated container",
                                       "MP5 measure time to get a set volume / measure time when no more gas collected / measure time for reaction to stop fizzing",
                                       T, "MP7 shorter time is faster rate"]),
    ("mass loss in a set time", [V, M, C4, "MP4 apparatus on balance", "MP5 measure mass loss at set time", T,
                                 "MP7 higher mass loss (in set time) is faster rate"]),
    ("time to get set mass loss", [V, M, C4, "MP4 apparatus on balance",
                                   "MP5 measure time for set mass loss / measure time when no more change in mass", T,
                                   "MP7 shorter time is faster rate"]),
    ("measure time to stop reacting", [V, M, C4, "MP4 observe bubbles / collect gas until no more made / weigh until constant",
                                       "MP5 measure time for bubbles / fizzing", T, "MP7 shorter time is faster rate"]),
]
pts, printed = [], ["any 6 from:"]
for i, (name, mps) in enumerate(routes):
    if i:
        printed.append("OR")
    printed.append(name)
    printed += mps
    pts += [P(f"{name}: {t}") for t in mps]
printed.append("max 6")
cell(st, "3", None, 6, 8, "\n".join(printed), pts,
     rule=B(*[S(*range(7 * k + 1, 7 * k + 8), cap=6) for k in range(5)]),
     qtype="explanation",
     notes="Plan: five alternative methods (volume of gas in a set time; time to get a set volume of gas; mass loss in a set time; "
           "time to get a set mass loss; time to stop reacting), each with MP1–MP7; any 6 from one method, max 6.",
     tests=[(["p1", "p2", "p3", "p4", "p5", "p6", "p7"], 6), (["p29", "p30", "p35"], 3), (["p1", "p9", "p16"], 1)])
write(st)
