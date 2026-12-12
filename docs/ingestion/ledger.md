# Lemely ingestion ledger

Control file for the 2026-12-12 ingestion run. Lives on branch `ingest/control` only (no PR).
Coverage numbers are recomputed from the merged `develop` tree only.

- Baseline taken on `develop` @ `23fea6c18` (2026-12-12), window m16 → s26.
  s26 is the newest CAIE series with published schemes (w26 schemes publish Feb 2027).
- Command (no DB, no API):
  `corpus_coverage.py -s 0610:1,2,3,4,5,6 -s 0620:1,2,3,4,5,6 -s 0625:1,2,3,4,5,6 -s 0580 --from-year 2016 --through s26 --exceptions corpus/coverage-exceptions.json --grid`
  Run without installing project deps by stubbing the three DB-only imports of
  `lemely/reference_admin/sources/scheme_corpus.py` (coverage never calls them). Raw output: `baseline-2026-12-12.txt`.
- Machine-readable queue: `work-queue.json` (units with exact stems, GB holes, phantom suspects).

Status values: queued · running · verifying · integrating · merged · blocked · done.

## Task ledger

| unit | thread | status | stems done/blocked | PR | blockers |
|---|---|---|---|---|---|
| T0.1 port scheme_pipeline → scripts/scheme_pipeline | — | queued | — | — | — |
| T0.2 fix `_render_text_grid` + regression test | — | queued | — | — | — |
| T0.3a window 2016 for 0610/0620/0625/0580 + Pearson | — | queued | — | — | — |
| T0.3b P5 practicals in scope (0610/0620/0625) | — | queued | — | — | — |
| T0.3c `SERIES_BY_SUBJECT` in corpus_coverage.py | — | queued | — | — | see "Coverage-table notes" |
| T0.3d new codes in ingest_exam_dates / data-ingest.yml / thresholds | — | queued | — | — | — |
| T0.4a Pearson January series plumbing | — | queued | — | — | — |
| T0.4b IAL + 8MA0/9MA0 profiles and catalogues | — | queued | — | — | — |
| T0.5 baseline + work queue | this thread | done | 1628 components checked | — | — |
| P1.0620.QP (QP + page counts 2016→s26) | — | queued | 0/250 | — | per-unit QP lists below |
| P1.0620.MS.2023+ | — | queued | 0/43 | — | T0.1 |
| P1.0620.MS.2019-22 | — | queued | 0/54 | — | T0.1, T0.2 |
| P1.0620.MS.2016-18 | — | queued | 0/126 | — | T0.1, T0.2, T0.3a |
| P1.0620.GB | — | queued | 0/31 series | — | no 0620.json on develop |
| P1.0620.CAT | CAT+DATES thread (cmsg_01AK4ZcSS8bSsSZxRJUKBQVWDzL2QzwcJYSAm8M39fiazF) | merged | 0620.json (2026–28, active:false) | #515 | owner: import + publish in console |
| P1.0620.DATES | CAT+DATES thread (cmsg_01AK4ZcSS8bSsSZxRJUKBQVWDzL2QzwcJYSAm8M39fiazF) | merged | June 2027, 7 zones | #517 (d3672d2e) | Mar/Nov 2027 timetables not published (checked 2026-12-12) |
| P1.0620.DONE | — | queued | — | — | — |
| P1.0610.QP | — | queued | 0/264 | — | — |
| P1.0610.MS.2023+ | — | queued | 0/62 | — | T0.1 |
| P1.0610.MS.2019-22 | — | queued | 0/111 | — | T0.1, T0.2, T0.3a (0610 window starts 2023) |
| P1.0610.MS.2016-18 | — | queued | 0/126 | — | T0.1, T0.2, T0.3a |
| P1.0610.GB | — | queued | 12/31 series present | — | 2016–s22 missing |
| P1.0610.CAT | CAT+DATES thread (cmsg_01AK4ZcSS8bSsSZxRJUKBQVWDzL2QzwcJYSAm8M39fiazF) | done | already matches 2026–28 v3 syllabus | — | — |
| P1.0610.DATES | CAT+DATES thread (cmsg_01AK4ZcSS8bSsSZxRJUKBQVWDzL2QzwcJYSAm8M39fiazF) | merged | June 2027, 7 zones | #517 (d3672d2e) | Mar/Nov 2027 timetables not published (checked 2026-12-12) |
| P1.0610.DONE | — | queued | — | — | — |
| P1.0625.QP | — | queued | 0/206 | — | — |
| P1.0625.MS.2023+ | — | queued | 0/42 | — | T0.1 |
| P1.0625.MS.2019-22 | — | queued | 0/45 | — | T0.1, T0.2 |
| P1.0625.MS.2016-18 | — | queued | 0/126 | — | T0.1, T0.2, T0.3a |
| P1.0625.GB | — | queued | 6/31 series in repo file | — | thresholds automation loads 0625 into the DB; repo file holds only what it could not verify |
| P1.0625.CAT | CAT+DATES thread (cmsg_01AK4ZcSS8bSsSZxRJUKBQVWDzL2QzwcJYSAm8M39fiazF) | merged | 0625.json (2026–28, stays active) | #516 | open question to owner: P6 practical flag |
| P1.0625.DATES | — | queued | June 2027 present (7 zones) | — | Mar/Nov 2027 not loaded |
| P1.0625.DONE | — | queued | — | — | — |
| P1.0580.QP | — | queued | 0/91 | — | — |
| P1.0580.MS (2016-18 backfill + 2019+ gaps) | — | queued | 0/98 | — | T0.1, T0.3a |
| P1.0580.GB | — | queued | 6/31 series in repo file | — | thresholds automation loads 0580 into the DB |
| P1.0580.CAT | — | queued | no repo file | — | live subject |
| P1.0580.DATES | — | queued | June 2027 present (7 zones) | — | Mar/Nov 2027 not loaded |
| P1.0580.DONE | — | queued | — | — | — |
| P2.4MA1 (QP/MS/GB/CAT/DATES/DONE) | — | queued | 0 corpus files | — | corpus_coverage.py rejects non-digit codes (T0.3c) |
| P2.4WM (QP/MS/GB/CAT/DATES/DONE) | — | queued | 0 corpus files | — | same |
| P2.IAL Mathematics units | — | queued | 0 | — | T0.4b |
| P2.8MA0/9MA0 (+ Further Maths) | — | queued | 0 | — | T0.4b |
| P3.0 derive planned subject list | — | queued | — | — | after Phases 1–2 |
| C1 ledger + hourly owner update | coordinator | running | — | — | — |
| C2 integrator (one at a time) | — | queued | — | — | — |
| C3 independent verification | — | queued | — | — | — |


