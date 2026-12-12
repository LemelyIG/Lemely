# 0625 2023+ u1 (m23, w23, m24): progress

Worker branch `ingest/w/0625-m23-w23-m24`, off `origin/develop` @ 45f4639e. No PR here: a verifier and the integrator take it from this branch.
Unverified by an independent reader yet. Unsigned (cloud thread).

## How the schemes were made

- PDFs from papacambridge (PaperScraper is not reachable from this session), UA `Lemely-ingest/1.0`, 1.7 s between requests, `%PDF` checked. PDFs are not committed.
- Deterministic parse: `DeterministicMarkSchemeParser` from develop @ 82b808d7 (no AI read, no model call, no `--use-llm`).
- Every parsed scheme was read against the printed page images and `pdftotext -layout`; fixes are hand overlays (`l8r-overlay-1`) in `overlays/`, built by `build_overlays.py`.
- Assembled with `tools/scheme_pipeline/assemble.py` from a read-only checkout of `tools/scheme-pipeline-import` @ 9ba003a2 (`--det-run`, `--pdf-dir`, `--overlays` pointed at this unit). 7 complete, 0 blocked, 66 overlays applied, 0 failed, 0 held. `leafdiff.py` against the same stems assembled with `--no-overlays`: leaf ids and metadata unchanged, the changed leaves are exactly the overlay entries.
- Every scheme: leaf marks sum to 40 (the paper maximum), point ids unique per leaf, no multi-mark single point left.

Overlay classes: C5 lost subscript/superscript restored (d₁, θA, V₂, cm³ ...), C4 printed lead-in (`graph:`) repeated on every row, C3 underlined/bold phrases recorded in `notes` (not as `underlined_required`, because they are conditions for the examiner, not words a candidate writes), C10 `0625_m23_ms_62` 2(e) `two suitable controls e.g.:` (one 2-mark point) split into one mark per control. `0625_w23_ms_51` / `_61` 1(b): the printed ‘Additional graph notes’ (max 1 when the scale is the actual readings) added as `marking_guidance`.

## Stems

| stem | status | leaves | overlays | note |
|---|---|---|---|---|
| 0625_m23_ms_52 | done | 22 | 11 |  |
| 0625_m23_ms_62 | done | 24 | 15 | 2(e) split per control |
| 0625_w23_ms_51 | done | 17 | 4 | graph notes |
| 0625_w23_ms_53 | done | 23 | 11 |  |
| 0625_w23_ms_61 | done | 22 | 3 | graph notes |
| 0625_m24_ms_52 | done | 22 | 11 |  |
| 0625_m24_ms_62 | done | 25 | 11 |  |
| 0625_w23_ms_31 | **blocked** | — | — | printed scheme totals 79, paper is 80: 7(c) has two B1 rows (real, inverted) but the question paper awards [3] for three characteristics. Needs a corrected official scheme; nothing invented. |

## Source PDFs (for the integrator: manifests are not edited here)

