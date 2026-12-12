# 0620 2023+ u2 verification (independent verifier thread, 2026-12-12)

## Re-check at a1a5b1ac (PR 538 blank labels): 5 leaves, all pass
Changed leaves: m24_32 4f_i (blank after 'C2H4 +' and blank after the arrow), s24_31 8b_i (temperature / pressure),
s24_31 3d_iii, s24_32 3d_iii, s24_33 3b_iii (from / to). Each point names its own line and scores only there; text and
marks unchanged. Leafdiff against c608a58c touches only these 5 leaves; the s24_32 Q6 relabel is intact (post script
re-run changes nothing). Scan: only known hits.


## Re-verification at ea20be9f (all 13 stems pass)

Every blocking finding is fixed, checked against the printed MS and QP pages:
- s24_32 Q6: the '6(e)(ii)' row is now 6d_ii under 6d (QP 6(d)(ii) [1]) and the '6(f)' row is now leaf 6e (QP 6(e) [3]),
  both with a misprint note; the empty group 6e is gone. Text, flags and rules are unchanged apart from id, parent and
  note. post/0620_s24_ms_32.py: re-running it on the committed file changes nothing. Note for the integrator: the
  relabel is not an overlay, so if this stem is ever re-assembled the post script has to run again after assembly.
- s24_52 2f and 2j: best(M1 + M2, formula = 2). 2g: each observation now names its own litmus paper.
- w24_31 3d_i and w24_32 3e: 'pure' flagged on its own alternative, the other M2 routes unflagged, notes corrected.
- w24_33 1a: split into 1a_i Zn [1] and 1a_ii Ca [1] (misprinted '1a(ii)' noted).
Nothing else changed: only these five corpus files differ from 8c224cfe, and only in these leaves.
Scan at ea20be9f: 7 hits, all known and judged (C11 s24_31 5d/5e and w24_33 7c_ii, S6 s24_51 1a and w24_53 1a, S7
w24_31 3d_i and w24_32 3e, a false positive because best() carries the "any one"). The S4 and S5 hits are gone.
Leaf totals equal the paper maxima on all 13 stems. The should-fix list below still stands, minus 2f and 2j.