## Baseline summary (develop, m16 → s26)

Red components by kind and year band. A component is one paper variant of one series.
Papers 1–6 for the sciences (P5 practical included per T0.3b, P6 alternative to practical
already ingested), papers 1–4 for 0580.

| subject | expected | covered | red | MS red 2023+ / 19–22 / 16–18 | QP red 2023+ / 19–22 / 16–18 |
|---|---|---|---|---|---|
| 0620 | 444 | 193 | 251 | 46 / 54 / 126 | 59 / 66 / 126 |
| 0610 | 444 | 146 | 298 | 60 / 112 / 126 | 25 / 112 / 126 |
| 0625 | 444 | 232 | 211 | 40 / 45 / 126 | 37 / 41 / 126 |
| 0580 | 296 | 197 | 98 | 8 / 6 / 84 | 2 / 5 / 84 |

Notes:
- Every red cell is "file not in manifest" (MS, QP or both). No red cell is a bad scheme
  (metadata mismatch, hierarchy fault, SHA mismatch).
- 0610 P3–P6 are red for all of 2016–2022 because the 0610 window started at 2023; P1/P2 exist from m19.
- 0620 P4/P6 exist from 2019; P3 (core theory) and most P5 are missing in every series.
- 0620 w22, m23, m24, m25 have schemes but no question papers for most components.
- 0580 from 2019 has 14 red components (see units `P1.0580.MS.*`); `0580_s26_ms_41` is an approved exception.

## What already exists on develop

**Grade boundaries** (`reference/grade_boundaries/`): 0580, 0610, 0625, 5070. No 0620 file.
31 series expected per subject (m16 → s26, minus s20 which has no thresholds, decision 147).
These repo files hold only sessions the thresholds automation could not verify; that automation
(`scripts/ingest_thresholds.py`, ciegt + official PDF) loads 0580/0606/0625 straight into the DB,
which this thread cannot see. Present series:
- 0580: w22, m23, m24, m25, m26, s26
- 0610: w22, m23, s23, w23, m24, s24, w24, m25, s25, w25, m26, s26
- 0625: w22, m23, m24, m25, m26, s26
- 0620: none

Missing from the repo files:
- **0620**: 31/31 series missing: m16, s16, w16, m17, s17, w17, m18, s18, w18, m19, s19, w19, m20, w20, m21, s21, w21, m22, s22, w22, m23, s23, w23, m24, s24, w24, m25, s25, w25, m26, s26
- **0610**: 19/31 series missing: m16, s16, w16, m17, s17, w17, m18, s18, w18, m19, s19, w19, m20, w20, m21, s21, w21, m22, s22
- **0625**: 25/31 series missing: m16, s16, w16, m17, s17, w17, m18, s18, w18, m19, s19, w19, m20, w20, m21, s21, w21, m22, s22, s23, w23, s24, w24, s25, w25
- **0580**: 25/31 series missing: m16, s16, w16, m17, s17, w17, m18, s18, w18, m19, s19, w19, m20, w20, m21, s21, w21, m22, s22, s23, w23, s24, w24, s25, w25

Pearson boundaries are in `reference-imports/pearson/` (not `reference/grade_boundaries/`):
4MA1 jan19–jan23, may19, oct20, oct21, may22, may23, oct23, may24, oct24, may25, oct25, may26;
4WM may25, oct25, may26.

**Catalogues** (`reference/catalogue/`): 0610, 4MA1, 4WM, 5070, all `active:false`.
No 0620 file (remote branches `content/0620-*` and `feat/0620-coverage-window` may hold one).
0580 and 0625 are live subjects with no file here.

**Exam dates 2027** (`exam-dates/`): only `2027-may-june/`, zones 1–6 + UK, 12 rows per zone:
0580 (4), 0606 (2), 0625 (6). Nothing for 0610 or 0620; no March 2027 or November 2027 rows.
Pearson summer 2027 (4MA1/4WM, 8 rows) is in `reference-imports/pearson/exam-dates-summer-2027.json`.
`scripts/ingest_exam_dates.py` accepts only 0580/0606/0625 today (T0.3d).

**Coverage exceptions**: 3 entries (0580_s26_ms_41, 0625_s20_ms_33, 0625_s20_qp_33). No P5
out-of-scope entries exist to remove.

