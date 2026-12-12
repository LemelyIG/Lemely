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

## Verifier fixes (after verdicts at db1c7fdd)

All fixes are overlay entries (det leaves replaced with `fix`, overlay leaves re-entered), re-assembled with
`assemble --stems all --release-held`: 16/16 complete, 0 blocked, 173 overlay entries applied, 0 failed; every paper
still sums to its maximum. leafdiff against 3881e184: ids and metadata unchanged; only the 54 leaves below changed.
scheme_defect_scan: the same 13 hits as before plus one S6 on w23_51 1b_ii ('material the containers are made from'
is now its own one-row alternative; a false positive).

1. Penalty leaves (blocking): s23_31 2a (4 extras), 3c_i, 4a_i, 7c; s23_32 4a_ii, 4b (2 extras each). One zero-mark
   extras point per possible additional / wrong answer, up to the number that reaches 0, as in m23_32 6b.
   penalty-leaf-proof.txt now tests full, full+1..n extras and 1 right + 1 extra for every penalty leaf.
2. Ordered blanks / labelled spaces (blocking): m23_32 2a_ii; s23_31 2b; s23_32 3a (label lines described: substrate,
   product, enzyme), 5a, 6c_i; s23_33 4a, 8b (range accepts moved onto their points); w23_31 1a ('either blank' kept for
   the two factor blanks, cap 2), 3a, 5b_i; w23_32 7b ('either blank' for the two plant cells), 8a_i; w23_33 6a;
   w23_43 2b ('A reactant / substrate / raw material' is now an accept of p1); w23_52 3d. Every point names its blank
   from the question paper.
3. s23_53 1a_i (blocking): ladder. p4 'one or two correct test results (also awarded when all three are correct)',
   p5 'three correct test results'; three correct = 2 marks, one or two = 1. Bold 'and' carried as a condition on p2.
4. Should-fix: m23_52 1a_ii underlined 'and' (underlined_required + condition); 'any one from' alternatives that were
   held as one point are now one optional point each, capped at 1: m23_52 1a_iv, 1a_v (AVP examples, underlined
   'allergy' as a condition), 1b_ii, 2c_ii, 2e_ii, and the same pattern across the unit (s23_33 1a_ii, 8a; s23_51 1a_v,
   1a_vii; s23_52 1a_vi, 2a_i; s23_53 2a_vi; w23_51 1a_iii, 1b_ii; w23_52 1b_i, 1b_ii; w23_53 1a_vii, 1b_ii);
   s23_33 8d_i underlined 'an' (condition); AVP flag + printed example on s23_43 2b, 5a; w23_31 1c, 4a; w23_52 3a_iii;
   s23_51 1a_i bold 'and' (condition); w23_31 8a lead-ins 'herbicides:' / 'chemical fertilisers (max three from):'
   repeated on p2-p7; underlines on one alternative carried as a condition on the point: w23_32 2b 'starch', w23_43
   1b_i 'ovule' / 'ovary', 6d 'biodiversity'; w23_52 3a_ii 'R if incorrect unit given with the answer' is now a
   condition on p2.

## Integrator gate-scan fixes (Dec 12, after verifier 9929574b)

Integrator's gate scan on batch 2 flagged leaves that would score a wrong answer. Fixed from the printed QP/MS pages (overlay class integrator_fix); 12 leaves changed, no ids or metadata changed, every paper still sums to its maximum.

- Unlabelled blanks now named from the QP sentence (a swapped answer no longer scores):
  - s23_32 1b_i: first blank "inherited" fixed; only the last two blanks (survive, reproduce) are either-order.
  - s23_33 1b_i: inherited, reproduce named to their blanks.
  - s23_43 2a: mesophyll (cells), diffuses (out of the leaves).
  - w23_43 4a: homeostasis, negative feedback.
- Defect class (5), printed "must match" pairs scored independently, now paired:
  - w23_43 3b_iv: function point credited only when it is a function of cartilage at the location written on the 'location' line.
  - w23_43 6b: each explanation credited only as the explanation of the feature on its own line; S(S(features, cap 2), S(explanations, cap 2)).
- w23_43 3a_i: MP1 "2 correct numbers" also awarded when 3 or all 4 are correct.
- Low-risk pairs where content shows which line is which: m23_32 5c (letter H + a digestion type at that part), w23_31 1b ('cell' line C + reasons), w23_32 6a_ii ('name' root hair cell + 'adaptation'), w23_33 3c_iii ('letter' V + 'name' guard cell), w23_33 3c_iv ('name' cuticle + function, AVP split out).
- Must-match scan of both units (phrase scan of MS text + review): only s23_33 1a_iii (already paired), w23_43 3b_iv, w23_43 6b, and u2 s24_53 1a_vi print a matching rule. "Consistent with results/graph" items are conclusion/graph-reading items, and "linked to" items are matching-line penalty leaves, not pairs.
- Re-assemble: 16/16 complete, 0 blocked, 182 overlays applied, 0 failed. Defect scan hits identical to the verified state (14, all previously reviewed). No penalty leaf changed, so penalty-leaf-proof.txt stands.
- Verifier #2 re-check (d0bc9891) blocked m23_32 5c: the print gives two separate marks ("H ;" and "physical / chemical ;") with no "must match", so the condition on the type point is dropped. Both points now only name their answer line ('letter', 'type of digestion'), as in w23_33 3c_iii. Only this leaf changed.
