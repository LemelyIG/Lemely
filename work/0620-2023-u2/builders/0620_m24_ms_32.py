from ovl import B, P, S, entry, pt, write

E = []
E.append(entry("2e_iii", "2e", 2, 6,
    "102 (2)\nif 2 marks not scored 1 mark for 10 (for H)\nOR 32 (for O)",
    [pt("p1", "102", 2), pt("p2a", "10 (for H)"), pt("p2b", "32 (for O)")],
    B(P("p1"), S(P("p2a"), P("p2b"), cap=1)),
    "102 scores 2. If 2 marks not scored, 1 mark for 10 (for H) OR 32 (for O).",
    [(["p1"], 2), (["p2a"], 1), (["p2a", "p2b"], 1), (["p1", "p2a"], 2), ([], 0)]))
E.append(entry("3a_ii", "3a", 2, 6,
    "1 mark each for any two of:\n• density increases\n• melting point decreases\n• reactivity increases",
    [pt("p1", "density increases"), pt("p2", "melting point decreases"), pt("p3", "reactivity increases")],
    S(P("p1"), P("p2"), P("p3"), cap=2),
    "1 mark each for any two of the three.",
    [(["p1", "p2"], 2), (["p1", "p2", "p3"], 2), (["p3"], 1)]))
E.append(entry("5d", "5", 2, 8,
    "yttrium < nickel < samarium < strontium (2)\nif 2 marks not scored: 1 mark if one consecutive pair reversed\nOR strontium < samarium < nickel < yttrium",
    [pt("p1", "yttrium < nickel < samarium < strontium", 2),
     pt("p2a", "the order yttrium < nickel < samarium < strontium with one consecutive pair reversed"),
     pt("p2b", "strontium < samarium < nickel < yttrium")],
    B(P("p1"), S(P("p2a"), P("p2b"), cap=1)),
    "Correct order scores 2. If 2 marks not scored: 1 mark if one consecutive pair is reversed OR for the whole order reversed (strontium < samarium < nickel < yttrium).",
    [(["p1"], 2), (["p2a"], 1), (["p2b"], 1), (["p2a", "p2b"], 1)]))
E.append(entry("6e_vi", "6e", 1, 9,
    "6(e)(vi)  [reversible reaction sign drawn as a glyph: ⇌] | 1",
    [pt("p1", "⇌ (the sign for a reversible reaction)")],
    None,
    "The printed answer is the reversible reaction sign ⇌, written in the box of 2SO2 + O2 [ ] 2SO3 (QP 6(e)(vi)).",
    [], cls="det_blank_glyph", base_sha="d24748d2e87bb486fcb1472fd3b871682630edf236e9448a6f8ba78e58d0edc2",
    base_state="det leaf with no answer points: the printed answer is a drawn glyph (⇌) that text extraction drops"))
from fixes_v2 import FIX
E += FIX["0620_m24_ms_32"]
from fixes_v3 import FIX3
E += FIX3["0620_m24_ms_32"]
write("0620_m24_ms_32", E)
