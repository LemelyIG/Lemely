# Unit 0610 2023+ u1 (P1.0610.MS.2023+.u1): progress

Series m23, s23, w23. 16 mark schemes: 0610 papers 3 (Core theory), 4 variant 3, 5 (practical).
Status: **16 of 16 complete, 0 blocked.** No drawn answer had to be refused: every matching-line, tick, circle and
Punnett-square answer was unambiguous on the page image and is stated in words.

## How
1. PDFs (MS + QP) from papacambridge, User-Agent `Lemely-ingest/1.0`, 1.8 s apart, `%PDF` checked; hashes in
   `sources.json`. PDFs are not committed.
2. Deterministic parse with the develop parser (origin/develop 27aa5a4d): 3 stems parsed whole, 13 refused 67 cells.
3. Each refused cell was read from the rendered page image (and the QP where a label or table row needed it) and
   written as an `l8r-overlay-1` entry (`overlays/<stem>.json`, base_leaf_sha256 null = creates the refused leaf).
   Det leaves with encoding defects were replaced by entries that pin the det leaf's sha (base_source = the partial det
   tree): `;;`/`;;;` answers stored as one multi-mark point (split per the verified 0610_m23_ms_62 2c_i precedent),
   lead-ins on the first row only, merged "any one from" lists, lost underlines / ° / subscripts / labels, a lost
   decimal point (w23_53 2a_ii `0 019` -> 0.019), and one leaf the parser dropped entirely (s23_43 5b_ii, 3 marks).
4. Assembled with `tools/scheme_pipeline/assemble.py` from origin/tools/scheme-pipeline-import 9ba003a24, run
   read-only from a scratch copy with local paths (`assemble-report.json`). 23 leaves carry a printed
   "R each additional line/tick/circle" rule as a penalty node; the S-f hold was released after the one-leaf proof in
   `penalty-leaf-proof.txt` (full answer = tariff; each answer past the allowed number costs one mark, never below 0).
   Every leaf passes the Question model, attainable == marks and its own tests; every scheme sums to its printed
   maximum (80 for P3/P4, 40 for P5).
5. Three entries first written as doubt were resolved from the page by the unit lead (reasons in each entry's doubts).

## Per stem
| stem | status | refused cells | entries creating them | det-leaf fixes | penalty leaves | leaves |
|---|---|---|---|---|---|---|
| 0610_m23_ms_32 | complete | 6 | 6 | 2 | 2 | 45 |
| 0610_m23_ms_52 | complete | 2 | 2 | 2 | 0 | 19 |
| 0610_s23_ms_31 | complete | 7 | 7 | 4 | 4 | 37 |
| 0610_s23_ms_32 | complete | 8 | 8 | 5 | 4 | 38 |
| 0610_s23_ms_33 | complete | 5 | 5 | 0 | 1 | 36 |
| 0610_s23_ms_43 | complete | 7 | 8 | 6 | 1 | 32 |
| 0610_s23_ms_51 | complete | 0 | 0 | 4 | 0 | 19 |
| 0610_s23_ms_52 | complete | 5 | 5 | 2 | 0 | 15 |
| 0610_s23_ms_53 | complete | 4 | 4 | 0 | 0 | 17 |
| 0610_w23_ms_31 | complete | 4 | 4 | 10 | 4 | 33 |
| 0610_w23_ms_32 | complete | 8 | 8 | 6 | 6 | 41 |
| 0610_w23_ms_33 | complete | 7 | 7 | 2 | 1 | 41 |
| 0610_w23_ms_43 | complete | 3 | 3 | 9 | 0 | 33 |
| 0610_w23_ms_51 | complete | 0 | 0 | 5 | 0 | 17 |
| 0610_w23_ms_52 | complete | 1 | 1 | 3 | 0 | 18 |
| 0610_w23_ms_53 | complete | 0 | 0 | 4 | 0 | 19 |

## Defect scan (scheme_defect_scan.py --pdf-dir --require-pdf): 13 hits, all judged fine
- S5 label_cluster m23_32 1a_ii, 3a_ii (x2), 4a_i; s23_32 4d_ii; s23_33 2a_ii; w23_31 5a_i: the answers ARE letters /
  genotypes (e.g. "C and D, either order"), not lost table labels.
- S1 pua_glyph w23_31 p11, w23_32 p9: the Wingdings ticks are written as words ("... ticked") in 7b_i and 4a_i.
- S8 w23_32 4a_i: "R each additional tick" in a ticks table is carried per row: a row scores only with exactly the
  printed ticks, so an extra tick loses that row's mark.
- S7 w23_33 4a: "max 2" is the two 1-mark partial points under best(all correct 3, partials).
- S7 w23_52 2a: "[3]" is "total of three or more trials", not a cap.
- C11 w23_53 1a_vii: "(3) cups" is answer text, not a mark count.
- One multi-mark point is kept: w23_33 4a "all correct = three marks" is printed as an all-or-nothing 3-mark answer
  with its own partial-credit route.

## For the verifier
- Leaves worth a close look: w23_33 4a (printed partial rule is itself ambiguous, kept verbatim), w23_43 6d
  ("to provide (named) resources ;;" read as two different named resources), s23_52 1b (best of two printed planning
  routes, 16 points each), w23_43 3a_i ("MP1 for 2 correct numbers, MP2 for 4"), s23_31 5e (dotted, not solid,
  underline under "energy": not required).
- Det leaves not touched still have AVP rows with avp=false and some point texts end in " ;" (cosmetic).
