# Verification: 0610 2023+ u1 (independent verifier thread, cloud, unsigned)

Branch commit checked: 3881e184. All 32 PDFs (16 MS + 16 QP) re-fetched from the URLs in sources.json; every sha256
matches. Packets from make_packets.py (origin/tools/scheme-pipeline-import @ 9ba003a24) with --check-all: every leaf
compared with the printed page image, plus the QP wherever a leaf depends on a blank, table, line, tick or circle.
No model API used. Structure: every scheme sums to its printed maximum (80 / 40), attainable == marks for every rule,
every leaf has >= 1 point, ids and parent_ids clean. scheme_defect_scan.py: the same 13 hits the author lists; all
explained (S5 letters/genotypes, S1 ticks as words, S8 per-row ticks, S7 w23_33 4a and w23_52 2a, C11 "(3) cups").

| stem | ok | nit | should-fix | blocking | verdict |
|---|---|---|---|---|---|
| 0610_m23_ms_32 | 43 | 1 | 0 | 1 | BLOCKED: 2a_ii |
| 0610_m23_ms_52 | 13 | 0 | 6 | 0 | pass (6 should-fix) |
| 0610_s23_ms_31 | 32 | 0 | 0 | 5 | BLOCKED: 2a, 2b, 3c_i, 4a_i, 7c |
| 0610_s23_ms_32 | 32 | 1 | 0 | 5 | BLOCKED: 3a, 4a_ii, 4b, 5a, 6c_i |
| 0610_s23_ms_33 | 31 | 2 | 1 | 2 | BLOCKED: 4a, 8b |
| 0610_s23_ms_43 | 20 | 10 | 2 | 0 | pass |
| 0610_s23_ms_51 | 16 | 2 | 1 | 0 | pass |
| 0610_s23_ms_52 | 13 | 2 | 0 | 0 | pass |
| 0610_s23_ms_53 | 15 | 1 | 0 | 1 | BLOCKED: 1a_i |
| 0610_w23_ms_31 | 20 | 7 | 3 | 3 | BLOCKED: 1a, 3a, 5b_i |
| 0610_w23_ms_32 | 38 | 0 | 1 | 2 | BLOCKED: 7b, 8a_i |
| 0610_w23_ms_33 | 40 | 0 | 0 | 1 | BLOCKED: 6a |
| 0610_w23_ms_43 | 30 | 0 | 2 | 1 | BLOCKED: 2b |
| 0610_w23_ms_51 | 12 | 5 | 0 | 0 | pass |
| 0610_w23_ms_52 | 8 | 7 | 2 | 1 | BLOCKED: 3d |
| 0610_w23_ms_53 | 19 | 0 | 0 | 0 | pass |

## Blocking defects, by kind (fixer guidance)

1. Penalty leaves with ONE extras point (6 leaves): s23_31 2a, 3c_i, 4a_i, 7c; s23_32 4a_ii, 4b. A penalty node
   deducts once per extras point given, so one extras point caps the deduction at 1. All correct + two wrong
   lines/ticks/circles scores (tariff − 1) instead of (tariff − 2). Fix: one zero-mark extras point per possible
   additional answer, as m23_32 6b already does. penalty-leaf-proof.txt tested only "+1 extra" for these leaves.
   (1-mark penalty leaves with one extras point are fine.)
2. Ordered blanks / labelled answer spaces encoded without labels (14 leaves): m23_32 2a_ii; s23_31 2b; s23_32 3a
   (labelled drawing: substrate / products / enzyme), 5a, 6c_i; s23_33 4a (arteries/veins), 8b; w23_31 1a, 3a, 5b_i
   (anther -> stigma); w23_32 7b (oxygen cell / trachea cell), 8a_i; w23_33 6a; w23_43 2b; w23_52 3d (protein: biuret,
   vitamin C: DCPIP). Two answers written in each other's blanks are both credited. Fix: label every point with its
   blank or label line from the QP (keep "either order" where printed, e.g. w23_32 7b MP1/MP2).
3. s23_53 1a_i: "one or two correct test results ; three correct test results ;" is a ladder (3 correct earns both),
   encoded as two independent points; read literally a candidate with all three correct gets 4 instead of 5.
   Also bold "and" in "test / reagent and drink" not flagged.

## Should-fix (do not block; fix in the same pass)
m23_52: 1a_ii underlined "and" (x2) missing; 1a_iv, 1a_v, 1b_ii, 2c_ii, 2e_ii alternatives merged into one point
(a marker could read them as all required); 1a_v "allergy" underline lost. s23_33 8d_i underlined "an" in
"anaerobic" missing. s23_43 2b, 5a; w23_31 1c, 4a; w23_52 3a_iii: "AVP ;" without the avp flag / example not tied to
its row. s23_51 1a_i bold "and" not flagged. w23_31 8a lead-ins "herbicides:" / "chemical fertilisers (max three
from):" dropped from p2-p7 (caps right). w23_32 2b underlined "starch"; w23_43 1b_i underlined "ovule" (MP7, MP11),
6d underlined "biodiversity": underline only in notes, not underlined_required. w23_52 3a_ii: print "R if incorrect
unit given with the answer", but "0.63" is an unconditional accept on p2.