## Coverage-table notes for T0.3c

- **Under-expected**: May/June 2026 has variant 7 for papers 1 and 2 (`_17`, `_27`). The 0610 and
  0625 s26 boundary files list components 17 and 27, and the corpus has `0620_s26_ms_17/27` (no QPs).
  `corpus_coverage.py` never expects variant 7, so these are invisible today. Queued in the s26 units.
  On papacambridge the MS PDFs exist for 0610 and 0625 `s26_ms_17/27`, but every `s26_qp_17/27`
  (0610, 0620, 0625) returns 404, so those QPs need another official source. No variant 7 for 0580 s26 or 0610 s25.
- **Pearson**: `parse_subject` accepts four-digit codes only, so 4MA1/4WM/IAL/GCE codes cannot be
  run at all today. All Pearson components are uncovered (0 corpus files).
- Feb/Mar already expects variant 2 only, so there are no m-variant-1/3 phantoms in this baseline.
- Phantom suspects (expected by the table but not on papacambridge, checked 2026-12-12 with a
  byte-range request on 360 stems; confirm before T0.3c drops them; they are left out of the units):
- 0620_w23_*_51 (papacambridge: 404)
- 0620_w24_*_51 (papacambridge: 404)
- 0620_w25_*_51 (papacambridge: 404)
- 0610_w21_*_53 (papacambridge: 404)
  The three 0620 cells are 404 for both QP and MS; 0620 w16–w22 do have `qp_51`, so Oct/Nov P5 likely
  dropped variant 1 from 2023 and these are probably real phantoms. `0610_w21_qp_53` is a lone gap
  (w20 and w22 have 53), so it is more likely a missing file: look on another source first.
  Every other probed cell (Feb/Mar 2016–18 for all three sciences, every P5 cell, every red 0580 cell) has a PDF.

## Work queue (priority order)

Units are one subject × 1–3 series. Bands run 2023+ → 2019–22 → 2016–18; within a band
0620 → 0580 → 0610 → 0625. Each unit fetches its QPs, encodes its MSs, and its series' GB
holes go to the subject's GB unit. Phantom suspects are left out of the stem lists.

