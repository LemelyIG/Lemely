# P1.0580.MS.2023+.u2 — 0580 mark schemes s25, w25, s26

Thread: "MS 0580 2023+ u1" (cmsg_01AK4ZcSS8bSsSZxRJUKBQVWEowgcp1bUfR1M5v9348PgK), second unit.
Branch: `ingest/w/0580-s25-w25-s26` off origin/develop @ 45f4639e.
Tools: read-only checkout of origin/tools/scheme-pipeline-import @ 9ba003a24 (not merged, not copied).
No model API was called. Every overlay was written by hand from the PDF text and page images
(`method: ai_read` in the assemble report only means "overlays applied", not a model call).

## Result

| Stem | Marks | Overlays | Status |
|---|---|---|---|
| 0580_s25_ms_41 | 100 | 37 | complete, 0 doubts |
| 0580_w25_ms_22 | 100 | 43 | complete, 0 doubts |
| 0580_s26_ms_13 | 80 | 42 | complete, 0 doubts |
| 0580_s26_ms_21 | 100 | 43 (ready) | **BLOCKED** (reconcile_failed) |

Assemble: 164 overlays applied, 0 failed, 0 held. Tests (mark-scheme, corpus verify, golden,
coverage, subject codes, reference schemes): 325 passed, 63 skipped.

## Blocked: 0580_s26_ms_21

The scheme repeats the label 25(b) on page 16 for the continuation rows of 25(b). The det parser
makes two leaves with id `25b` (2 marks and 1 mark), so reconcile fails: "Duplicate leaf question
ids in 0580_s26_ms_21: 25b". Overlays cannot delete or merge a leaf, so this cannot be fixed from
the overlay side. Needs either a parser fix (merge a repeated label's continuation rows into one
leaf) or an overlay mode that removes a leaf. The overlay file is ready: its 25b entry is the full
3-mark leaf (selector `{"marks": 2}`); after a parser fix it may need `--accept-changed-base`.
The det-partial output is in `det-partial/0580_s26_ms_21.json` (44 leaves, 101 marks with the
duplicate).

## Structural fixes (s26_ms_13)

- Det leaf `2` had swallowed 3(a) and 3(b): leaf 2 now holds Q2 only (1 mark); a created parent
  `3` (0 marks, parts only) holds created leaves `3a` and `3b`.
- Det leaf `7b` had merged 7(b) and 7(c): `7c` is created under parent `7`.
- leafdiff vs det: meta same; ids differ only by 3a, 3b, 7c (added) and 3 (now a parent).
- s25_ms_41 and w25_ms_22: leafdiff ids same, meta same.

## Fix after first verification (same day)

Partial-credit points that leaned on a lead-in ("3 correct", "one correct answer") now name what
must be correct (s25_41 14b, 14c, 15c; s26_13 13a; s26_21 17a, 22, 26b; w25_22 11a, 21b).
Scan of every point, accept and condition: no text split across lines.

## For the QP-manifest editor (not edited here: shared file)

QPs and the s25/w25 schemes are not in the repo manifest. Fetched from papacambridge:

| File | URL | sha256 | Pages |
|---|---|---|---|
| 0580_s25_qp_41 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0580_s25_qp_41.pdf | 163c879d2a4c9f332adf54f63550416b889dc792a610d4d22784282e35a40430 | 16 |
| 0580_w25_qp_22 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0580_w25_qp_22.pdf | 59f5ac2ddc32276ef2fe809f39d64481462a9b0436538de9839cc21b53a06fd7 | 16 |
| 0580_s25_ms_41 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0580_s25_ms_41.pdf | 1e86cdda6ed9d63f18b2840c5904548677749a6dc7f7278e24473f6d11115c14 | |
| 0580_w25_ms_22 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0580_w25_ms_22.pdf | fc576f3b6f9753a4f8b33ea16666d57e8b25c5b2c2c1144f3f6a0c955cfe1ac2 | |

s26 PDFs (ms_13, ms_21, qp_13, qp_21) came from the manifest's recorded URLs; shas match.
Grade boundaries for s25 and w25 are missing but are not part of this unit.

## Files

- `det-run/` det output for s25_41, w25_22, s26_13; `det-partial/` for s26_21.
- `overlays/` one l8r-overlay-1 file per stem; `builders/build_<stem>.py` regenerate them
  (with `builders/ovhelp.py`); `builders/notes-<stem>.md` per-stem decisions.
- `out/assemble-report.json`. Schemes placed in `corpus/mark-schemes/`.