Nits (no mark change): leftover " ;" separators in point text, "any one from" lists held as one 1-mark point with the
lead-in in the text, w23_32 / m23_32 missing answer-line labels where no swap is possible.

Author's flagged leaves: w23_33 4a ok; w23_43 6d ;; split ok (underline should-fix); s23_52 1b ok; w23_43 3a_i ok;
s23_31 5e dotted underline correctly not required; s23_43 5b(ii) added back correctly; w23_53 2a(ii) 0.019 confirmed
by the printed guidance (30 mm = 0.018 / 32 mm = 0.019).

## Re-verification at 11c6079f (verifier fixes)

Packets rebuilt at 11c6079f (--check-all). Leaf diff against 3881e184: 53 leaves changed, ids unchanged. Every
leaf that was blocking or should-fix in round 1 is among them; every unchanged leaf keeps its round-1 verdict
(the sample "*" lines are dropped: their cause, merged "any one from" alternatives, is fixed). Each changed leaf was
re-checked in full against the page image (QP for blanks, ticks, circles, lines). Structure: every scheme sums to
its maximum (80 / 40); attainable == marks; no 0-mark, empty or parent leaves. Penalty leaves: every 2+ mark leaf has
one zero-mark extras point per possible extra answer (counted for all 22 penalty nodes). scheme_defect_scan: 12
hits, all as before plus w23_51 1b_ii S6, a false positive ("material the containers are made from ;" is its own
printed alternative in the "any one from:" list). Defect (4), M/A dependency or "show your working" as independent
points: not present in 0610 (no M/A/C notation in any of the 16 schemes, no QP says "show your working").

Result: 16/16 pass, 0 blocking, 0 should-fix.

| stem | ok | nit | should-fix | blocking |
|---|---|---|---|---|
| 0610_m23_ms_32 | 44 | 1 | 0 | 0 |
| 0610_m23_ms_52 | 19 | 0 | 0 | 0 |
| 0610_s23_ms_31 | 37 | 0 | 0 | 0 |
| 0610_s23_ms_32 | 36 | 2 | 0 | 0 |
| 0610_s23_ms_33 | 36 | 0 | 0 | 0 |
| 0610_s23_ms_43 | 22 | 10 | 0 | 0 |
| 0610_s23_ms_51 | 19 | 0 | 0 | 0 |
| 0610_s23_ms_52 | 15 | 0 | 0 | 0 |
| 0610_s23_ms_53 | 16 | 1 | 0 | 0 |
| 0610_w23_ms_31 | 26 | 7 | 0 | 0 |
| 0610_w23_ms_32 | 41 | 0 | 0 | 0 |
| 0610_w23_ms_33 | 41 | 0 | 0 | 0 |
| 0610_w23_ms_43 | 33 | 0 | 0 | 0 |
| 0610_w23_ms_51 | 14 | 3 | 0 | 0 |
| 0610_w23_ms_52 | 13 | 5 | 0 | 0 |
| 0610_w23_ms_53 | 18 | 1 | 0 | 0 |

New nits (no mark effect): s23_32 3a notes still say "blank" on a labelling question; s23_53 1a_i p4 adds
"(also awarded when all three are correct)" inside the printed text instead of a note or condition; w23_53 1a_vii
points still start with the printed list numbers "1 " .. "4 ".

## Re-check at 492e8b6e (integrator gate-scan fixes)

Leaf diff against 11c6079f: exactly the 12 named leaves changed, nothing else; every paper still sums to its maximum.
Each was checked against the MS image and the QP. Result: 15/16 pass; m23_32 BLOCKED on 5c.

- m23_32 5c (blocking): print "H ;" and "physical / chemical ;" [2], two independent marks, no guidance and no "must
  match". The fix adds a condition to p2 ("the type of digestion must be one that occurs at the part whose letter is
  given"), which only bites when the letter is wrong and then withholds the type mark the print gives. "letter: G;
  type of digestion: chemical" scores 0, print 1. Fix: drop the condition; the answer-line names already stop a swap
  (as in w23_33 3c_iii, which has none).
- ok: s23_32 1b_i, s23_33 1b_i, s23_43 2a, w23_43 4a (blanks named; swapped answers no longer score; only the
  printed either-order pair in s23_32 1b_i stays either-order); w23_43 3b_iv and 6b (printed "must match" pairs, each
  explanation / function credited only with its own feature / location); w23_43 3a_i (2 or 3 correct = 1, all 4 = 2);
  w23_31 1b, w23_32 6a_ii, w23_33 3c_iii, 3c_iv (answer lines named, no over-restriction).

## Re-check at 40df8b3c

Only m23_32 5c changed (scheme metadata and every other leaf identical to 492e8b6e; paper still sums to 80). The
condition is gone: p1 'letter' line H, p2 'type of digestion' line physical / chemical, two independent 1-mark
points as printed. 5c ok. Result: 16/16 pass.
