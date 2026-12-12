from ovl import B, P, S, entry, pt, write

E = [entry("1g", "1", 4, 6,
    "Any 2 pairs from:\nerror: heat gain\nimprovement: insulate / (use a) lid / (use a) polystyrene (cup)\nerror: (volume of water due to using a) measuring cylinder\nimprovement: (use a) burette\nerror: water already in boiling tube for Experiment 2\nimprovement: dry / clean / new boiling tube",
    [pt("e1", "error: heat gain"),
     pt("i1", "improvement: insulate / (use a) lid / (use a) polystyrene (cup)", required_with="e1"),
     pt("e2", "error: (volume of water due to using a) measuring cylinder"),
     pt("i2", "improvement: (use a) burette", required_with="e2"),
     pt("e3", "error: water already in boiling tube for Experiment 2"),
     pt("i3", "improvement: dry / clean / new boiling tube", required_with="e3")],
    S(S(P("e1"), P("e2"), P("e3"), cap=2), S(P("i1"), P("i2"), P("i3"), cap=2)),
    "Any 2 pairs from the three error / improvement pairs (each error 1 mark, its improvement 1 mark). At most two errors and two improvements count; an improvement scores only with its own error (required_with). This equals the best two pairs (same structure as the verified corpus leaf 0610_m26_ms_62 1a_vi, printed 'mark in pairs').",
    [(["e1", "i1", "e2", "i2"], 4), (["e1", "i1", "e2", "i2", "e3", "i3"], 4), (["e1", "e2", "e3"], 2), (["e1", "i1", "e3"], 3)])]
E.append(entry("1b", "1", 4, 5,
    "M1 suitable linear scale on y-axis | 4\nM2 and M3 all points plotted correctly\nM4 best-fit lines AND labelled",
    [pt("p1", "M1 suitable linear scale on y-axis"),
     pt("p2", "M2 and M3 all points plotted correctly", 2),
     pt("p3", "M4 best-fit lines AND labelled")],
    S(P("p1"), P("p2"), P("p3")),
    "M1 scale (1), M2 and M3 all points plotted correctly (2), M4 best-fit lines AND labelled (1). 4 marks.",
    [(["p1", "p2", "p3"], 4), (["p1", "p3"], 2), (["p2"], 2)], cls="C10",
    base_sha="194c15be5487c95efd8c77f2e0359cd52bd07c4a7abcefdb6a292dca91ddfd6f",
    base_state="det leaf with the four printed marks M1-M4 run together as one 4-mark point"))
write("0620_w24_ms_53", E)