| unit | thread | status | stems done/blocked | PR | blockers |
|---|---|---|---|---|---|
| P1.0620.MS.2023+.u1 (m23, s23, w23) | T0.5 thread (cmsg_01AK4ZcSS8bSsSZxRJUKBQVWHSVuAMiYe4fG2gkghrnZ4H) | verifier blocking fixes pushed, awaiting re-check | MS 12/12 on branch ingest/w/0620-m23-s23-w23; verdicts aa7f3d11 blocked 8, fixed in e8c37984 | — | verifier re-check; integration after T0.1 |
| P1.0620.MS.2023+.u2 (m24, s24, w24) | MS 0620 2023+ u2 (cmsg_01AK4ZcSS8bSsSZxRJUKBQVWCYtg3zsGzZ52C3D4A2BNHr) | MS drafted, awaiting verifier | MS 13/13 done, 0 blocked, on branch ingest/w/0620-m24-s24-w24 (overlays + progress in work/0620-2023-u2/); 17 QP not started | — | verifier thread; integration after T0.1; QP needs T0.3b (P5) |
| P1.0620.MS.2023+.u3 (m25, s25, w25) | T0.5 thread (cmsg_01AK4ZcSS8bSsSZxRJUKBQVWHSVuAMiYe4fG2gkghrnZ4H) | MS drafted, awaiting verifier | MS 10/10 done, 0 blocked (drawn answers written as faithful descriptions), on branch ingest/w/0620-m25-s25-w25 (overlays, progress and post/ step in work/0620-2023-u3/); QP owned by P1.0620.QP | — | verifier thread; integration after T0.1 |
| P1.0620.MS.2023+.u4 (m26, s26) | MS 0620 2023+ u2 thread, now u4 (cmsg_01AK4ZcSS8bSsSZxRJUKBQVWCYtg3zsGzZ52C3D4A2BNHr) | MS drafted, awaiting verifier | MS 5/8 done on branch ingest/w/0620-m26-s26 (overlays + progress in work/0620-2023-u4/); 3 blocked: m26_32 (3(d)(iv) removed from paper, needs policy call on max 79 vs 80), s26_51 and s26_52 (papacambridge copy prints fake sub-labels in Q1-Q2; needs another PDF copy or a restructure tool); 10 QP not started | — | verifier thread; integration after T0.1; QP owned by P1.0620.QP |
| P1.0580.MS.2023+.u1 (m23, s23, s24) | MS 0580 2023+ u1 (cmsg_01AK4ZcSS8bSsSZxRJUKBQVWEowgcp1bUfR1M5v9348PgK) | MS drafted, awaiting verifier | MS 4/4 done, 0 blocked, on branch ingest/w/0580-m23-s23-s24 (overlays + progress in work/0580-2023-u1/); no QP in this unit | — | verifier thread; integration after T0.1; GB s23/s24 belongs to P1.0580.GB |
| P1.0580.MS.2023+.u2 (s25, w25, s26) | — | queued | 4 MS / 2 QP to do | — | T0.1 |
| P1.0610.MS.2023+.u1 (m23, s23, w23) | cmsg_01AK4ZcSS8bSsSZxRJUKBQVW5n8hiMWmPAStzVJ8w8oySz | integrator gate-scan fixes pushed, awaiting integrator | 16/16 MS complete, 0 blocked; verifier re-check 9929574b 16 pass; integrator scan fixes: 12 leaves (named blanks, must-match pairs = defect class 5); m23_32 5c condition dropped after verifier d0bc9891 | branch `ingest/w/0610-m23-s23-w23` @ 40df8b3c | integrator (batch 2) |
| P1.0610.MS.2023+.u2 (m24, s24, w24) | cmsg_01AK4ZcSS8bSsSZxRJUKBQVW5n8hiMWmPAStzVJ8w8oySz | integrator gate-scan fixes pushed, awaiting integrator | 15/15 MS complete, 0 blocked; verdicts 774f5b9f 15 pass; integrator scan fixes: s24_32 1a_i, s24_53 1a_vi | branch `ingest/w/0610-m24-s24-w24` @ f2f1507d | integrator (batch 2) |
| P1.0610.MS.2023+.u3 (m25, s25, w25) | — | queued | 17 MS / 7 QP to do | — | T0.1, T0.3b (P5) |
| P1.0610.MS.2023+.u4 (m26, s26) | — | queued | 14 MS / 6 QP to do | — | T0.1, T0.3b (P5) |
| P1.0625.MS.2023+.u1 (m23, w23, m24) | CAT+DATES thread (cmsg_01AK4ZcSS8bSsSZxRJUKBQVWDzL2QzwcJYSAm8M39fiazF) | verifying | 7/8 MS done, 1 blocked; 8 QP fetched | branch ingest/w/0625-m23-w23-m24 @ 8fdd91a7 | 0625_w23_ms_31: printed scheme totals 79/80 (7(c)); no public erratum (checked 12 Dec) |
| P1.0625.MS.2023+.u2 (s24, w24, m25) | CAT+DATES thread (cmsg_01AK4ZcSS8bSsSZxRJUKBQVWDzL2QzwcJYSAm8M39fiazF) | verifying | 11/12 MS done, 1 blocked; 12 QP fetched | branch ingest/w/0625-s24-w24-m25 @ 2698e8ea | 0625_w24_ms_62: printed scheme totals 39/40 (Q4 MP2+MP3 row marked 1; same row is 2 in w24_ms_52) |
| P1.0625.MS.2023+.u3 (s25, w25, m26) | — | queued | 13 MS / 10 QP to do | — | T0.1, T0.3b (P5) |
| P1.0625.MS.2023+.u4 (s26) | — | queued | 9 MS / 9 QP to do | — | T0.1, T0.3b (P5) |
| P1.0620.MS.2019-22.u1 (m19, s19, w19) | T0.5 thread (cmsg_01AK4ZcSS8bSsSZxRJUKBQVWHSVuAMiYe4fG2gkghrnZ4H) | written, awaiting verifier (2026-12-12 13:27Z) | 13/13 MS complete, unverified; branch ingest/w/0620-m19-s19-w19 @ 539893af | — | QP owned by P1.0620.QP; GB m19/s19/w19 missing |
| P1.0620.MS.2019-22.u2 (m20, s20, w20) | T0.5 thread (cmsg_01AK4ZcSS8bSsSZxRJUKBQVWHSVuAMiYe4fG2gkghrnZ4H) | running (MS claimed 2026-12-12 13:31Z) | 0/14 MS; branch ingest/w/0620-m20-s20-w20 | — | QP owned by P1.0620.QP |
| P1.0620.MS.2019-22.u3 (m21, s21, w21) | — | queued | 15 MS / 15 QP to do | — | T0.1, T0.2, T0.3b (P5) |
| P1.0620.MS.2019-22.u4 (m22, s22, w22) | — | queued | 12 MS / 24 QP to do | — | T0.1, T0.2, T0.3b (P5) |
| P1.0580.MS.2019-22.u1 (w19, w20, s21) | — | queued | 5 MS / 4 QP to do | — | T0.1, T0.2 |
| P1.0580.MS.2019-22.u2 (w22) | — | queued | 1 MS / 1 QP to do | — | T0.1, T0.2 |
| P1.0610.MS.2019-22.u1 (m19, s19) | — | queued | 16 MS / 16 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0610.MS.2019-22.u2 (w19, m20) | — | queued | 16 MS / 16 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0610.MS.2019-22.u3 (s20, w20) | — | queued | 24 MS / 24 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0610.MS.2019-22.u4 (m21, s21) | — | queued | 16 MS / 16 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0610.MS.2019-22.u5 (w21, m22) | — | queued | 15 MS / 15 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0610.MS.2019-22.u6 (s22, w22) | — | queued | 24 MS / 24 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0625.MS.2019-22.u1 (m19, s19, w19) | — | queued | 13 MS / 12 QP to do | — | T0.1, T0.2, T0.3b (P5) |
| P1.0625.MS.2019-22.u2 (m20, s20, w20) | — | queued | 9 MS / 9 QP to do | — | T0.1, T0.2, T0.3b (P5) |
| P1.0625.MS.2019-22.u3 (s21, w21, m22) | — | queued | 8 MS / 7 QP to do | — | T0.1, T0.2, T0.3b (P5) |
| P1.0625.MS.2019-22.u4 (s22, w22) | — | queued | 15 MS / 13 QP to do | — | T0.1, T0.2, T0.3b (P5) |
| P1.0620.MS.2016-18.u1 (m16, s16) | — | queued | 24 MS / 24 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0620.MS.2016-18.u2 (w16, m17) | — | queued | 24 MS / 24 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0620.MS.2016-18.u3 (s17) | — | queued | 18 MS / 18 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0620.MS.2016-18.u4 (w17, m18) | — | queued | 24 MS / 24 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0620.MS.2016-18.u5 (s18) | — | queued | 18 MS / 18 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0620.MS.2016-18.u6 (w18) | — | queued | 18 MS / 18 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0580.MS.2016-18.u1 (m16, s16) | — | queued | 16 MS / 16 QP to do | — | T0.1, T0.2, T0.3a |
| P1.0580.MS.2016-18.u2 (w16, m17) | — | queued | 16 MS / 16 QP to do | — | T0.1, T0.2, T0.3a |
| P1.0580.MS.2016-18.u3 (s17, w17) | — | queued | 24 MS / 24 QP to do | — | T0.1, T0.2, T0.3a |
| P1.0580.MS.2016-18.u4 (m18, s18) | — | queued | 16 MS / 16 QP to do | — | T0.1, T0.2, T0.3a |
| P1.0580.MS.2016-18.u5 (w18) | — | queued | 12 MS / 12 QP to do | — | T0.1, T0.2, T0.3a |
| P1.0610.MS.2016-18.u1 (m16, s16) | — | queued | 24 MS / 24 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0610.MS.2016-18.u2 (w16, m17) | — | queued | 24 MS / 24 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0610.MS.2016-18.u3 (s17) | — | queued | 18 MS / 18 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0610.MS.2016-18.u4 (w17, m18) | — | queued | 24 MS / 24 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0610.MS.2016-18.u5 (s18) | — | queued | 18 MS / 18 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0610.MS.2016-18.u6 (w18) | — | queued | 18 MS / 18 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0625.MS.2016-18.u1 (m16, s16) | — | queued | 24 MS / 24 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0625.MS.2016-18.u2 (w16, m17) | — | queued | 24 MS / 24 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0625.MS.2016-18.u3 (s17) | — | queued | 18 MS / 18 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0625.MS.2016-18.u4 (w17, m18) | — | queued | 24 MS / 24 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0625.MS.2016-18.u5 (s18) | — | queued | 18 MS / 18 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |
| P1.0625.MS.2016-18.u6 (w18) | — | queued | 18 MS / 18 QP to do | — | T0.1, T0.2, T0.3a, T0.3b (P5) |

