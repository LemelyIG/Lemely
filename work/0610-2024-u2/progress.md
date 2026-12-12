# Unit 0610 2023+ u2 (P1.0610.MS.2023+.u2): progress

Series m24, s24, w24. 15 mark schemes: 0610 papers 3 (Core theory), 4 variant 1 or 3, 5 (practical).
Status: **15 of 15 complete, 0 blocked.** No drawn answer had to be refused: every matching-line, tick, circle,
label and drawing criterion was unambiguous on the page image and is stated in words, with the printed marking points
kept verbatim.

## How
1. PDFs (MS + QP) from papacambridge, User-Agent `Lemely-ingest/1.0`, 1.8 s apart, `%PDF` checked; hashes in
   `sources.json`. PDFs are not committed.
2. Deterministic parse with the develop parser (origin/develop 45f4639e): 3 stems parsed whole, 12 refused 50 cells.
   Re-checked against origin/develop 8bb86354 (after #532): the same refusals and byte-identical det leaves in all
   15 stems, so every base_leaf_sha256 still matches.
3. Each refused cell was read from the rendered page image (and the QP where a label, blank or table row needed it)
   and written as an `l8r-overlay-1` entry (`overlays/<stem>.json`, base_leaf_sha256 null = creates the refused
   leaf). Det leaves with encoding defects were replaced by entries that pin the det leaf's sha. The rules from the
   verifier's verdicts on u1 were applied from the start: one zero-mark extras point per possible additional / wrong
   answer on every penalty leaf; ordered blanks and answer lines named from the QP on every point; "any one from"
   lists split into optional points with an explicit cap; AVP flagged with the printed example in the text; a bold or
   underlined "and" on one alternative written as that point's condition; "one or two correct / all correct" ladders
   as a capped sum plus an all-correct point; row accepts and "R if" in that row's point. Lead-ins are repeated on
   every row they govern and sub/superscripts are written inline (e.g. Xᴮ / Xᵇ in w24_41 5(b), C₆H₁₂O₆ in
   s24_43 5(a), cm³ / dm³ throughout).
4. Assembled with `tools/scheme_pipeline/assemble.py` from origin/tools/scheme-pipeline-import 9ba003a24, run
   read-only from a scratch copy with local paths (`assemble-report.json`): 15 complete, 0 blocked, 224 overlay
   entries applied, 0 failed, 0 held. 18 leaves carry a printed "R each additional line / tick / circle" rule as a
   penalty node; the S-f hold was released after the proof in `penalty-leaf-proof.txt`. Every leaf passes the
   Question model, attainable == marks and its own tests; every scheme sums to its printed maximum (80 for P3/P4,
   40 for P5).
5. Four entries first written as doubt were resolved by the unit lead (reason first in each entry's doubts):
   m24_52 1(a)(iv) and w24_41 3(d) wavy lines are spell-check squiggles, not required-word underlines;
   m24_52 2(a)(ii) MP1 lengths 77 / 78 / 79 mm are exactly the printed answers x340; w24_31 2(b)(ii) food chain
   split MP1 order / MP2 arrows as printed in the sister scheme s23_31 5(a).
6. `scripts/scheme_defect_scan.py --pdf-dir --require-pdf` on the 15 schemes: 3 hits, all false positives
   (m24_52 1(b)(ii) S7 reads "5 cm³" as a cap; s24_33 S1 counts 10 tick glyphs that 2(a) states row by row;
   w24_51 1(b)(iii) S6 "where the measurements were taken from" is a real sixth row).

## Per stem
| stem | status | refused cells | entries creating them | det-leaf fixes | penalty leaves | leaves |
|---|---|---|---|---|---|---|
| 0610_m24_ms_32 | complete | 4 | 4 | 16 | 2 | 38 |
| 0610_m24_ms_52 | complete | 0 | 0 | 8 | 0 | 18 |
| 0610_s24_ms_31 | complete | 6 | 6 | 20 | 5 | 41 |
| 0610_s24_ms_32 | complete | 6 | 6 | 14 | 3 | 39 |
| 0610_s24_ms_33 | complete | 7 | 7 | 12 | 2 | 35 |
| 0610_s24_ms_43 | complete | 4 | 4 | 15 | 0 | 33 |
| 0610_s24_ms_51 | complete | 0 | 0 | 5 | 0 | 18 |
| 0610_s24_ms_52 | complete | 1 | 1 | 9 | 0 | 17 |
| 0610_s24_ms_53 | complete | 0 | 0 | 8 | 0 | 16 |
| 0610_w24_ms_31 | complete | 8 | 8 | 14 | 3 | 36 |
| 0610_w24_ms_33 | complete | 5 | 5 | 15 | 3 | 42 |
| 0610_w24_ms_41 | complete | 4 | 4 | 16 | 0 | 29 |
| 0610_w24_ms_51 | complete | 2 | 2 | 8 | 0 | 18 |
| 0610_w24_ms_52 | complete | 2 | 2 | 6 | 0 | 17 |
| 0610_w24_ms_53 | complete | 1 | 1 | 8 | 0 | 18 |

## Integrator gate-scan fixes (Dec 12, after verifier 774f5b9f)

Two leaves changed from the printed pages (overlay class integrator_fix); ids, metadata and paper totals unchanged.

- s24_32 1a_i: word equation points tied to the side of the arrow: p1 left (carbon dioxide + water), p2 right (glucose + oxygen).
- s24_53 1a_vi: printed "must match" (defect class 5): method points are credited only with their own hazard on the 'safety hazard' line; best of (cutting + its method) or (hydrogen peroxide + gloves/goggles). An unlisted hazard with a correct method scores 0.
- Must-match scan found no other printed matching rule in this unit.
- Re-assemble: 15/15 complete, 226 overlays applied, 0 failed. Defect scan: same 3 false positives as before.