| stem | sha256 | pages | url |
|---|---|---|---|
| 0625_m23_ms_52 | 3ee632d34892a52d3672fa1143805c5274b1f57f59b145abc2ec1c08ac994026 | 8 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0625_m23_ms_52.pdf |
| 0625_m23_ms_62 | 185e2876e62a339c6586f7e542eba08320e2dbf67a67a9dca0e8689a4f24bc5a | 8 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0625_m23_ms_62.pdf |
| 0625_m24_ms_52 | 7b670131619b5538de56614bb981c4906eb649dada39e5731c098530f86d3ffb | 8 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0625_m24_ms_52.pdf |
| 0625_m24_ms_62 | 77d4abb76159051cd842ddaa5ebfc4bacd2d7bf9af188d3381fc085d367a1fa1 | 8 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0625_m24_ms_62.pdf |
| 0625_w23_ms_31 | 61699aac6f56c5626fa049c3eafd146e1c69bf55b6359081011819b1c587bd45 | 13 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0625_w23_ms_31.pdf |
| 0625_w23_ms_51 | a90fbf7ce3da58d9c716d4c3fb42dedbe42246aebb69d064c0d16e609b2ea8f2 | 8 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0625_w23_ms_51.pdf |
| 0625_w23_ms_53 | 96573284b419153db01f3194e6b659c06ec704fa0007091be1b8b57e4ddc2bfb | 8 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0625_w23_ms_53.pdf |
| 0625_w23_ms_61 | 3fedf7798fced0b4233d3f59a5a68e1945865f3ffb5a3fcd740cfa633a1e88da | 8 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0625_w23_ms_61.pdf |
| 0625_m23_qp_52 | 552f0aa350a4b6b4d4fe68fad0a8a2c86fef9114f4d66f5854e081e30cb8ebad | 16 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0625_m23_qp_52.pdf |
| 0625_m23_qp_62 | f1f4bd65ad380a2c78e1eca2145778b6b020c1954d0325391f9cc2a822c443cd | 16 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0625_m23_qp_62.pdf |
| 0625_m24_qp_52 | 216c1233cc347ed4d34278b967d6e8874db5485f4841e70f7bfb088565df7786 | 12 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0625_m24_qp_52.pdf |
| 0625_m24_qp_62 | 0280e54afe868e145df6b429c8476687b88eaa4f58d04718a093bc08a1ce0942 | 16 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0625_m24_qp_62.pdf |
| 0625_w23_qp_31 | c0d1b6d041478a3d7ce6b7e0c4420bc45e819f01ab44b71b400c8c8c5f9c4f77 | 16 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0625_w23_qp_31.pdf |
| 0625_w23_qp_51 | 957753b358f6d418a480a4515087c0dcf26dfc2d6ec8358d8f6ffda61a8bcbe1 | 12 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0625_w23_qp_51.pdf |
| 0625_w23_qp_53 | 0fbf807097dc7d875995fbdcd0fb4d8c505a116dc37fa8859b726af22dc87541 | 12 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0625_w23_qp_53.pdf |
| 0625_w23_qp_61 | ff31ff18ea9d157bcd51bc5394315983b8d14c6b42b2b7f8f82af84d06842d54 | 12 | https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0625_w23_qp_61.pdf |

QPs: all 8 fetched and checked (`%PDF`); the QP manifest entries are for the QP-manifest editor. `0625_w23_qp_31` totals 80 (11 questions).

## Erratum check for 0625_w23_ms_31 (12 Dec 2026)

- papacambridge has no `0625_w23_ms_31_erratum.pdf` (404).
- The xtremepapers copy of the scheme was re-rendered in Dec 2025 (other sha256), but its text matches the papacambridge copy apart from the dotted answer lines; 7(c) still prints only "(image is) real" B1 and "inverted" B1.
- The November 2023 Principal Examiner Report (0625_w23_er.pdf, Paper 31 Question 7(c)) says stronger candidates "gave three correct characteristics of the image", which confirms that a third mark exists, but it does not print it.
- Result: no public correction. The stem stays blocked for the owner to decide.

## Verifier fixes (verdicts b009a715 + defect scan, 12 Dec 2026)

Applied with `fixes_u1.py` (uses `fixlib.py`) on top of the existing overlays; every changed leaf re-validated (rule
attainable == marks, entry tests), assemble: 7/7 complete, 0 failed, 0 held; scheme_defect_scan 0 hits. Only these
leaves changed:

- Blocking, w23_51 2a_iv and w23_61 2a_v (C13): units tied to their column headings, "l / cm, V / V, R / Ω" and
  "R/l / Ω / cm", with the printed ‘cm, V, Ω’ / ‘Ω / cm’ in notes.
- Defect scan (2), same kind: m24_52 2a_iii, m24_62 2c_ii (units for V /, I /, R /), m24_62 2c_i (R values tied to
  Circuit A, B, C rows). m24_62 2d_i left as is (low risk: one value list read in printed order).
- Should-fix, w23_51 1b and w23_61 1b (C4): the printed graph note (actual readings at equal intervals → maximum 1) is
  now a condition on p2–p4.
- Should-fix, m23_52 1b and m23_62 1b: NOT moved to underlined_required. The underlined phrases sit inside two
  alternative examples after "e.g." in one point; underlined_required needs every listed word, so a candidate giving
  either correct example would fail. Kept in notes (the same rule as for any underline inside one of several
  alternatives).
- Defect scan (1) penalty leaves: 0. (4) M/A dependency: 0 in this unit.
- w23_31 stays blocked for the owner (unchanged).
