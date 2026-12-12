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

## Second pass (after the first verification heads-up)
Checked all 13 schemes for (1) formulas whose subscripts pdftotext put on a second line and (2) table rows that lost a lead-in printed on the first row or in the QP's answer lines. 16 det leaves replaced (builders/fixes_v2.py, class det_text_fix, base sha = det leaf):
- split subscripts, now inline: m24_32 4a_i CnH2n; s24_33 8a_iii CnH2n+2; w24_31 4a_iii C5H10, 4b_i CnH2n+1OH; w24_32 4d_ii CnH2n; w24_33 4c_ii CnH2n+1OH.
- displayed formulae kept as text art, now faithful descriptions (named molecule, every bond): m24_32 2e_i ethanoic acid; s24_32 4a_i ethene; w24_33 4d_ii ethanol.
- lead-ins repeated on every row: s24_31 2c (dropwise / excess sodium hydroxide); w24_33 3d (substance / reason for it), 5d (name of compound / colour after water is added); w24_31, w24_32, w24_33 8a_i (Table 8.1 concentrations now tied to their times).
- w24_32 7b_ii: the whole ionic equation had run into the OH⁻ point; now OH⁻ (1) and H2O (1).
Re-assembled: 13/13 complete, 65 overlays applied, 0 failed, 0 held. Only those 16 leaves changed. P5 test rows such as "M2 remains" are left as printed (the lead-in is the question's own "in excess").

## Third pass (verifier verdicts 17536df6 + 8c224cfe, fixed by another thread while the author is paused)
Blocking findings fixed (builders/fixes_v3.py, edits in the w24_31/w24_32 builders, post/0620_s24_ms_32.py); 5 stems re-assembled, each complete, schema-valid, leaf totals = paper max:
- s24_32 Q6: '6(e)(ii)' row moved to 6d_ii (QP 6(d)(ii) [1]) and '6(f)' leaf renamed 6e (QP 6(e) [3]); empty group 6e removed; misprint noted on both leaves. Done after assembly by post/0620_s24_ms_32.py (a replace overlay cannot change a leaf's parent).
- s24_52 2g: damp red / damp blue litmus paper labels restored on the two points.
- s24_52 2f and 2j: best(M1 + M2, formula worth 2): BaCO₃ and NH₄Cl alone now score 2.
- w24_31 3d_i: '(only) pure water melts / freezes at 0 °C' split out with underlined_required ['pure']; 'impure water melts / freezes at a lower melting point than 0 °C' with ['lower']; the unmarked '/' alternatives (sharp melting point / if not 0 °C then impure; melts over a range) are separate points in the same best(); note rewritten.
- w24_32 3e: same for '(only) pure water boils at 100 °C' with ['pure']; note no longer mentions 'lower' (not printed here).
- w24_33 1a_i split into 1a_i Zn [1] and 1a_ii Ca [1] (printed label '1a(ii)'), per QP.
Should-fix items in SUMMARY.md not touched.

## Integrator fixes (draft PR 538 hold), 2026-12-12
builders/fixes_v3.py FIX3 additions; 4 stems re-assembled (s24_32 post script re-run, 6d_ii/6e intact), leafdiff shows only these leaves changed, defect scan adds no hits:
- s24_31 8b_i: temperature / pressure lines labelled.
- m24_32 4f_i: equation blanks labelled (reactant blank after C₂H₄ +, product blank after →).
- from / to colour change: s24_31 3d_iii (pink / red → yellow), s24_32 3d_iii (blue → colourless), s24_33 3b_iii (blue → red / pink).
