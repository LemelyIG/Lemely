# P1.0620.QP progress

Branch: ingest/qp-0620 (off origin/develop 23fea6c1)

## Plan
- In scope: 0620 papers 1-6; Feb/Mar variant 2 only; May/June and Oct/Nov variants 1-3; 2016 -> s26.
- Fetch: PaperScraper (xtremepapers) with Lemely-ingest/1.0 UA, 1 request at a time, 0.5 req/s, into /home/claude/papers/ps.
  Fallback papacambridge (2 s sleep) into /home/claude/papers/papa for w22, m23, m24, m25 and single gaps.
- Manifest: scripts/corpus_pdf_provenance.py --stem (additive, keeps order); fetch_question_papers.py
  rewrites the whole manifest for one mirror, so it is used only for its inspect_pdf checks.

## PaperScraper dry run (xtremepapers index.db)
- 2016-s26 present except: w22, m23, m24, m25 (whole series); s20_33, s21_12; w23/w24/w25 _51; s26 _17/_27 (MS only).
- cambridge source: only s24 variant 1.

## Status
- [ ] downloads
- PaperScraper bug: xtremepapers hrefs now arrive percent-encoded and quote() re-encodes them
  (404 on every file). Patched locally only (quote(unquote(href))); not pushed to PaperScraper.
- papacambridge (2026-12-12): w22 (18), m23/m24/m25 (6 each), s21_12: qp+ms ok.
- Not published anywhere allowed (404 on papacambridge and absent from xtremepapers listing; papacambridge session pages checked):
  - 0620_s20_qp_33 / ms_33: June 2020 session page lists no variant 33.
  - 0620_w23/w24/w25 _51: Oct/Nov pages list only 52 and 53 for paper 5 (ci, qp, ms) from 2023.
  - 0620_s26_qp_17 / qp_27: s26 page lists ms_17 and ms_27 but no qp_17/qp_27.
  - w26: not yet published (0620 index's newest session is 2026 May-June).
- PDFs (not committed): PaperScraper -> /home/claude/papers/ps/CAIE/igcse/chemistry-0620/<year>/<series>/, papacambridge -> /home/claude/papers/papa/ (log _log.json).

## Done (2026-12-12 ~04:45 UTC)
- PaperScraper run: 844/844 done in index.db (status=done for every 0620 qp/ms 2016-s26 it lists), 0 failed.
- corpus_pdf_provenance.py --stem x494 (247 qp + 247 ms) -> manifest + page counts. QP coverage 0620 p1-6 2016-s26: 193 -> 440 of 444, 4 excepted.
- question_paper_pages.json rows sorted into manifest order first (the 0610/0620 rows from #509 were appended out of order and the script refuses to reorder).
- New entries' URLs are papers.xtremepape.rs (or papacambridge for w22, m23-m25, s21_12). xtremepapers QPs differ byte-wise from papacambridge copies but page counts agree on all 193 overlaps; MS bytes identical.
- MS PDFs for later mark-scheme units: /home/claude/papers/ps/CAIE/igcse/chemistry-0620/<yyyy>/<series>/0620_<series>_ms_<pv>.pdf and /home/claude/papers/papa/ (w22, m23, m24, m25, s21_12). Sources map: /home/claude/tools/sources.json. These live only in this thread's container.
