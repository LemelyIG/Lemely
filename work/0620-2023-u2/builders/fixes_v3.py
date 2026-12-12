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

CC = ("QP {q}: state the colour change of the {ind}; answer line 'from ... to ...'. "
      "{a} scores only as the 'from' colour and {b} only as the 'to' colour.")
FIX3.update({
"0620_s24_ms_31": [
    fx("8b_i", "8b", 2, 10, "300 (°C)(1)\n60 (atm) (1)",
       [pt("p1", "temperature: 300 (°C)"), pt("p2", "pressure: 60 (atm)")], S(P("p1"), P("p2")),
       "QP 8(b)(i): state the temperature and pressure for the catalytic addition of steam to ethene; answer lines 'temperature ... °C' and 'pressure ... atm'. Each value scores only on its own line.",
       [(["p1", "p2"], 2), (["p1"], 1), (["p2"], 1), ([], 0)],
       "2915a98c64676580268fb23cd7e1d76c7d76ddf3adfae67638aaa6863f9c6a4e", "bare values not tied to the temperature / pressure lines", cls="answer_line_label"),
    fx("3d_iii", "3d", 2, 7, "pink / red (1)\nto yellow (1)",
       [pt("p1", "from: pink / red"), pt("p2", "to: yellow")], S(P("p1"), P("p2")),
       CC.format(q="3(d)(iii)", ind="methyl orange as dilute sodium hydroxide is added to it in acid until the sodium hydroxide is in excess", a="pink / red", b="yellow"),
       [(["p1", "p2"], 2), (["p1"], 1), (["p2"], 1), ([], 0)],
       "73b84ce0039014df16235e1bbf1648a6d3be36f6f6f9a702521ef56e93e65f92", "the 'from' colour was not labelled", cls="answer_line_label"),
],
"0620_m24_ms_32": [
    fx("4f_i", "4f", 2, 7, "H2O (1)\nC2H5OH (1)",
       [pt("p1", "first blank, after C₂H₄ +: H₂O"), pt("p2", "second blank, after →: C₂H₅OH")], S(P("p1"), P("p2")),
       "QP 4(f)(i): complete the symbol equation C₂H₄ + ........ → ........ for ethene reacting with steam. H₂O fills the reactant blank and C₂H₅OH the product blank; each scores only in its own blank.",
       [(["p1", "p2"], 2), (["p1"], 1), (["p2"], 1), ([], 0)],
       "92502bf3037c9e9c4ec49d019c06ad3a3578c926b27a2dfb5300e6f7192795ed", "equation blanks not tied to their place in the equation", cls="answer_line_label"),
],
"0620_s24_ms_32": [
    fx("3d_iii", "3d", 2, 6, "blue (1)\nto colourless (1)",
       [pt("p1", "from: blue"), pt("p2", "to: colourless")], S(P("p1"), P("p2")),
       CC.format(q="3(d)(iii)", ind="thymolphthalein as dilute hydrochloric acid is added to it in aqueous sodium hydroxide until the acid is in excess", a="blue", b="colourless"),
       [(["p1", "p2"], 2), (["p1"], 1), (["p2"], 1), ([], 0)],
       "f1176775c20cd78e99df685b27ba48814d42cff3be2ce07b08778181fad330f9", "the 'from' colour was not labelled", cls="answer_line_label"),
],
"0620_s24_ms_33": [
    fx("3b_iii", "3b", 2, 6, "blue (1)\nto red / pink (1)",
       [pt("p1", "from: blue"), pt("p2", "to: red / pink")], S(P("p1"), P("p2")),
       CC.format(q="3(b)(iii)", ind="litmus as dilute hydrochloric acid is added to it in alkaline solution until the acid is in excess", a="blue", b="red / pink"),
       [(["p1", "p2"], 2), (["p1"], 1), (["p2"], 1), ([], 0)],
       "4feee6ac2b3b24ffbacf31d07d18a2d900e97eb91a7f23abb63237c971539ce0", "the 'from' colour was not labelled", cls="answer_line_label"),
],
})
