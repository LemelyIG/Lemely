# P1.GB 0625 + 0580 grade boundaries — progress

Updated 2026-12-12 ~05:00 UTC.

- Fetched all threshold PDFs 2016–2025 for 0625 and 0580 from papacambridge (Sources/gt, not committed). 58/60 found; s20 404 for both (June 2020 not held).
- Parsed with lemely/io/threshold_pdf.py; independent pdftotext -layout read agrees on every value (0 diffs). P1 option (component 50) added from layout read where printed (parser skips codes with a digit).
- All 58 documents checked cell by cell against page images: 0 mismatches. Existing rows (w22, m23–m25) re-read identically; 0580 w22 lacked the P1 row → added.
- 0625: PR #513 (branch gb/0625-2016-2025), review PASS, develop merged in (0620 conventions: grade_boundary_exceptions, sources/<code>.json manifest). Waiting on CI pre-commit, then merge.
- 0580: branch gb/0580-2016-2025 committed (JSON + sources manifest). Still to do after #513 merges: merge develop, test edits (window, completeness, manifest, June 2020 exception), exceptions entry, PR, merge.
