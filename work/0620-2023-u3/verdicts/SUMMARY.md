# 0620 2023+ u3 verification (independent verifier thread, 2026-12-12)

## Re-check at 8d249a1e (PR 538 blank labels): 6 leaves, all pass
Changed leaves: w25_52 2f_ii and 2f_iii (dropwise / in excess), w25_32 4h_ii (reactant / temperature / pressure),
w25_32 5f_i (from / to), m25_32 4d (Table 4.1 cells; type now table), s25_33 7a (first and third boxes of Fig. 7.1).
Each point names its own line or box and scores only there; text and marks unchanged. Leafdiff against 524f1e44
touches only these 6 leaves. Scan: only the known S6 on w25_52 1a.


## Re-verification at 3f028fc2 (all 10 stems pass)

All 12 blocking leaves are fixed, checked against the printed MS and QP pages:
- s25_32 3c: best(310 = 2, working = 1), so a bare correct answer scores 2.
- s25_33 2a: split into 2a_i, 2a_ii and 2a_iii, 1 mark each, as printed.
- s25_52 1e: the printed 'lithium carbonate' is kept, the chloride wording is accepted, and a note flags the misprint.
- s25_52 2e and 2h, w25_52 2d, w25_53 2g: best(ions, formula = 2).
- w25_31 5h and w25_32 5g: each ion's shells, the gained electron (7 dots and 1 cross) and both charges are now
  described in words, faithful to the drawing.
- w25_33 6b_i [1] and 6d [2], as the QP prints, with notes on the scheme's Marks column; Q6 = 11. The post script
  changes nothing when re-run on the committed file.
Nothing else changed: only these leaves (and group 2a) differ from 8680c06e. The scan shows the same 16 hits as
before, all judged. Leaf totals equal the paper maxima on all 10 stems. The should-fix list below still stands.


Every leaf of all 10 schemes checked at ce79e781 (make_packets.py --check-all, tools @ 9ba003a24) against the
printed MS page images (papacambridge PDFs, sha256 identical to the author's overlays) and the QPs.
scheme_defect_scan.py --pdf-dir --require-pdf --all-subjects: 16 hits, judged (C11 "(1)" on s25_31 2b/2c/2d/4a_ii/
4b_ii/8a/8c and w25_33 2c = row mark kept in text, no merge, nit/should-fix; S6 w25_52 1a = line wrap;
S7 s25_32 4a_ii = carried by the 2-mark pair point, ok). Leaf totals match the paper maxima on every stem.

## Verdict per stem

| stem | verdict | blocking |
|---|---|---|
| 0620_m25_ms_32 | pass (1 should-fix) | |
| 0620_s25_ms_31 | pass (6 should-fix) | |
| 0620_s25_ms_32 | BLOCKED | 3c |
| 0620_s25_ms_33 | BLOCKED | 2a_i |
| 0620_s25_ms_52 | BLOCKED | 1e, 2e, 2h |
| 0620_w25_ms_31 | BLOCKED | 5h |
| 0620_w25_ms_32 | BLOCKED | 5g |
| 0620_w25_ms_33 | BLOCKED | 6b_i, 6d |
| 0620_w25_ms_52 | BLOCKED | 2d |
| 0620_w25_ms_53 | BLOCKED | 2g |

## Blocking findings (for the fixer)

1. Printed "formula = 2" route folded into the text of a 1-mark point, no best route (formula alone gets 1, not 2):
   s25_52 2e "FeI2 = 2", 2h "KNO3 = 2"; w25_53 2g "Fe(NO3)3 = 2"; w25_52 2d "(NH4)2SO4 = 2".
   Encode best(sum(M1, M2), formula = 2).
2. Dot-and-cross diagrams reduced to captions only (no electron arrangement): w25_31 5h ([K 2,8,8]+, [Cl 2,8,8 with
   7 dots + 1 cross]-), w25_32 5g (Na+ 2,8 crosses; F- 7 dots + 1 cross). "K+ ion correct" gives the marker nothing
   to judge against. Describe each printed ion as w25_33 5g does, or block the stem for the owner.
3. w25_33 6b_i / 6d: MS marks misprinted. QP prints 6(b)(i) [1] and 6(d) [2], Q6 [Total: 11]. Leaf has 6b_i = 2,
   6d = 1 (paper still sums to 80 by accident). Set 6b_i = 1, 6d = 2 (check 6d's print for partial credit).
4. s25_33 2a_i: MS prints 2(a)(i) magnesium sulfate, (a)(ii) 15.2 (g), (a)(iii) 4th box ticked, each [1] in the QP;
   JSON merges them into one 3-mark 2a_i. Split into 2a_i, 2a_ii, 2a_iii.
5. s25_32 3c: "Ca = (3 x 40) = 120 OR P = (2 x 31) = 62" (1) and "310" (1); MS general principle: correct answer
   with no working gets full credit. Encode best(310 = 2, partial points).
6. s25_52 1e: MS prints "twice as much lithium carbonate dissolved / used", a misprint (the question is about lithium
   chloride); keep the text and add a note / accept the chloride wording.

## Should-fix (fix with the blocking ones)

Unflagged bold/underlined key words with the word already in the text: m25_32 4b_iii "only"; s25_31 3b_i, 4b_ii
"more", 6a, 6b "just", 6d "melting"; s25_32 4a_i "only", 6c_iii "-er"; s25_33 5b "just", 5d "melting", 8c_ii "-er";
s25_52 2g_ii "-ium"; w25_31 4d "only"; w25_32 6a_i "-ite". s25_31 8b and s25_32 8b: underlined_required ['pure']
sits on an alternative where "pure" is not underlined; bold "higher"/"lower" unflagged. w25_31 8c_i and w25_33 8d_i
keep MS-misprinted ids (QP has 8(c) / 8(d) with no (i)); add a note or rename. w25_33 2c "(1)" left in text.

## Author's judgement calls

- Drawn answers described in words: m25_32 4b_ii chloroethane, s25_31 4c ethane, s25_32 4b_i ethanol (2/1 banding),
  s25_33 3b_i ethanoic acid, w25_31 4g_ii ethene, w25_32 4h_i ethanol, w25_33 4h ethanoic acid and 5g Li+/Cl-
  dot-and-cross: all faithful, every printed criterion and mark kept. Not faked. (Contrast w25_31 5h / w25_32 5g.)
- w25_53 1b = 4 (MS prints 5): correct, QP [4], Q1 [Total: 19], paper 40.
- w25_33 6c_i = 1: correct (QP [1]); but see blocking 3.
- w25_33 rebuilt Q4/Q5 and post/0620_w25_ms_33.py: every QP part of Q4 and Q5 has exactly one leaf with the right
  [n]; group nodes 4f, 5d, 5e have the right parents and 0 marks like det's own groups.
- s25_32 4b_ii and s25_52 3 ("1 mark for any N"): 1 mark each with a cap is the only reading that reaches the cell's
  marks. s25_32 4a_ii pair reading ok. "all three correct" tables (s25_32 4a_iii, 8a; s25_33 3a_iv) keep the printed
  1-mark partial route.