## Unit stem lists

### P1.0620.MS.2023+.u1 (m23, s23, w23)

- MS (12): 0620_m23_ms_{32,52}; 0620_s23_ms_{31,32,33,51,53}; 0620_w23_ms_{31,32,33,52,53}
- QP (16): 0620_m23_qp_{12,22,32,42,52,62}; 0620_s23_qp_{31,32,33,51,53}; 0620_w23_qp_{31,32,33,52,53}
- GB series missing from `reference/grade_boundaries/0620.json`: m23, s23, w23

### P1.0620.MS.2023+.u2 (m24, s24, w24)

- MS (13): 0620_m24_ms_{32,52}; 0620_s24_ms_{31,32,33,51,52,53}; 0620_w24_ms_{31,32,33,52,53}
- QP (17): 0620_m24_qp_{12,22,32,42,52,62}; 0620_s24_qp_{31,32,33,51,52,53}; 0620_w24_qp_{31,32,33,52,53}
- GB series missing from `reference/grade_boundaries/0620.json`: m24, s24, w24

### P1.0620.MS.2023+.u3 (m25, s25, w25)

- MS (10): 0620_m25_ms_{32}; 0620_s25_ms_{31,32,33,52}; 0620_w25_ms_{31,32,33,52,53}
- QP (15): 0620_m25_qp_{12,22,32,42,52,62}; 0620_s25_qp_{31,32,33,52}; 0620_w25_qp_{31,32,33,52,53}
- GB series missing from `reference/grade_boundaries/0620.json`: m25, s25, w25

### P1.0620.MS.2023+.u4 (m26, s26)

- MS (8): 0620_m26_ms_{32,52}; 0620_s26_ms_{31,32,33,51,52,53}
- QP (10): 0620_m26_qp_{32,52}; 0620_s26_qp_{31,32,33,51,52,53,17,27}
- Note: includes s26 variant 7 (_17/_27), not expected by corpus_coverage.py yet
- GB series missing from `reference/grade_boundaries/0620.json`: m26, s26

### P1.0580.MS.2023+.u1 (m23, s23, s24)

- MS (4): 0580_m23_ms_{42}; 0580_s23_ms_{41,42}; 0580_s24_ms_{41}
- QP (0): none
- GB series missing from `reference/grade_boundaries/0580.json`: s23, s24

### P1.0580.MS.2023+.u2 (s25, w25, s26)

- MS (4): 0580_s25_ms_{41}; 0580_w25_ms_{22}; 0580_s26_ms_{13,21}
- QP (2): 0580_s25_qp_{41}; 0580_w25_qp_{22}
- GB series missing from `reference/grade_boundaries/0580.json`: s25, w25

### P1.0610.MS.2023+.u1 (m23, s23, w23)

- MS (16): 0610_m23_ms_{32,52}; 0610_s23_ms_{31,32,33,43,51,52,53}; 0610_w23_ms_{31,32,33,43,51,52,53}
- QP (7): 0610_m23_qp_{52}; 0610_s23_qp_{51,52,53}; 0610_w23_qp_{51,52,53}
- GB series missing from `reference/grade_boundaries/0610.json`: none

### P1.0610.MS.2023+.u2 (m24, s24, w24)

