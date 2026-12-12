# P1.0580.MS.2023+.u1 — progress

Thread: cmsg_01AK4ZcSS8bSsSZxRJUKBQVWEowgcp1bUfR1M5v9348PgK (cloud thread, unsigned commits)
Branch: ingest/w/0580-m23-s23-s24 (off origin/develop 2a4618a3)
Tools: read-only checkout of origin/tools/scheme-pipeline-import @ 9ba003a24 (not merged or copied here).
No model API was called. "method: ai_read" in the assemble report only means the leaves come from
overlays; every overlay was written by hand from the printed mark scheme page.

| stem | status | marks | overlays | notes |
|---|---|---|---|---|
| 0580_m23_ms_42 | complete | 130/130 | 54 (2 created: 9c, 12a) | det merged 9b+9c and 11e+12a; split back as printed |
| 0580_s23_ms_41 | complete | 130/130 | 52 | 2c: stray √(80²+50²−2×80×50×cos 75) printed in M2 cell, kept in text, not a point |
| 0580_s23_ms_42 | complete | 130/130 | 43 | 4d_ii: '2dep' dependency taken from 4d_i's printed note |
| 0580_s24_ms_41 | complete | 130/130 | 48 | 3d: printed '( )⁻¹' has empty brackets, kept as printed |

Blocked stems: none. Drawn answers (sketches, Venn shading, graph lines) are described in words from the
printed answer/criteria; none needed a picture that text can't hold.

## Source PDFs (not committed)
MS bytes match corpus/question-papers/manifest.json ms sha256 for all 4 stems
(s23/s24 from the manifest's recorded URLs; m23_42 from papacambridge, same sha as manifest).

## Encoding choices (differs from older det-parsed 0580 schemes)
- Every leaf rewritten with its printed partial marks: answer point = full marks, then best(answer, M/A/B/SC routes).
- Show-that / "show all working" leaves are the sum of the printed rows; no invented full-marks point.
- Levels (B3/B2/B1, M2/M1) as best(); "B1 for each" split into separate points.
- dep / If-0-scored conditions kept in point conditions and in the leaf notes.

Builders (regenerate the overlays): `builders/build_<stem>.py` with `builders/ovhelp.py`;
per-stem notes in `builders/notes-<stem>.md`.

## Steps
- det parse: 4/4 PARSED, 130/130.
- assemble (doubt=hold, no --release-held): complete 4, blocked 0, overlays applied 197, failed 0, held 0, S-f held 0.
- leafdiff vs det: meta same; leaf ids same except m23 (9c, 12a added).
- pytest tests/test_mark_schemes.py test_corpus_verify.py test_golden_corpus.py test_corpus_coverage.py
  test_mark_scheme_subject_codes.py test_reference_mark_schemes.py: 325 passed, 63 skipped.

Not in this unit: grade boundaries for s23/s24 (gb_series_missing) and shared manifests.

## Fix after first verification (2026-12-12)
Partial-credit points that only said "3 correct", "two correct values" or "one correct block" now name
what has to be correct (m23_42 2c_ii, 7a; s23_41 9c_i, both levels; s23_42 4c_i). Scan of every point,
accept and condition: no text split across lines. Re-assembled: 4 complete, 0 blocked.
