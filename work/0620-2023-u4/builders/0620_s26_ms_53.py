"""0620_s26_ms_53: three det leaves fixed against the printed scheme (pages 9-10) and the QP.

2(b)(iv): printed Marks cell blank; QP bracket [1]; det minted 1 -> read it as 1.
2(c) and 2(d)(i): printed Marks cell shows 1, but each row holds M1 and M2, the QP bracket is [2]
and the paper totals 40 only with 2 each (2(d)(i) guidance also gives 'soluble white ppte' two ticks).
Split each into two 1-mark points.
"""
from ovl import P, S, entry, pt, write

E = [
    entry("2b_iv", "2b", 1, 9,
          "2(b)(iv) | Effervescence | [Marks blank] | Allow bubbling / fizzing\nReject additional incorrect observations",
          [pt("p1", "Effervescence", accept=["bubbling", "fizzing"])], P("p1"),
          "Allow bubbling / fizzing. Reject additional incorrect observations. Printed Marks cell is blank; QP bracket [1].",
          [(["p1"], 1), ([], 0)], cls="det_text_fix",
          base_sha="c8d887dccddfcb068feb2d3a6cb006787bc5de2f5d30923e55c0713f1dd5822e",
          base_state="det minted 1 mark for a blank Marks cell; QP bracket confirms [1]"),
    entry("2c", "2", 2, 9,
          "2(c) | M1 calcium\nM2 chloride | 1 | the name takes precedence over any formula\nincorrect formula but containing at least one correct ion e.g. CaSO4 = [1] e.g. ZnCl2 = [1]\nCa (not part of a formula) = 0\nCl (not part of a formula) = 0\nM2 Reject chlorine / chlorine ions",
          [pt("p1", "M1 calcium"), pt("p2", "M2 chloride", reject=["chlorine", "chlorine ions"])],
          S(P("p1"), P("p2")),
          "The name takes precedence over any formula. Incorrect formula but containing at least one correct ion scores [1], e.g. CaSO4 = [1], ZnCl2 = [1]. "
          "Ca (not part of a formula) = 0; Cl (not part of a formula) = 0. M2: reject chlorine / chlorine ions. "
          "Printed Marks cell shows 1 for the two-mark row; QP bracket [2] and the 40-mark total give 2.",
          [(["p1", "p2"], 2), (["p1"], 1), (["p2"], 1), ([], 0)], cls="det_text_fix",
          base_sha="e9d25715928df9be1c46ea3388f37648385acb389305206b76df3b5c2ef742a0",
          base_state="det read M1 and M2 as one point worth 1"),
    entry("2d_i", "2d", 2, 10,
          "2(d)(i) | M1 white precipitate\nM2 soluble | 1 | soluble white ppte ✓✓\nAllow ppte / ppt\nIgnore solid\nAllow colourless solution forms\nfor M2 to be awarded there must be some indication that a soild forms",
          [pt("p1", "M1 white precipitate", accept=["ppte", "ppt"]),
           pt("p2", "M2 (precipitate) soluble", accept=["colourless solution forms"], condition="only if the answer indicates that a solid forms")],
          S(P("p1"), P("p2")),
          "Soluble white ppte scores both marks. Allow ppte / ppt. Ignore solid. Allow colourless solution forms. "
          "For M2 to be awarded there must be some indication that a solid forms. "
          "Printed Marks cell shows 1 for the two-mark row; QP bracket [2] and the 40-mark total give 2.",
          [(["p1", "p2"], 2), (["p1"], 1), ([], 0)], cls="det_text_fix",
          base_sha="a553ef3d431076331fb9caabfda0bfbcc7fa9a7d453082a173d1b728be385717",
          base_state="det read M1 and M2 as one point worth 1"),
]
from fixes_v2 import FIX
E += FIX["0620_s26_ms_53"]
write("0620_s26_ms_53", E)
