# Verification: 0625 2023+ u1 (independent verifier thread, cloud, unsigned)

Branch commit checked: 1650700e (schemes as in 8fdd91a7). All 14 PDFs (7 MS + 7 QP) re-fetched from the URLs in
progress.md; every sha256 matches. Packets from make_packets.py (tools/scheme-pipeline-import @ 9ba003a24) with
--check-all: every leaf compared with the printed page image (QP where a leaf depends on a table or figure). No model
API used. Structure: every scheme sums to 40, attainable == marks for every rule, every leaf has >= 1 point.
scheme_defect_scan.py: 2 hits (S7 w23_51 1b, w23_61 1b), see below. w23_31 not verified (blocked by its author).

| stem | ok | nit | should-fix | blocking | verdict |
|---|---|---|---|---|---|
| 0625_m23_ms_52 | 20 | 1 | 1 | 0 | pass (1 should-fix) |
| 0625_m23_ms_62 | 23 | 0 | 1 | 0 | pass (1 should-fix) |
| 0625_w23_ms_51 | 15 | 0 | 1 | 1 | BLOCKED: 2a_iv |
| 0625_w23_ms_53 | 19 | 4 | 0 | 0 | pass |
| 0625_w23_ms_61 | 20 | 0 | 1 | 1 | BLOCKED: 2a_v |
| 0625_m24_ms_52 | 16 | 6 | 0 | 0 | pass |
| 0625_m24_ms_62 | 19 | 6 | 0 | 0 | pass |
(m23_52, w23_51, w23_61 also carry a "*" line: a sample-mode leaf had a defect; every leaf was checked anyway.)

Blocking: w23_51 2a_iv and w23_61 2a_v. Print: "cm, V, Ω" [1] and "Ω / cm" [1] are the units for the Table 2.1
column headings l / V / R / R/l. The points carry no column labels, so units in the wrong columns still match
("l / cm, V / Ω, R / V" scores the row's mark; should be 0). Fix: name the heading on each unit.

Should-fix:
- m23_52 1b, m23_62 1b: underlined "check equal" and "take average" are words the candidate writes, so they belong in
  underlined_required on p2 (author's C3 kept them in notes only). Marks hold because the text keeps the words.
- w23_51 1b, w23_61 1b: "Additional graph notes" (actual-readings scale: maximum 1) is only in marking_guidance; no
  rule or point condition withholds p3/p4. The grader prompt does include marking_guidance (db/attempt_repo.py), so
  marks hold if it is read; safer to put the condition on p3/p4.
Nits: underlined "and" (both conditions needed) not recorded anywhere in many P5/P6 rows; point text keeps the "and",
no mark changes. m23_52 3a "Iall" lost space.

Author's items: C5 sub/superscripts correct against the images (capital-letter subscripts θR, hO, hI written inline);
C4 "graph:" lead-in repeated on every row; C3 notes fine for examiner conditions ("on graph", "with unit",
"present"), wrong only for the two 1b leaves above; C10 m23_62 2(e) split per control matches the print (2 marks,
examples kept); no "R each additional" penalty leaves in this unit.
