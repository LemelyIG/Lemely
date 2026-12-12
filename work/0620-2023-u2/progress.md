# 0620 2023+ u2 (m24, s24, w24): progress

Unit P1.0620.MS.2023+.u2 (work-queue.json @ ingest/control 7ceb19cf). 13 MS stems, all done, 0 blocked.
Thread: cmsg_01AK4ZcSS8bSsSZxRJUKBQVWCYtg3zsGzZ52C3D4A2BNHr. Branch: ingest/w/0620-m24-s24-w24 (off develop @ 2a4618a3).

## How
- PDFs (13 MS + 13 matching QP, not committed): papacambridge upload URLs (xtremepapers 404 for these names). Own fetcher, UA `Lemely-ingest/1.0`, 1.6 s spacing, `%PDF` checked; url + sha256 + bytes in sources.json. Series/component confirmed from the PDF header text. PaperScraper itself was not run (its UA and request rate don't meet the run rules); index.db not used.
- Det parser: develop @ 2a4618a3 (`lemely.io.det`). Every stem refused 1-8 cells (41 cells, all `unmarked_rows`).
- Pipeline tools: read-only worktree of tools/scheme-pipeline-import @ 9ba003a24 (assemble.py, splicelib.py with scratch paths moved to an env var; not committed).
- Each refused cell has a hand overlay (l8r-overlay-1, create mode) read from the printed MS page (pdftotext -layout + page image), with the QP checked where the label or marks were unclear. Builders that generate the overlays are in builders/ (ovl.py = helpers).
- Final check: `assemble.py --stems @stems --overlays work/0620-2023-u2/overlays` with default `--doubt hold`: 13/13 complete, 49 overlays applied, 0 failed, 0 held by doubt, 0 S-f held back. `scripts/scheme_defect_scan.py --require-pdf`: 510 leaves, 2 hits, both benign (below).

## Per stem
| stem | refused cells (hand overlays) | extra fixes | status |
|---|---|---|---|
| 0620_m24_ms_32 | 2e_iii, 3a_ii, 5d | 6e_vi replaced: det leaf had no answer point (answer is the glyph ⇌) | complete |
| 0620_m24_ms_52 | 2a, 3 | — | complete |
| 0620_s24_ms_31 | 6f, 7a, 7c | — | complete |
| 0620_s24_ms_32 | 4a_ii, 4b_ii, 5d, 6f, 7a, 7f, 8c_i | — | complete |
| 0620_s24_ms_33 | 5d, 6d, 7a, 7d | printed duplicate label: second "2b" (H2 + 2 NaH) renamed 2f per QP | complete |
| 0620_s24_ms_51 | 3 | — | complete |
| 0620_s24_ms_52 | 3 | printed duplicate label: second "1f" (titre ÷ 2.5) renamed 1g per QP | complete |
| 0620_s24_ms_53 | 2g | 1f replaced: det gave 1 mark with run-together points; print is 2 marks, three alternative methods (best of) | complete |
| 0620_w24_ms_31 | 1b, 3a, 3d_i, 4b_ii, 4c_ii, 6a, 6e, 7a_iv | printed duplicate label: second "2d_i" renamed 2d_ii per QP | complete |
| 0620_w24_ms_32 | 3e, 4b, 4e_i, 6a, 6d | printed duplicate label: second "3d_i" renamed 3d_ii per QP | complete |
| 0620_w24_ms_33 | 4b, 4d_i, 6d, 7a_iii | — | complete |
| 0620_w24_ms_52 | 3 | 1b replaced: det merged M1-M4 into one 4-mark point; split M1 (1), M2+M3 (2), M4 (1) | complete |
| 0620_w24_ms_53 | 1g | 1b replaced: same M1-M4 split as w24_52 | complete |

## Judgement calls (for the verifier)
- w24_31 3d_i and w24_32 3e: the underline sits inside one "/" alternative, so underlined_required was left off those words (kept "cool" / "heat" as printed requirements).
- w24_53 1g (errors + improvements): two capped sums of 2, each improvement required_with its error, following the 0610_m26_ms_62 1a_vi "mark in pairs" precedent.
- P5 planning questions (m24_52 3, s24_51 3, s24_52 3, w24_52 3): marking points as printed with the printed cap; alternative method routes as best-of where the print gives separate routes.
- Remaining 2-mark single points are printed as one 2-mark answer with no partial credit in the print.
- Defect scan S6 stray_start on det leaves s24_51 1a and w24_53 1a: the points hold a line-wrap newline ("calculated\ncorrectly", "supervisor's\nresult") inside a complete, correct point. Text and marks match the print; left as is.
