# synthcap parameter sources

Every parameter in `params.toml` names one or more of these keys in `source` and a confidence in `conf`.
The statistics were collected in slice 1 (`~/.cache/lemely-synth/scratch/synthcap/capture-stats.md`, which has
the per-paper file hashes); keys `A1..A20` are that file's table A rows, `S1..S17` are the plan's source key
(`~/.cache/lemely-synth/scratch/synthcap-plan/plan.md` section 2.8).

Confidence: **H** read in the primary paper; **M** primary source but one small study, a thesis or a
summariser; **L** blog, forum or old behaviour (direction only); **G** no published number, a guess.

| Key | What | Confidence of what it gave |
|---|---|---|
| A1 | Phone still resolution (SmartDoc-QA, WhatsApp thesis) | H / M |
| A3 | Statcounter Egypt, Nov 2026 vendor share | H (share), G (per-model output) |
| A4 | JPEG quality of phone files (iPhone thesis, Kee-Johnson-Farid) | M / H |
| A5, A6 | WhatsApp, Telegram, Messenger recompression | M / L |
| A7 | `getUserMedia` default video size (old forum threads) | L |
| A8 | Hand-held tilt (KAIST 2017 Table 5) | H |
| A9 | SmartDoc-QA controlled perspective angles | H |
| A10 | In-plane rotation: KAIST gives only skew up to 3 degrees; measured from SmartDoc 2015 ground truth (section G) | M |
| A11 | Orientation errors (KAIST 2017) | M |
| A12 | Light colour temperature 3000-6500 K (SIDD, SD7K, SmartDoc-QA) | H / M |
| A13 | Sensor noise (Unprocessing fit to the Darmstadt dataset) | H (formula) |
| A14 | Shadow area (SD7K 41% +- 14%, an upper bound) | M |
| A15 | Page fill: nothing in the papers; far framing measured from SmartDoc 2015 ground truth (`capture-stats.md` section G), close framing stays a guess | M (far) / G (close) |
| A16 | Blur strength: nothing published | G |
| A17 | Curl and folds (DocUNet, engineered, an upper bound) | H |
| A18 | Hands, partial pages, clutter: conditions only, no rates | G |
| A19 | Channel mix: nothing published | G |
| S3, S4 | DocUNet and Doc3D deformation (not modelled beyond booklet curl) | G |
| S6 | Augraphy bleed-through defaults (not checked) | G |
| S10 | Lemely's own camera and upload code (`ScannerCamera.tsx`, `_scan_common.py`) | H |
| S17 | The three flatbed anchors, measured (49 pages, Epson Scan 2) | H |
| SD15 | SmartDoc 2015 Challenge 1 ground-truth quadrilaterals (24,889 frames, 150 videos, CC BY 4.0), measured by `measure_smartdoc.py` | M |
| G | A guess | G |

## Vendored code

| Where | Origin | Notes |
|---|---|---|
| `vendor/mall_marks.py` | `scripts/mall_smoke/make_synthetic.py` at `origin/redesign/l06-mall-smoke` 624e370f | option location and mark drawing; header lists changes |
| `vendor/hw/` | `scripts/synth_written/hw/` at `origin/eval/synthetic-written` a0e0a0f8 | handwriting renderer; `PROVENANCE.md` lists file hashes and changes |
| specimens | Cambridge answer-sheet specimens A and B (SHA-256 in `sheets.py`) | not in the repo; read from the scratch cache |
