# P1.0610.GB progress

Unit: CAIE IGCSE 0610 grade boundaries, every series 2016 to latest published.

## Done (2026-12-12)
- 31 series in reference/grade_boundaries/0610.json: m16-m26, s16-s26 (no s20), w16-w25.
- 19 new series fetched (papacambridge; s19 from xtremepapers because the papacambridge copy is truncated).
- s24 found on cambridgeinternational.org (official); same sha256 as the copy the committed rows came from.
- Every new cell cross-checked with poppler pdftotext (0 mismatches) and against the page images.
- Committed w22..s26 rows re-parsed from allowed-mirror copies: identical.
- Hand-corrections: P1 option (component 50) for s22 and w22, which the parser drops.
- Pre-s22 option rows: maxMarkAfterWeighting 200 from the printed sentence.
- bestexamhelp sourceUrls (w22, m23, m24, m25, s24) re-pointed to papacambridge / cambridgeinternational.org.
- New provenance manifest reference/grade_boundaries/sources/0610.json (URL + sha256 per series; s20, w26 evidence).
- Not published: s20 (exams cancelled; NO_THRESHOLDS), w26 (results Jan 2027; too_new).
- Tests: tests/test_reference_grade_boundaries.py updated; 19 passed (with local Postgres).
