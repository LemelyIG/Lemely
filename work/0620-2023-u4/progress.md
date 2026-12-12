# 0620 2023+ u4 (m26, s26): progress

Unit P1.0620.MS.2023+.u4 (work-queue.json on ingest/control). 8 MS stems: 5 done, 3 blocked.
Thread: cmsg_01AK4ZcSS8bSsSZxRJUKBQVWCYtg3zsGzZ52C3D4A2BNHr. Branch: ingest/w/0620-m26-s26 (off develop @ 45f4639e).

## How
- PDFs (8 MS + 8 matching QP, not committed): papacambridge upload URLs (xtremepapers 404 for these names). Own fetcher, UA `Lemely-ingest/1.0`, 1.6 s spacing, `%PDF` checked; url + sha256 + bytes in sources.json. Series and component confirmed from the PDF header text.
- Det parser: develop @ 45f4639e (`lemely.io.det`). Every stem failed: refused cells (unmarked_rows, guidance_rule, table_cells) or a ParseError (minted marks, mark total).
- Pipeline tools: read-only worktree of tools/scheme-pipeline-import @ 9ba003a24 (assemble.py, splicelib.py with scratch paths moved to an env var; not committed).
- Refused cells have hand overlays (l8r-overlay-1, create mode) read from the printed MS page (pdftotext -layout plus page image), with the QP checked for labels and marks. Det leaves with text defects are replaced (class det_text_fix, base sha = det leaf). Builders are in builders/ (ovl.py = helpers, fixes_v2.py = the det_text_fix pass).
- Final check: `assemble.py --stems <5 complete stems> --overlays work/0620-2023-u4/overlays` with default `--doubt hold`: 5/5 complete, 58 overlays applied, 0 failed, 0 held by doubt, 0 S-f held back.
- Each complete scheme's leaf marks, in order, equal the QP's printed [n] brackets one for one (leaf count and values).
- `scripts/scheme_defect_scan.py --require-pdf --all-subjects`: 202 leaves, 4 hits, all benign (below).

## Per stem
| stem | refused cells (hand overlays) | det_text_fix | status |
|---|---|---|---|
| 0620_m26_ms_32 | 2c_i, 3b, 4f (table), 5a_iv, 5c_ii | — | **blocked**: 3(d)(iv) removed (see below) |
| 0620_m26_ms_52 | 3 | 1e_i: two OR alternatives were merged into one 1-mark point; now M1 any alternative (1) + M2 any alternative (1) | complete |
| 0620_s26_ms_31 | 2a_iii, 3b_v, 4b_i, 5a, 5c, 6b, 6e | 4a_ii C7H10O3 inline; 5b state lead-ins repeated; 3b_iii, 6c_i "(1)" tag removed | complete |
| 0620_s26_ms_32 | 3b_iii, 4b_i, 5a, 5c, 6b_ii, 6e, 6f_ii, 7d | 4a_ii C5H10O3 inline; 5b lead-ins repeated (doubled "motion: motion:" dropped); 7a_ii, 7a_iii "(1)" tag removed | complete |
| 0620_s26_ms_33 | 4a_iv, 4c, 5a, 5c, 6b, 6e, 8b | 4a_v CnH2n+2 inline; 5b lead-ins; "/" restored in 17 leaves (see below); 6d reversed-products rule; 1(a)(iii) split out of 1a_ii | complete |
| 0620_s26_ms_51 | 3 | — | **blocked**: corrupted printed sub-labels |
| 0620_s26_ms_52 | 3 | — | **blocked**: corrupted printed sub-labels |
| 0620_s26_ms_53 | — | 2b_iv blank marks cell read as 1 (QP [1]); 2c and 2d_i split M1 (1) + M2 (1), QP [2]; 1b "any four correct scores 1" made a rule | complete |

## Blocked
- **0620_m26_ms_32**: MS and QP both say "Due to an issue with this question, the question has been removed from the question paper" for 3(d)(iv). The marks cell is empty, so the det mints 1. QP brackets sum to 79, the paper and MS say 80. The overlay tool can't delete a leaf. Needs a policy call: drop 3(d)(iv) and set max 79, or keep a 0-mark placeholder. All other cells are done (5 overlays apply).
- **0620_s26_ms_51, 0620_s26_ms_52**: this papacambridge copy prints each marking point of Q1 and Q2 under its own fake sub-label (e.g. 1(a), 1(a)(i)...(iv) where the QP has 1(a) [5]). The det builds phantom sub-parts and drops the first point of each part (totals 31/40 and 38/40). Overlays can only replace or create leaves, not restructure parents, so these stay blocked. QP brackets: s26_51 [5,4,1,2,1,2,1,1,1,2,3,1,2,2,2,2,2,6], s26_52 [4,4,2,1,3,1,1,1,2,1,1,2,2,1,3,1,1,1,2,6]. Their Q3 overlays are written and apply. Needs another copy of the PDF or a restructure tool.

## s26_33 has no "/" in its body text
The page images show no slash between alternatives in most of this print (checked page 14 and 18 images; only footers carry "/"). Restored " / " where the det fused alternatives: 3a_i, 3b_i, 3b_iv, 3b_v, 3b_vi, 4a_ii, 4a_iii, 4b_iii, 5b, 6a_i, 6c_ii, 6d, 7a, 7b, 7c, 7d_i, 8a_i, 8c_ii (and 4a_iv, 4c, 5a, 6b in the refused-cell overlays). Wording and order are as printed; only separators added. 7b's ALLOW list has "better crops plants", kept as "better crops / plants" with the printed form noted.

## Judgement calls (for the verifier)
- s26_33 6b: Guidance ALLOW line properties (variable oxidation state..., strong / hard) modelled as extra any-two points p5, p6 so they can be credited; status ok.
- 5c in s26_31/32/33: "all three correct = 2, one correct = 1"; two correct is not printed and scores 1.
- m26_32 4f table: best of (all four rows = 2, two or three rows = 1).
- Graph-line answers (s26_31 3b_v, s26_32 3b_iii) transcribed from words, tolerance kept in notes.
- s26_33 6d: "correct products at wrong electrodes = 1 mark" is a rule: best(neg + pos, reversed) + observation.
- s26_53 2c and 2d_i: printed Marks cell shows 1 against an M1/M2 row; QP [2] and the 40-mark total give 2.
- Drawn answers: none left as text art; s26_32 2c and s26_33 2c (dot-and-cross) are printed as words.

## Defect scan hits (benign)
- S5 label_cluster s26_31 1b_i (C, D), 1b_ii (A, B), s26_33 1a_ii (A): the answers are letters from a table of substances, as printed.
- S1 pua_glyph s26_53 page 6: Wingdings ticks are examiner annotations in 1(b) guidance; they are in the notes as ✓ / ✗ and the partial-credit rule is now explicit.