- MS (15): 0610_m24_ms_{32,52}; 0610_s24_ms_{31,32,33,43,51,52,53}; 0610_w24_ms_{31,33,41,51,52,53}
- QP (7): 0610_m24_qp_{52}; 0610_s24_qp_{51,52,53}; 0610_w24_qp_{51,52,53}
- GB series missing from `reference/grade_boundaries/0610.json`: none

### P1.0610.MS.2023+.u3 (m25, s25, w25)

- MS (17): 0610_m25_ms_{32,52}; 0610_s25_ms_{31,32,33,42,51,52,53}; 0610_w25_ms_{31,32,33,41,43,51,52,53}
- QP (7): 0610_m25_qp_{52}; 0610_s25_qp_{51,52,53}; 0610_w25_qp_{51,52,53}
- GB series missing from `reference/grade_boundaries/0610.json`: none

### P1.0610.MS.2023+.u4 (m26, s26)

- MS (14): 0610_m26_ms_{32,42,52}; 0610_s26_ms_{31,32,33,41,42,43,51,52,53,17,27}
- QP (6): 0610_m26_qp_{52}; 0610_s26_qp_{51,52,53,17,27}
- Note: includes s26 variant 7 (_17/_27), not expected by corpus_coverage.py yet
- GB series missing from `reference/grade_boundaries/0610.json`: none

### P1.0625.MS.2023+.u1 (m23, w23, m24)

- MS (8): 0625_m23_ms_{52,62}; 0625_w23_ms_{31,51,53,61}; 0625_m24_ms_{52,62}
- QP (8): 0625_m23_qp_{52,62}; 0625_w23_qp_{31,51,53,61}; 0625_m24_qp_{52,62}
- GB series missing from `reference/grade_boundaries/0625.json`: w23

### P1.0625.MS.2023+.u2 (s24, w24, m25)

- MS (12): 0625_s24_ms_{21,32,42,61}; 0625_w24_ms_{51,52,53,61,62,63}; 0625_m25_ms_{52,62}
- QP (12): 0625_s24_qp_{21,32,42,61}; 0625_w24_qp_{51,52,53,61,62,63}; 0625_m25_qp_{52,62}
- GB series missing from `reference/grade_boundaries/0625.json`: s24, w24

### P1.0625.MS.2023+.u3 (s25, w25, m26)

- MS (13): 0625_s25_ms_{31,42}; 0625_w25_ms_{31,43,51,52,53,61,62,63}; 0625_m26_ms_{42,52,62}
- QP (10): 0625_s25_qp_{31}; 0625_w25_qp_{31,51,52,53,61,62,63}; 0625_m26_qp_{52,62}
- GB series missing from `reference/grade_boundaries/0625.json`: s25, w25

### P1.0625.MS.2023+.u4 (s26)

- MS (9): 0625_s26_ms_{41,51,52,53,61,62,63,17,27}
- QP (9): 0625_s26_qp_{41,51,52,53,61,62,63,17,27}
- Note: includes s26 variant 7 (_17/_27), not expected by corpus_coverage.py yet
- GB series missing from `reference/grade_boundaries/0625.json`: none

### P1.0620.MS.2019-22.u1 (m19, s19, w19)

- MS (13): 0620_m19_ms_{32}; 0620_s19_ms_{31,32,33,51,52,53}; 0620_w19_ms_{31,32,33,51,52,53}
- QP (13): 0620_m19_qp_{32}; 0620_s19_qp_{31,32,33,51,52,53}; 0620_w19_qp_{31,32,33,51,52,53}
- GB series missing from `reference/grade_boundaries/0620.json`: m19, s19, w19

### P1.0620.MS.2019-22.u2 (m20, s20, w20)

- MS (14): 0620_m20_ms_{32,52}; 0620_s20_ms_{31,32,33,51,52,53}; 0620_w20_ms_{31,32,33,51,52,53}
- QP (14): 0620_m20_qp_{32,52}; 0620_s20_qp_{31,32,33,51,52,53}; 0620_w20_qp_{31,32,33,51,52,53}
- GB series missing from `reference/grade_boundaries/0620.json`: m20, w20

### P1.0620.MS.2019-22.u3 (m21, s21, w21)

- MS (15): 0620_m21_ms_{32,52}; 0620_s21_ms_{12,31,32,33,51,52,53}; 0620_w21_ms_{31,32,33,51,52,53}
- QP (15): 0620_m21_qp_{32,52}; 0620_s21_qp_{12,31,32,33,51,52,53}; 0620_w21_qp_{31,32,33,51,52,53}
- GB series missing from `reference/grade_boundaries/0620.json`: m21, s21, w21

### P1.0620.MS.2019-22.u4 (m22, s22, w22)

- MS (12): 0620_m22_ms_{32}; 0620_s22_ms_{31,32,33,51,53}; 0620_w22_ms_{31,32,33,51,52,53}
- QP (24): 0620_m22_qp_{32}; 0620_s22_qp_{31,32,33,51,53}; 0620_w22_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0620.json`: m22, s22, w22

### P1.0580.MS.2019-22.u1 (w19, w20, s21)

- MS (5): 0580_w19_ms_{23,41}; 0580_w20_ms_{12}; 0580_s21_ms_{23,32}
- QP (4): 0580_w19_qp_{23,41}; 0580_w20_qp_{12}; 0580_s21_qp_{23}
- GB series missing from `reference/grade_boundaries/0580.json`: w19, w20, s21

### P1.0580.MS.2019-22.u2 (w22)

- MS (1): 0580_w22_ms_{21}
- QP (1): 0580_w22_qp_{21}
- GB series missing from `reference/grade_boundaries/0580.json`: none

### P1.0610.MS.2019-22.u1 (m19, s19)

- MS (16): 0610_m19_ms_{32,42,52,62}; 0610_s19_ms_{31,32,33,41,42,43,51,52,53,61,62,63}
- QP (16): 0610_m19_qp_{32,42,52,62}; 0610_s19_qp_{31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0610.json`: m19, s19

