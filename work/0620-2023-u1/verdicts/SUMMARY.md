# 0620 2023+ u1 verification (independent verifier thread, 2026-12-12)

## Re-check at 04ff66bd (PR 538 blank labels): 9 leaves, all pass
Changed leaves, each checked against the QP answer lines and the printed MS: m23_52 2b, s23_51 2c, s23_53 2d and 2e
(dropwise / in excess), s23_31 and w23_32 7a_iii (from / to), w23_31 8c, w23_32 8c_i, w23_33 8b (the MS misprints
'electrons' for the neutron number; QP asks for neutrons; notes record it). Each point names its own line and scores
only there; text and marks are unchanged. Leafdiff against efc6677e touches only these 9 leaves. Scan: only known hits.


Every leaf of all 12 schemes checked (make_packets.py --check-all, tools @ 9ba003a24) against the printed MS
page images (papacambridge PDFs, sha256 identical to the author's overlays) and the QPs.
scheme_defect_scan.py --pdf-dir --require-pdf --all-subjects: 8 hits, all judged below
(S1 pua_glyph on s23_31, s23_51, w23_52, w23_53 = list-rule example tables, known false positive;
s23_33 3d C11 "(4) H2" = QP coefficient, false positive; w23_31 8e_i C11 = nit; s23_32 7c_ii S4 = real, blocking;
m23_52 3 S5 repeated "shortest time is most reactive" = correct, printed for both time methods).
Leaf totals match the paper maxima (80 for P3x, 40 for P5x) on every stem.

## Verdict per stem

| stem | verdict | blocking |
|---|---|---|
| 0620_m23_ms_32 | BLOCKED | 6c |
| 0620_m23_ms_52 | BLOCKED | 3 |
| 0620_s23_ms_31 | pass (3 should-fix) | |
| 0620_s23_ms_32 | BLOCKED | 7c_ii, 8b_ii |
| 0620_s23_ms_33 | BLOCKED | 4d_ii, 7b_i |
| 0620_s23_ms_51 | pass (1 should-fix) | |
| 0620_s23_ms_53 | pass (nits only) | |
| 0620_w23_ms_31 | BLOCKED | 4c |
| 0620_w23_ms_32 | BLOCKED | 4c, 7d_ii |
| 0620_w23_ms_33 | BLOCKED | 4c |
| 0620_w23_ms_52 | BLOCKED | 1b |
| 0620_w23_ms_53 | pass (1 should-fix) | |

## Blocking findings (for the fixer)

1. Split subscripts (formula is the whole answer; the point text no longer states it):
   m23_32 6c `C H\nn 2n` (printed CnH2n); s23_32 7c_ii `C H\n8 18` (C8H18); s23_32 8b_ii `C H\nn 2n+2` (CnH2n+2);
   s23_33 7b_i and w23_32 7d_ii `C H OH\nn 2n+1` (CnH2n+1OH). Rewrite as one-line formulas with subscripts.
2. State label not repeated on the second row it governs (4c, 4 marks): w23_31 p2/p4 need "liquid bromine:" /
   "bromine gas:"; w23_32 p2/p4 need "solid tin" / "liquid tin"; w23_33 p2/p4 need "solid nitrogen" / "nitrogen gas".
   As encoded, a swapped answer scores the second mark of each pair.
3. s23_33 4d_ii p4: printed "observations at anode: grey solid ..." is a CAIE misprint for the cathode
   (QP asks for the negative electrode). Keep the printed text but label p4 for the cathode / add a note, or a
   swapped answer gains a mark and a correct cathode observation can be refused.
4. w23_52 1b: M1, M2+M3, M4, M5 merged into one 5-mark point. Split into M1 (1), M2 and M3 (2, as in m23_52 /
   s23_53 1b), M4 (1), M5 (1); underline "straight" only on M5.
5. m23_52 3 MP4: printed "same / known / stated / measured (start) temperature **of acid**" with "of acid" in bold,
   no emphasis flag; also note that printed "some ... concentration" (MP3) means "same".

## Should-fix (no score change on the plain reading, fix with the blocking ones)

Unflagged bold/underlined key words: s23_31 4a "atom", 7b "compounds", 8c_i "pair", "two"; s23_51 3 MP7 note
drops the printed alternative "filter out crystals" and "description" is bold; w23_31 3b_i "fossil",
5a_iii "very"; w23_32 6b_i/6b_ii "-er" of faster/slower; w23_33 2a "chemically", 6b_i/6b_ii "-er" of slower;
w23_53 1f "and". Row order of table fills not tied to rows: s23_32 6a_i, s23_33 6a_i. w23_31 8c: printed label
"electrons: 44" is a CAIE misprint for neutrons (QP asks protons and neutrons); add a note.
Nits are in the per-stem jsonl files.

## Author's flagged items

- s23_32 7b_i and w23_33 7f (drawn ethene displayed formula, described in words): OK, not faked. The printed
  answer is only H2C=CH2 with all bonds shown; the words pin down exactly that structure and add nothing.
  Not a blocked-for-owner case.
- s23_32 5c and s23_33 5c (full order scored 2 though "(1)" printed beside it): OK. The cell is worth 2, the
  next line reads "if 2 marks not scored", and the question only totals correctly with 2.
- s23_53 1g = 2 marks: OK (QP prints [2], Q1 = 17, paper = 40).
- s23_33 8b lead-in and s23_53 1f cap 2: OK as fixed.
- s23_53 Q3 route 3 MP7: verbatim as printed ("smallest mass of solid is solvent in which it is the most soluble").
- No written-answer leaf has zero marking points on any of the 12 stems.
- One sweep note: the packet crops for w23_32 (and Q1 of m23_32) located the marking-principles pages instead of
  the leaves; those leaves were checked against MS pp. 5-11 directly.

## Re-verification at e8c37984 (author's fixes)

All 11 blocking leaves were re-checked against the printed MS and now match it: inline subscripts (m23_32 6c,
s23_32 7c_ii / 8b_ii, s23_33 7b_i, w23_32 7d_ii); state heading repeated on every row (w23_31 / w23_32 / w23_33 4c);
s23_33 4d_ii p4 labelled for the cathode with a misprint note; w23_52 1b split M1 (1), M2+M3 (2), M4 (1), M5 (1),
"straight" underlined on M5 only; m23_52 3 MP4 "of acid" flagged and MP3 "some" noted as "same". No other leaf
changed. scheme_defect_scan.py now reports only the 7 already-dispositioned hits (S1 example tables x4, s23_33 3d
QP coefficient, w23_31 8e_i nit, m23_52 3 repeated MP7 text, which is printed for both time methods).

**All 12 stems pass at e8c37984.** The should-fix items listed above are still open; none changes a mark on a
plain reading.
