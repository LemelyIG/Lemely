# 0620 2023+ u3 (m25, s25, w25): mark-scheme progress

Method: det parser run on each printed MS; refused cells (and det leaves found wrong) are written by hand from the printed page into
overlays/<stem>.json (l8r-overlay-1) via specs/<stem>.py + ovl.py; tools/scheme_pipeline/assemble.py (read-only, origin/tools/scheme-pipeline-import 9ba003a24)
assembles det + overlays; each scheme must total the paper maximum and every written-answer leaf must have at least one marking point.
A stem whose printed answer is a drawing (no words) is BLOCKED: overlays for its other cells are kept, no scheme is written.
Unverified: a separate verifier thread checks these.

- 04:29Z 0620_m25_ms_32: BLOCKED; 4(b)(ii) (1 mark) is printed only as a drawn displayed formula (H-C-C-Cl with H atoms) with no words; overlays for refused 2a and 8d written
- 04:30Z 0620_s25_ms_31: BLOCKED; 4(c) (1 mark) is printed only as a drawn displayed formula (ethane, H3C-CH3 with all bonds) with no words; overlays for refused 3a_ii and 5a_ii written
- 04:31Z 0620_s25_ms_32: BLOCKED; 4(b)(i) (2 marks) is a drawn displayed formula of ethanol (with 'whole molecule correct = 2 / no covalent bond between O-H = 1'); 4(b)(ii) prints '1 mark for any 2 points' on a 2-mark cell with three points (held as a doubt); overlays for the other 7 refused cells written
- 04:31Z 0620_s25_ms_33: complete; 6 overlays; 3(b)(i) drawn ethanoic acid encoded because the scheme names it in words ('displayed formula of ethanoic acid') with its 2/1 banding
- 04:32Z 0620_s25_ms_52: complete; 1 overlay (Q3 plan, 1 mark each for any 6 of 7; printed '1 mark for any 6 of' read as 1 each); also s25_32 4(b)(ii) overlay changed from doubt to the same reading
- 04:34Z 0620_w25_ms_31: complete; complete 80/80; overlays: 2a, 2c, 7f all-or-nothing tables (no per-row marker); 7a one mark per row; 4h_ii and 5e_i capped (det left any-two/any-three uncapped); 4g_ii displayed ethene kept from det since the scheme gives both marks in words (C2H4 formula; displayed formula showing C=C)
- 04:34Z 0620_w25_ms_32: BLOCKED; 4(h)(i) (2 marks) is a drawn displayed formula (ethanol drawn, marked '2 carbons AND 1 OH group (1); all structure is correct (1)'); the scheme does not name the molecule in words. Rest assembles complete 80/80 with overlays 2a, 2b, 7f (all-or-nothing tables) and 5d_i (cap 3).
- 04:35Z 0620_w25_ms_33: BLOCKED; two drawn answers: 4(h) (2 marks) drawn ethanoic acid marked 'COOH group (1); rest of structure (1)', molecule not named in words; 5(g) (3 marks) drawn dot-and-cross diagram of Li+ and Cl- ions. No overlays written; still to do if unblocked: det refused 2a, 2b, 4e_i, 5c (tables split into 1-mark rows on p7, p8-10) and 6b_iii any 2 from 3 is uncapped.
- 04:35Z 0620_w25_ms_52: complete; complete 40/40; Q3 any 6 from MP1-MP3 plus the better of the two OR approaches (MP4-MP7 each), max 6
- 04:35Z 0620_w25_ms_53: complete; complete 40/40; 1b marks 5 -> 4 (scheme prints 5, question paper [4], M1-M4 only, scheme otherwise totals 41); 2b_i and Q3 capped (det left any-two/any-six uncapped); graph criteria 1b/1d/1e kept from det, printed in words
- 04:41Z 0620_s25_ms_32: complete; unblocked: 4b_i drawn ethanol written as a faithful description, printed marks kept (whole molecule correct = 2 / no covalent bond between O-H = 1)
- 04:41Z 0620_s25_ms_33: complete; re-done: 3e_i formula inline with subscripts
- 04:41Z 0620_w25_ms_31: complete; re-done: 3a_ii, 4a, 4f_i formulas inline with subscripts
- 04:42Z 0620_w25_ms_32: complete; unblocked: 4h_i drawn ethanol described with the printed marks kept; 4a and 7c formulas inline with subscripts
- 04:42Z 0620_w25_ms_33: complete; unblocked: 4h ethanoic acid and 5g dot-and-cross written as faithful descriptions with printed marks kept; 2a/2b/4e_i/5c tables recovered; 4e_ii-4h and 5d-5g plus 7f recreated (det refusals had swallowed them; group nodes 4f/5d/5e added by post/0620_w25_ms_33.py); 6c_i marks 2 -> 1 (question paper [1], Q6 = 11); 6b_iii capped; 4a formula inline
- 06:41Z 0620_m25_ms_32: complete; unblocked: 4b_ii drawn chloroethane written as a faithful description; 4a_ii and 6e formulas inline with subscripts; 2b capped
- 06:41Z 0620_s25_ms_31: complete; unblocked: 4c drawn ethane written as a faithful description; 4e_i formula inline with subscripts; 4d_i capped
- 06:41Z 0620_m25_ms_32: complete; page fix for 2b overlay (p6)
- 06:53Z 0620_s25_ms_52: complete; verifier fixes: 2e/2h formula = 2 restored; 1e lithium carbonate misprint noted
- 06:53Z 0620_w25_ms_53: complete; verifier fix: 2g formula = 2 restored
- 06:53Z 0620_w25_ms_52: complete; verifier fix: 2d formula = 2 restored
- 06:53Z 0620_w25_ms_31: complete; verifier fix: 5h dot-and-cross described
- 06:54Z 0620_w25_ms_32: complete; verifier fix: 5g dot-and-cross described
- 06:54Z 0620_w25_ms_33: complete; verifier fix: 6b_i = 1, 6d = 2 per QP
- 06:54Z 0620_s25_ms_33: complete; verifier fix: 2a split into 2a_i/ii/iii
- 06:54Z 0620_s25_ms_32: complete; verifier fix: 3c 310 alone scores 2
- 11:57Z 0620_w25_ms_52: complete; integrator fixes (PR 538): answer-line / blank labels
- 11:57Z 0620_w25_ms_32: complete; integrator fixes (PR 538): answer-line / blank labels
- 11:57Z 0620_m25_ms_32: complete; integrator fixes (PR 538): answer-line / blank labels
- 11:57Z 0620_s25_ms_33: complete; integrator fixes (PR 538): answer-line / blank labels