### P1.0610.MS.2019-22.u2 (w19, m20)

- MS (16): 0610_w19_ms_{31,32,33,41,42,43,51,52,53,61,62,63}; 0610_m20_ms_{32,42,52,62}
- QP (16): 0610_w19_qp_{31,32,33,41,42,43,51,52,53,61,62,63}; 0610_m20_qp_{32,42,52,62}
- GB series missing from `reference/grade_boundaries/0610.json`: w19, m20

### P1.0610.MS.2019-22.u3 (s20, w20)

- MS (24): 0610_s20_ms_{31,32,33,41,42,43,51,52,53,61,62,63}; 0610_w20_ms_{31,32,33,41,42,43,51,52,53,61,62,63}
- QP (24): 0610_s20_qp_{31,32,33,41,42,43,51,52,53,61,62,63}; 0610_w20_qp_{31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0610.json`: w20

### P1.0610.MS.2019-22.u4 (m21, s21)

- MS (16): 0610_m21_ms_{32,42,52,62}; 0610_s21_ms_{31,32,33,41,42,43,51,52,53,61,62,63}
- QP (16): 0610_m21_qp_{32,42,52,62}; 0610_s21_qp_{31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0610.json`: m21, s21

### P1.0610.MS.2019-22.u5 (w21, m22)

- MS (15): 0610_w21_ms_{31,32,33,41,42,43,51,52,61,62,63}; 0610_m22_ms_{32,42,52,62}
- QP (15): 0610_w21_qp_{31,32,33,41,42,43,51,52,61,62,63}; 0610_m22_qp_{32,42,52,62}
- GB series missing from `reference/grade_boundaries/0610.json`: w21, m22

### P1.0610.MS.2019-22.u6 (s22, w22)

- MS (24): 0610_s22_ms_{31,32,33,41,42,43,51,52,53,61,62,63}; 0610_w22_ms_{31,32,33,41,42,43,51,52,53,61,62,63}
- QP (24): 0610_s22_qp_{31,32,33,41,42,43,51,52,53,61,62,63}; 0610_w22_qp_{31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0610.json`: s22

### P1.0625.MS.2019-22.u1 (m19, s19, w19)

- MS (13): 0625_m19_ms_{42}; 0625_s19_ms_{51,52,53,61,62,63}; 0625_w19_ms_{33,41,42,52,61,63}
- QP (12): 0625_s19_qp_{51,52,53,61,62,63}; 0625_w19_qp_{33,41,42,52,61,63}
- GB series missing from `reference/grade_boundaries/0625.json`: m19, s19, w19

### P1.0625.MS.2019-22.u2 (m20, s20, w20)

- MS (9): 0625_m20_ms_{62}; 0625_s20_ms_{42,43}; 0625_w20_ms_{41,42,53,61,62,63}
- QP (9): 0625_m20_qp_{62}; 0625_s20_qp_{42,43}; 0625_w20_qp_{41,42,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0625.json`: m20, w20

### P1.0625.MS.2019-22.u3 (s21, w21, m22)

- MS (8): 0625_s21_ms_{32,52}; 0625_w21_ms_{41,52,53,62}; 0625_m22_ms_{32,42}
- QP (7): 0625_s21_qp_{32,52}; 0625_w21_qp_{41,52,53,62}; 0625_m22_qp_{32}
- GB series missing from `reference/grade_boundaries/0625.json`: s21, w21, m22

### P1.0625.MS.2019-22.u4 (s22, w22)

- MS (15): 0625_s22_ms_{31,42,43,52,62}; 0625_w22_ms_{31,32,41,43,51,52,53,61,62,63}
- QP (13): 0625_s22_qp_{31,42,43,52,62}; 0625_w22_qp_{31,32,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0625.json`: s22

### P1.0620.MS.2016-18.u1 (m16, s16)

- MS (24): 0620_m16_ms_{12,22,32,42,52,62}; 0620_s16_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- QP (24): 0620_m16_qp_{12,22,32,42,52,62}; 0620_s16_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0620.json`: m16, s16

### P1.0620.MS.2016-18.u2 (w16, m17)

- MS (24): 0620_w16_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}; 0620_m17_ms_{12,22,32,42,52,62}
- QP (24): 0620_w16_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}; 0620_m17_qp_{12,22,32,42,52,62}
- GB series missing from `reference/grade_boundaries/0620.json`: w16, m17

### P1.0620.MS.2016-18.u3 (s17)

- MS (18): 0620_s17_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- QP (18): 0620_s17_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0620.json`: s17

### P1.0620.MS.2016-18.u4 (w17, m18)

- MS (24): 0620_w17_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}; 0620_m18_ms_{12,22,32,42,52,62}
- QP (24): 0620_w17_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}; 0620_m18_qp_{12,22,32,42,52,62}
- GB series missing from `reference/grade_boundaries/0620.json`: w17, m18

### P1.0620.MS.2016-18.u5 (s18)

- MS (18): 0620_s18_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- QP (18): 0620_s18_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0620.json`: s18

### P1.0620.MS.2016-18.u6 (w18)

- MS (18): 0620_w18_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- QP (18): 0620_w18_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0620.json`: w18

### P1.0580.MS.2016-18.u1 (m16, s16)

- MS (16): 0580_m16_ms_{12,22,32,42}; 0580_s16_ms_{11,12,13,21,22,23,31,32,33,41,42,43}
- QP (16): 0580_m16_qp_{12,22,32,42}; 0580_s16_qp_{11,12,13,21,22,23,31,32,33,41,42,43}
- GB series missing from `reference/grade_boundaries/0580.json`: m16, s16

### P1.0580.MS.2016-18.u2 (w16, m17)

- MS (16): 0580_w16_ms_{11,12,13,21,22,23,31,32,33,41,42,43}; 0580_m17_ms_{12,22,32,42}
- QP (16): 0580_w16_qp_{11,12,13,21,22,23,31,32,33,41,42,43}; 0580_m17_qp_{12,22,32,42}
- GB series missing from `reference/grade_boundaries/0580.json`: w16, m17

### P1.0580.MS.2016-18.u3 (s17, w17)

- MS (24): 0580_s17_ms_{11,12,13,21,22,23,31,32,33,41,42,43}; 0580_w17_ms_{11,12,13,21,22,23,31,32,33,41,42,43}
- QP (24): 0580_s17_qp_{11,12,13,21,22,23,31,32,33,41,42,43}; 0580_w17_qp_{11,12,13,21,22,23,31,32,33,41,42,43}
- GB series missing from `reference/grade_boundaries/0580.json`: s17, w17

### P1.0580.MS.2016-18.u4 (m18, s18)

- MS (16): 0580_m18_ms_{12,22,32,42}; 0580_s18_ms_{11,12,13,21,22,23,31,32,33,41,42,43}
- QP (16): 0580_m18_qp_{12,22,32,42}; 0580_s18_qp_{11,12,13,21,22,23,31,32,33,41,42,43}
- GB series missing from `reference/grade_boundaries/0580.json`: m18, s18

### P1.0580.MS.2016-18.u5 (w18)

- MS (12): 0580_w18_ms_{11,12,13,21,22,23,31,32,33,41,42,43}
- QP (12): 0580_w18_qp_{11,12,13,21,22,23,31,32,33,41,42,43}
- GB series missing from `reference/grade_boundaries/0580.json`: w18

### P1.0610.MS.2016-18.u1 (m16, s16)

- MS (24): 0610_m16_ms_{12,22,32,42,52,62}; 0610_s16_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- QP (24): 0610_m16_qp_{12,22,32,42,52,62}; 0610_s16_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0610.json`: m16, s16

### P1.0610.MS.2016-18.u2 (w16, m17)

- MS (24): 0610_w16_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}; 0610_m17_ms_{12,22,32,42,52,62}
- QP (24): 0610_w16_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}; 0610_m17_qp_{12,22,32,42,52,62}
- GB series missing from `reference/grade_boundaries/0610.json`: w16, m17

