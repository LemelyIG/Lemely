# 0620 2023+ u1 progress (m23, s23, w23)

Stems: 0620_m23_ms_{32,52}; 0620_s23_ms_{31,32,33,51,53}; 0620_w23_ms_{31,32,33,52,53}.
0620_w23_*_51 is left out (phantom suspect: QP and MS 404 on papacambridge).

How a stem is built: det parse of the printed MS (lemely/io/det at develop, run without
installs through small import shims), then a hand overlay (`overlays/<stem>.json`, written by
`specs/<stem>.py` with `ovl.py`) for every refused cell, read from the printed page text and
page image; assembled with the read-only `tools/scheme_pipeline/assemble.py` from
origin/tools/scheme-pipeline-import @ 9ba003a24 (default `--doubt hold`, no `--release-held`).
Schemes here are NOT verified yet: a separate verifier thread checks them against the page images.

- 04:19Z 0620_m23_ms_32: complete; 7 overlays (4d 4e 6a_iv 6b 7a_ii 7a_iii 7d_ii); 7a_iii printed (1) missing on motion row, 2-mark total gives 1 each
- 04:20Z 0620_m23_ms_52: complete; 1 overlay (Q3 plan, MP6/MP7 as best over the four printed methods)
- 04:20Z 0620_s23_ms_31: complete; 5 overlays (5a 5d 7d 8a 8c_iv)
- 04:22Z 0620_s23_ms_32: complete; 7 overlays (6 refused cells + 7b_i, a drawn ethene formula that det left with no points); 5c prints (1) beside the full order on a 2-mark cell, encoded as 2 per the 'if 2 marks not scored' line
- 04:23Z 0620_s23_ms_33: complete; 10 overlays (9 refused cells + 8b, whose det leaf kept the '1 mark each for two of' lead-in in a point); 5c prints (1) beside the full order on a 2-mark cell, encoded as 2
- 04:23Z 0620_s23_ms_51: complete; 1 overlay (Q3 plan, any 6 of MP1-MP7)
- 04:24Z 0620_s23_ms_53: complete; 2 overlays (Q3 plan, 3 routes x MP1-MP7, best route, max 6; route 3 MP7 kept as printed) + 1g fixed to 2 marks (det read 1; QP prints [2], paper total 40)
- 04:24Z 0620_w23_ms_31: complete; 3 overlays
- 04:24Z 0620_w23_ms_32: complete; 5 overlays
- 04:25Z 0620_w23_ms_33: complete; 7 overlays (6 refused cells + 7f, a drawn ethene formula det left with no points)
- 04:25Z 0620_w23_ms_52: complete; 2 overlays (2i; Q3 plan, 4 routes x MP1-MP7, best route, max 6, underlined words kept)
- 04:25Z 0620_w23_ms_53: complete; 2 overlays (2j HCl or H+ and Cl-; Q3 plan, 5 routes x MP1-MP7, best route, max 6)
- 04:26Z 0620_s23_ms_53: complete; re-assembled: added 1f overlay (det gave three optional 1-mark points on a 2-mark 'any 2 from' cell with no cap; now an explicit capped sum)
