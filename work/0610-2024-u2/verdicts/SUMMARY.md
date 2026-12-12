# Verification: 0610 2023+ u2 (independent verifier thread, cloud, unsigned)

Branch commit checked: 4f9e1048. All 30 PDFs (15 MS + 15 QP) re-fetched from the URLs in sources.json; every sha256
matches. Packets from make_packets.py (tools/scheme-pipeline-import @ 9ba003a2) with --check-all: all 415 leaves
compared with the printed page image (QP where a leaf depends on a blank, table, figure, line, tick or circle). No
model API used. Structure: every scheme sums to its maximum (80 for P3/P4, 40 for P5), attainable == marks for
every rule, no 0-mark, empty or parent leaves. Penalty leaves: all 18 counted; every 2+ mark leaf has one zero-mark
extras point per possible extra answer.

scheme_defect_scan.py (--pdf-dir): 3 hits, all false positives as the author says: m24_52 1b_ii S7 ("[5]" is not a
cap), s24_33 S1 (the 2(a) ticks are stated row by row), w24_51 1b_iii S6 ("where the measurements were taken from ;"
is its own printed row). Defect (4), M/A dependency or "show your working" as independent points: not present (no
M/A/C notation in any MS, no QP says "show your working").

Result: 15/15 pass, 0 blocking.

| stem | ok | nit | should-fix | blocking |
|---|---|---|---|---|
| 0610_m24_ms_32 | 38 | 0 | 0 | 0 |
| 0610_m24_ms_52 | 18 | 0 | 0 | 0 |
| 0610_s24_ms_31 | 41 | 0 | 0 | 0 |
| 0610_s24_ms_32 | 38 | 1 | 0 | 0 |
| 0610_s24_ms_33 | 35 | 0 | 0 | 0 |
| 0610_s24_ms_43 | 33 | 0 | 0 | 0 |
| 0610_s24_ms_51 | 18 | 0 | 0 | 0 |
| 0610_s24_ms_52 | 17 | 0 | 0 | 0 |
| 0610_s24_ms_53 | 16 | 0 | 0 | 0 |
| 0610_w24_ms_31 | 36 | 0 | 0 | 0 |
| 0610_w24_ms_33 | 42 | 0 | 0 | 0 |
| 0610_w24_ms_41 | 29 | 0 | 0 | 0 |
| 0610_w24_ms_51 | 17 | 1 | 0 | 0 |
| 0610_w24_ms_52 | 16 | 0 | 1 | 0 |
| 0610_w24_ms_53 | 17 | 0 | 1 | 0 |

Should-fix:
- w24_52 1a_ii: guidance example "(the rate of) photosynthesis is, faster / AW, at a high(er) light (intensity)" has
  the "er" of "faster" solidly underlined (comparative required); notes copy the text without the underline and no
  condition records it.
- w24_53 2b_i: "all bars plotted accurate to ± half small square" underlines "all" as an examiner instruction, but
  the leaf puts "all" in underlined_required on p3 (a word the candidate would have to write). Move it to a condition.
Nits: s24_32 1b_i "17(⁰C)" superscript zero for the degree sign; w24_51 3b_i point text doubles "leaf leaf".

Ladders checked by hand with the engine's rules: s24_32 2b_i (3 lines, 2 marks, "R each additional line"):
full 2, full + 1 extra 1 (relies on the explicit "no additional line" condition on the all-correct point p4),
2 right 1, 2 right + 1 wrong 1. Also s24_31 4d, s24_43 1b_ii, m24_32 2c, s24_32 6a_i, w24_31 5b give the printed
totals. Author's calls agreed: wavy lines in m24_52 1(a)(iv) and w24_41 3(d) are spell-check marks, not underlines;
m24_52 2(a)(ii) 77 / 78 / 79 mm; w24_31 2(b)(ii) food-chain split; Xᴮ / Xᵇ in w24_41 5(b).

Unsigned (cloud thread).

## Re-check at f2f1507d (integrator gate-scan fixes)

Leaf diff against 4f9e1048: exactly s24_32 1a_i and s24_53 1a_vi changed; totals unchanged. Both ok. 15/15 pass.
- s24_32 1a_i: each side of the word equation tied to its side of the arrow; a reversed equation scores 0.
- s24_53 1a_vi: printed "must match": best of (cutting + its method) or (hydrogen peroxide + its method); each
  method credited only with its own hazard.