### P1.0610.MS.2016-18.u3 (s17)

- MS (18): 0610_s17_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- QP (18): 0610_s17_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0610.json`: s17

### P1.0610.MS.2016-18.u4 (w17, m18)

- MS (24): 0610_w17_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}; 0610_m18_ms_{12,22,32,42,52,62}
- QP (24): 0610_w17_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}; 0610_m18_qp_{12,22,32,42,52,62}
- GB series missing from `reference/grade_boundaries/0610.json`: w17, m18

### P1.0610.MS.2016-18.u5 (s18)

- MS (18): 0610_s18_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- QP (18): 0610_s18_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0610.json`: s18

### P1.0610.MS.2016-18.u6 (w18)

- MS (18): 0610_w18_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- QP (18): 0610_w18_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0610.json`: w18

### P1.0625.MS.2016-18.u1 (m16, s16)

- MS (24): 0625_m16_ms_{12,22,32,42,52,62}; 0625_s16_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- QP (24): 0625_m16_qp_{12,22,32,42,52,62}; 0625_s16_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0625.json`: m16, s16

### P1.0625.MS.2016-18.u2 (w16, m17)

- MS (24): 0625_w16_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}; 0625_m17_ms_{12,22,32,42,52,62}
- QP (24): 0625_w16_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}; 0625_m17_qp_{12,22,32,42,52,62}
- GB series missing from `reference/grade_boundaries/0625.json`: w16, m17

### P1.0625.MS.2016-18.u3 (s17)

- MS (18): 0625_s17_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- QP (18): 0625_s17_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0625.json`: s17

### P1.0625.MS.2016-18.u4 (w17, m18)

- MS (24): 0625_w17_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}; 0625_m18_ms_{12,22,32,42,52,62}
- QP (24): 0625_w17_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}; 0625_m18_qp_{12,22,32,42,52,62}
- GB series missing from `reference/grade_boundaries/0625.json`: w17, m18

### P1.0625.MS.2016-18.u5 (s18)

- MS (18): 0625_s18_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- QP (18): 0625_s18_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0625.json`: s18

### P1.0625.MS.2016-18.u6 (w18)

- MS (18): 0625_w18_ms_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- QP (18): 0625_w18_qp_{11,12,13,21,22,23,31,32,33,41,42,43,51,52,53,61,62,63}
- GB series missing from `reference/grade_boundaries/0625.json`: w18

