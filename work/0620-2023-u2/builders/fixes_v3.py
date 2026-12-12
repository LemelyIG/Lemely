"""Third pass (verifier verdicts 17536df6 and 8c224cfe): blocking findings on det leaves.
Each entry replaces one det leaf (base sha = det leaf before the fix) or creates a leaf the
det tree lacks. s24_32 6e_ii/6f relabel is done after assembly by post/0620_s24_ms_32.py,
because a replace overlay cannot move a leaf to another parent."""
from ovl import B, P, S, entry, pt


def fx(qid, parent, marks, page, printed, points, rule, notes, tests, sha, why, cls="det_text_fix"):
    return entry(qid, parent, marks, page, printed, points, rule, notes, tests,
                 cls=cls, base_sha=sha, base_state=f"det leaf: {why}")


FN = ("The scheme prints the two ion marks (M1, M2) and then '{f}': the correct formula alone scores both marks. "
      "Encoded as best(M1 + M2, formula worth 2).")

FIX3 = {
"0620_s24_ms_52": [
    fx("2f", "2", 2, 6, "M1 barium / Ba2+\nM2 carbonate / CO32–\n\nBaCO3 scores both marks",
       [pt("p1", "M1 barium / Ba²⁺"), pt("p2", "M2 carbonate / CO₃²⁻"), pt("p3", "BaCO₃", 2)],
       B(S(P("p1"), P("p2")), P("p3")), FN.format(f="BaCO3 scores both marks"),
       [(["p1", "p2"], 2), (["p3"], 2), (["p1"], 1), (["p2"], 1), ([], 0)],
       "1a54a1b60ee36cc89b2b289c72f68955a7c6a86d4af9b631990b8cc2c18e860f",
       "'BaCO3 scores both marks' folded into M2's 1-mark text, so the formula alone scored 1"),
    fx("2g", "2", 2, 6, "(turns) blue (1)\n(stays) blue / no change (1)",
       [pt("p1", "damp red litmus paper: (turns) blue"), pt("p2", "damp blue litmus paper: (stays) blue / no change")],
       S(P("p1"), P("p2")),
       "QP answer lines: 'damp red litmus paper' and 'damp blue litmus paper'. The scheme's first row answers the red paper and the second the blue paper; 1 mark each, each observation only for its own paper.",
       [(["p1", "p2"], 2), (["p1"], 1), (["p2"], 1), ([], 0)],
       "dcba135bce3e095a99991c910398281ea9b25dbdf7e753c84ae97f81439efd2b",
       "rows lost their lead-ins (damp red / damp blue litmus paper)"),
    fx("2j", "2", 2, 7, "M1 ammonium / NH4+\nM2 chloride / Cl–\nNH4Cl = 2 marks",
       [pt("p1", "M1 ammonium / NH₄⁺"), pt("p2", "M2 chloride / Cl⁻"), pt("p3", "NH₄Cl", 2)],
       B(S(P("p1"), P("p2")), P("p3")), FN.format(f="NH4Cl = 2 marks"),
       [(["p1", "p2"], 2), (["p3"], 2), (["p1"], 1), (["p2"], 1), ([], 0)],
       "a0433cd4b69e4dbce252544e95b4073e72c10fe40008ee8ac1fb354ebe9531c1",
       "'NH4Cl = 2 marks' folded into M2's 1-mark text, so the formula alone scored 1"),
],
"0620_w24_ms_33": [
    fx("1a_i", "1a", 1, 6, "1(a)(i)  Zn  1", [pt("p1", "Zn")], S(P("p1")),
       "QP 1(a)(i): the element in brass [1]. det had merged the next row (printed '1a(ii)' Ca) into this leaf.",
       [(["p1"], 1), ([], 0)], "c8632052f3246d397b2fddd5fb184e1dafdb6c3d70b3d44334de92c9ed63cc62",
       "two printed rows (1(a)(i) Zn and the misprinted label '1a(ii)' Ca) merged into one 2-mark leaf"),
    entry("1a_ii", "1a", 1, 6, "1a(ii)  Ca  1", [pt("p1", "Ca")], S(P("p1")),
          "QP 1(a)(ii): the element that produces an orange-red colour in a flame test [1]. The scheme prints the label as '1a(ii)'; det had merged this row into 1a_i.",
          [(["p1"], 1), ([], 0)], cls="misprinted_label",
          base_state="det merged this row (printed label '1a(ii)') into 1a_i"),
],
}
