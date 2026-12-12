from ovl import B, P, S, entry, pt, write

E = [entry("2g", "2", 2, 7,
    "copper ((II)) carbonate = 2\nCuCO3 = 2\nOr any two from\n• copper / Cu2+\n• carbonate / CO32-\n• hydrated / contains water",
    [pt("p1", "copper ((II)) carbonate / CuCO₃", 2),
     pt("p2a", "copper / Cu²⁺"), pt("p2b", "carbonate / CO₃²⁻"), pt("p2c", "hydrated / contains water")],
    B(P("p1"), S(P("p2a"), P("p2b"), P("p2c"), cap=2)),
    "copper((II)) carbonate or CuCO₃ = 2 marks. Or any two from: copper / Cu²⁺; carbonate / CO₃²⁻; hydrated / contains water (1 mark each).",
    [(["p1"], 2), (["p2a", "p2b"], 2), (["p2c"], 1), (["p2a", "p2b", "p2c"], 2)])]
E.append(entry("1f", "1", 2, 6,
    "M1 Place one reagent in tube inside boiling tube/flask | 1\nM2 Tip tube to start reaction\nOR | 1\nM1 Use a divided flask\nM2 Tip flask to start reaction\nOR\nM1 suspend the magnesium (above the acid) in the flask\nM2 Tip the flask",
    [pt("a1", "M1 Place one reagent in tube inside boiling tube/flask"), pt("a2", "M2 Tip tube to start reaction"),
     pt("b1", "M1 Use a divided flask"), pt("b2", "M2 Tip flask to start reaction"),
     pt("c1", "M1 suspend the magnesium (above the acid) in the flask"), pt("c2", "M2 Tip the flask")],
    B(S(P("a1"), P("a2")), S(P("b1"), P("b2")), S(P("c1"), P("c2"))),
    "2 marks (QP 1(f) [2]): M1 and M2 from one of three methods: reagent in a tube inside the boiling tube / flask then tip the tube; OR a divided flask then tip the flask; OR magnesium suspended above the acid in the flask then tip the flask.",
    [(["a1", "a2"], 2), (["b1", "b2"], 2), (["c1"], 1), (["a1", "b2"], 1)],
    cls="det_wrong_marks", base_sha="cd0fef8e3968d88b115f9ad4689255877195dac9ea085fa16fefd9556dbe7787",
    base_state="det leaf with marks 1 and two run-together points; printed question is worth 2 (Marks column 1 + 1, QP [2])"))
write("0620_s24_ms_53", E)
