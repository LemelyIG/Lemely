# Verification: 0625 2023+ u2 (independent verifier thread, cloud, unsigned)

## Re-check at 7e549e80 (fixes after b746a6e1): all 11 verified papers pass

Leafdiff against b746a6e1: only the 17 leaves in the fixer's report changed (m25_62 1d_i; s24_32 3a, 4b_i, 9a, 9b_ii,
11b; s24_42 3a, 3b, 5b_i, 5b_ii, 7b_ii; w24_51 2b_ii; w24_52 2d_ii, 2f, 3g; w24_61 2b, 3b). Every paper still sums
to 40/80. Each changed leaf checked against the printed MS (and QP where it matters):
- Defect (4) fixed: s24_32 3a (M0/A1 single point), 9b_ii and 11b (M1/A1 as best(M, M+A)); s24_42 5b_i and 5b_ii
  (M1/A1 routes + B1); s24_42 3b (A3 or C1 C1 routes, QP says 'Show your working').
- Underlines now required as printed: s24_32 4b_i 'water' (bullet 3 only, split out), 9a 'insulation'; s24_42 3a
  'gravitational', 7b_ii 'increases'/'iron'/'copper'; w24_52 3g and w24_61 3b 'screen'.
- Column labels: w24_51 2b_ii and w24_61 2b (t / theta), w24_52 2d_ii/2f (V_PQ / V_QR / I). m25_62 1d_i reads 'lX'.
- w24_52 Q4 (should-fix kept): MP4 and MP6 are closed 'one from' lists with underlined words, so they can be split
  like 3g. The fixer left them in notes; not blocking, because a marker reading the note still applies the underline.
Defect sweep on all 11 papers: (1) no penalty or zero-point leaves; (2) no unlabelled ordered blanks; (4) every
M/A and A/C row uses a best route or a single point. w24_62 stays blocked for the owner.
For the owner: s24_42 3b scores a bare 5.9 m/s as 0 (no bare-answer mark printed; 'Show your working' in the QP);
1b on the same paper gives full marks to a bare answer under principle 6. Please confirm 3b.


Branch commit checked: 2698e8ea. All 22 PDFs (11 MS + 11 QP) re-fetched from the URLs in progress.md; every sha256
matches. Packets from make_packets.py (tools/scheme-pipeline-import @ 9ba003a2) with --check-all: every leaf compared
with the printed page image (QP where a leaf depends on a table, figure or "Show your working"). No model API used.
Structure: every scheme sums to its maximum (40, s24_32/s24_42 80), attainable == marks for every rule, every
written leaf has >= 1 point. scheme_defect_scan.py: 2 hits, both expected (s24_21 14 empty_leaf = discounted;
s24_32 10a_ii inline "(3)" is answer text). w24_62 not verified (blocked by its author for the owner).

| stem | ok | nit | should-fix | blocking | verdict |
|---|---|---|---|---|---|
| 0625_s24_ms_21 | 40 | 0 | 0 | 0 | pass (MCQ keys match; Q14 discounted as printed) |
| 0625_s24_ms_32 | 32 | 0 | 2 | 3 | BLOCKED: 3a, 9b_ii, 11b |
| 0625_s24_ms_42 | 34 | 0 | 2 | 3 | BLOCKED: 3b, 5b_i, 5b_ii |
| 0625_s24_ms_61 | 20 | 0 | 0 | 0 | pass |
| 0625_w24_ms_51 | 20 | 0 | 0 | 0 | pass |
| 0625_w24_ms_52 | 22 | 0 | 2 | 0 | pass (2 should-fix) |
| 0625_w24_ms_53 | 23 | 0 | 0 | 0 | pass |
| 0625_w24_ms_61 | 20 | 0 | 1 | 0 | pass (1 should-fix) |
| 0625_w24_ms_63 | 27 | 0 | 0 | 0 | pass |
| 0625_m25_ms_52 | 22 | 0 | 0 | 0 | pass |
| 0625_m25_ms_62 | 24 | 0 | 1 | 0 | pass (1 should-fix) |

## Blocking (6 leaves, one defect class: printed mark dependencies summed as independent points)

The scheme's acronym page says "M mark: Method mark which must be scored before any subsequent final answer (A) mark
can be scored", and science principle 6 gives full credit to a bare correct answer "unless the question states 'show
your working'". The engine has no dependency node, so a leaf that sums M and A (or A and C) independently gives
marks the print withholds.

- s24_42 5b_i: M1 "n = 1 / sin c ..." + A1 "1.5", QP "Show your working". Bare "1.5" scores 1/2; print 0.
- s24_42 5b_ii: M1 "ray reflected at BC AND no refracted ray", A1 "ray hits AC with angle of incidence = 0 °", B1
  "correct refraction ... at AC". A ray that also refracts out at BC scores A1+B1 = 2/3; print M0 so A0, 1/3.
- s24_42 3b: best(A3 "5.9 m / s", C1+C1), QP "Show your working". Bare "5.9 m/s" scores 3/3; print withholds full
  credit. (1b, also "Show your working", already gives a bare answer only 3/4: consistent.)
- s24_32 3a: M0 "cone" then A1 "(because it has) lower centre of mass/gravity". "cylinder, lower centre of gravity"
  scores 1; print 0.
- s24_32 9b_ii: M1 "(switch is connected in) live (wire)" then A1 "(so appliance is) disconnected from main / supply
  ...". "neutral wire, so the appliance is disconnected from the supply" scores 1/2; print 0.
- s24_32 11b: M1 "distance" then A1 "travelled (in space) by light in one year owtte". "the time taken for light to
  travel in one year" can score 1/2; print 0.

Fix: encode the dependency as routes the engine can read, e.g. best(one point carrying M AND A at the full tariff,
M alone at 1) for M/A pairs (5b_ii: best(M+A route, M route) summed with the independent B1); for M0 + A1 one point
"cone AND lower centre of mass/gravity" [1]; for "Show your working" calculations make the A route's point require
working (and say so in the point text or a note on that point), keeping printed wording verbatim.

## Should-fix (6 leaves): underlined words the candidate writes are in notes, not underlined_required

- s24_42 3a "gravitational", "increases"; s24_42 7b_ii "iron", "copper".
- s24_32 4b_i "water"; s24_32 9a "insulation".
- w24_52 3g "screen"; w24_52 4 MP4 "initial", MP6 "graphs" (final s underlined).
- w24_61 3b "screen".
- m25_62 1d_i: print "lX = 10.0 cm" (capital X, as "mX" in 1d_ii and the QP); the leaf writes "lₓ". Also "10.0 cm"
  underlined (1 d.p. with unit) in notes only.

## Author's items checked

s24_42 8a split into 8a_i [1] + 8a_ii [3]: matches the print, nothing lost. s24_42 9b nuclide notation correct;
7b_ii diagram bullets one mark each. s24_32 8a and 11a_iii C-routes: best over A4 / C3 / C2 / C1+C1, no stacking,
consistent with compensatory C marks. Pools (s24_32 2a, 4b_i, 6b; m25_62 1a, 3e) caps and bullets correct.
s24_61 1(a) lead row has an empty Marks cell, so notes-only is right. m25_52 "lX" fine. s24_21: all 40 keys match;
Q14 printed "Question Discounted", kept as discounted:true.

Unsigned (cloud thread).
