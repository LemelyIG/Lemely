# 0620 2019–22 u1 (m19, s19, w19): mark-scheme progress

Method: det parser (scripts/scheme_pipeline/run_det.py) on each printed MS; refused cells, minted-mark leaves and det leaves found
defective are written by hand from the printed page into overlays/<stem>.json (l8r-overlay-1) via specs/<stem>.py + ovl.py;
scripts/scheme_pipeline/assemble.py (--window-from 2016 --release-held) assembles det + overlays. Every scheme totals the paper
maximum; leafdiff --multi-mark and scripts/scheme_defect_scan.py (--require-pdf) report 0 hits on all 13.
Defect rules applied from the start: penalty zero points, labelled ordered blanks, ladders as printed, M/A and working as routes,
must-match pairs scored together; no condition added that the print lacks. Unverified: a verifier thread checks these.

- 0620_m19_ms_32: complete 80/80; 14 overlays (refused 2c 2d 2e 3b 4d 5a 6c 7d; labels 2b 3c_ii 4b_iv 4c 7c; 3a_i underlined 'ide')
- 0620_s19_ms_31: complete 80/80; 7 overlays (refused 6c 8d; 5a_ii drawn ethene described; labels 2b 4a 4d_i 4e)
- 0620_s19_ms_32: complete 80/80; 11 overlays (refused 2a_i 5c_i 6b 8c; 5a drawn ethane described; labels 2d 4a 4d_i 4e 5f_ii 6d)
- 0620_s19_ms_33: complete 80/80; 9 overlays (refused 2c_i 4d, (1) printed on first row only; 6c 8b; 5d_iii drawn ethanol; 3a_iii split; labels 3b_ii 4a 7c)
- 0620_s19_ms_51: complete 40/40; 1e and Q3 marks minted by det, rewritten
- 0620_s19_ms_52: complete 40/40; Q3 table plan; 2i formula = 3 as best(); labels 1d 1f
- 0620_s19_ms_53: complete 40/40; Q3 plan, best of the two printed methods
- 0620_w19_ms_31: complete 80/80; 13 overlays (refused 2b_iii 2e 4d 6a_ii 6c 7b 7c; labels; 4c_iii AND pair)
- 0620_w19_ms_32: complete 80/80; 13 overlays (refused 2e 4c 5d 6a_ii 7c 7d_i; 6a_i added, part number misprinted '6(a)(i)i'; 7d_ii 'stronger' line shares the corrosion mark as laid out, doubt)
- 0620_w19_ms_33: complete 80/80; 16 overlays (refused 2a_iii 2c_i 2c_ii 4c 6a 6b 6c 7c; 5b_iv answer route; labels)
- 0620_w19_ms_51: complete 40/40; Q3 minted plan; 1g one method's MP1-MP3 best of six methods; labels
- 0620_w19_ms_52: complete 40/40; 1f source-of-error / improvement lines; Q3 minted plan
- 0620_w19_ms_53: complete 40/40; same paper as w19_51 (text identical apart from the code)