Every leaf of all 13 schemes checked (make_packets.py --check-all, tools @ 9ba003a24) against the printed MS
page images (papacambridge PDFs, sha256 identical to the author's overlays) and the QPs. First pass at 0e0b68fa;
the 16 leaves the author replaced in 002b7d23 were re-checked against the print at 002b7d23 (all ok now).
scheme_defect_scan.py --pdf-dir --require-pdf --all-subjects at 0e0b68fa: 9 hits, judged (C11 on s24_31 5d/5e and
w24_33 7c_ii "(2)HCl" = printed coefficient; S6 on s24_51 1a / w24_53 1a = line wrap, ok; S7 on w24_31 3d_i /
w24_32 3e = false positive on the cap, but see blocking; S4 w24_31 4a_iii and S5 w24_33 1a_i = real).
Leaf totals match the paper maxima on every stem.

## Verdict per stem (at 002b7d23)

| stem | verdict | blocking |
|---|---|---|
| 0620_m24_ms_32 | pass (1 nit) | |
| 0620_m24_ms_52 | pass (1 nit) | |
| 0620_s24_ms_31 | pass (5 should-fix) | |
| 0620_s24_ms_32 | BLOCKED | 6e_ii, 6f |
| 0620_s24_ms_33 | pass (nits) | |
| 0620_s24_ms_51 | pass (1 should-fix) | |
| 0620_s24_ms_52 | BLOCKED | 2g, 2f, 2j |
| 0620_s24_ms_53 | pass (2 should-fix) | |
| 0620_w24_ms_31 | BLOCKED | 3d_i |
| 0620_w24_ms_32 | BLOCKED | 3e |
| 0620_w24_ms_33 | BLOCKED | 1a_i |
| 0620_w24_ms_52 | pass (1 nit) | |
| 0620_w24_ms_53 | pass (2 should-fix) | |

## Blocking findings (for the fixer)

1. s24_32 6e_ii / 6f: the MS misprints the labels. QP p12 numbers them 6(d)(ii) "State one way of reducing the
   emissions of nitrogen dioxide in cars [1]" and 6(e) [3] (diffusion, Fig. 6.2); there is no 6(f). JSON has
   6e_ii under a 0-mark parent 6e and a 6f leaf, and no 6d_ii. Rename to 6d_ii (parent 6d) and 6e (a leaf, 3 marks),
   with a note on the misprint.
2. s24_52 2g: MS prints "(turns) blue (1)" / "(stays) blue / no change (1)" for the QP's "damp red litmus paper" and
   "damp blue litmus paper". Labels dropped, so "red: no change; blue: blue" scores 2 instead of 1. Add the labels.
3. w24_31 3d_i: MS p8 prints "(only) **pure** water melts / freezes at 0 °C" (pure bold + underlined) and "lower"
   underlined; the leaf flags neither and its notes tell the marker the underline is not a requirement. "Cool it,
   water freezes at 0 °C" gets 2 instead of 1. Flag the underline on that alternative and fix the note.
4. w24_32 3e: MS p7 prints "(only) pure water boils at 100 °C" with "pure" underlined in that alternative only; not
   flagged, and the notes claim an underlined "lower" that is not printed. "Heat it, water boils at 100 °C" gets 2
   instead of 1.
5. w24_33 1a_i: MS p6 prints 1(a)(i) Zn [1] and a misprinted "1a(ii)" Ca [1]; QP has (i) brass and (ii) flame test.
   JSON merges both into one 2-mark 1a_i and has no 1a_ii. Split into 1a_i Zn and 1a_ii Ca.

## Should-fix (fix with the blocking ones)

Unflagged bold words where the word is already in the point text: s24_31 3d_ii "colour", 4b_iii "dissolves",
6e_ii "flue gas", 8a_ii "only"; s24_51 2d_ii "not"; s24_52 2c_ii "not", 3 aqueous MP6 "solution";
s24_53 1d / 1g "and"; w24_31 4a_ii "only"; w24_32 7b_iv "energy", 8c "far". Raised to blocking after u3 (same class as s25_52 2e/2h): s24_52 2f "BaCO3 scores both marks" and 2j
"NH4Cl = 2 marks" sit in p2's 1-mark text with no best route, so the formula alone gets 1 instead of 2; encode
best(sum(M1, M2), formula = 2). Other: s24_31 5d point "430(2)" keeps
the tariff (should read 430); s24_52 2f "BaCO3 scores both marks" and 2j "NH4Cl = 2 marks" sit inside p2 only, not
in notes; s24_52 3 "A correct formula" / "R adding acid to filtrate" only in point text; w24_53 1f "oC/s" should be
"°C / s"; w24_53 1g notes cite another paper's "mark in pairs" instead of the printed "Any 2 pairs from:".

## Author's judgement calls

- Renamed duplicate labels: s24_33 2b->2f, s24_52 1f->1g, w24_31 2d_i->2d_ii, w24_32 3d_i->3d_ii are all correct
  per the QP numbering and marks (a note recording the misprint would help).
- s24_53 1f (2 marks, three methods, best of): matches the print.
- m24_32 6e_vi holds ⇌ (U+21CC) as printed.
- w24_52 1b and w24_53 1b split M1 (1), M2+M3 (2), M4 (1): faithful (M2 and M3 is one printed row).
- w24_53 1g two capped sums with required_with: same total as "any 2 pairs"; see should-fix on the note.
- 3d_i / 3e underline judgement: not accepted, see blocking 3 and 4.
- Displayed formulae described in words (m24_32 2e_i, s24_32 4a_i, w24_33 4d_ii): faithful, not faked.
