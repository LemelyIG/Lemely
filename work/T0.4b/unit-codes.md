# T0.4b: Pearson Advanced Level unit codes (confirmed)

Every code below was read off Pearson's own documents on qualifications.pearson.com
(specifications, grade-boundary PDFs and printed question-paper covers), not recalled.
Phase 2 uses this map to name, fetch and key papers. The registry entries are in
`lemely/io/det/profiles.py`; the IAL catalogues are `reference/catalogue/W*.json`.

## Sources

- IAL Mathematics, Further Mathematics and Pure Mathematics specification, first teaching
  September 2018, Issue 3 (April 2019):
  https://qualifications.pearson.com/content/dam/pdf/International%20Advanced%20Level/Mathematics/2018/Specification-and-Sample-Assessment/international-a-level-maths-spec.pdf
- IAL Mathematics specification, first teaching 2013, Issue 3 (November 2015), the legacy units.
- IAL grade-boundary PDFs, January 2017 to October 2024 (which units sat in which series).
- GCE AS/A level Mathematics (8MA0 Issue 3, 9MA0 Issue 4) and Further Mathematics
  (8FM0 Issue 5, 9FM0 Issue 4) specifications, from the "Pearson Edexcel AS and A level
  Mathematics (2017)" pages, and the June 2022 GCE notional component boundaries.
- Covers read: `wma11-01a-que-20250509`, `wma12-01r-que-20240515`, `8fm0-21..28-que-20250517`.

## International Advanced Level, 2018 specification (current)

Every unit is one paper, `/01`, 1 hour 30 minutes, 75 marks, not tiered.

| Unit | Code | Paper ref | Series | First sat | Level |
|---|---|---|---|---|---|
| Pure Mathematics 1 | WMA11 | WMA11/01 | Jan, Jun, Oct | Jan 2019 | AS |
| Pure Mathematics 2 | WMA12 | WMA12/01 | Jan, Jun, Oct | Jun 2019 | AS |
| Pure Mathematics 3 | WMA13 | WMA13/01 | Jan, Jun, Oct | Jan 2020 | A2 |
| Pure Mathematics 4 | WMA14 | WMA14/01 | Jan, Jun, Oct | Jun 2020 | A2 |
| Further Pure Mathematics 1 | WFM01 | WFM01/01 | Jan, Jun | Jun 2019* | AS |
| Further Pure Mathematics 2 | WFM02 | WFM02/01 | Jan, Jun | Jun 2020* | A2 |
| Further Pure Mathematics 3 | WFM03 | WFM03/01 | Jan, Jun | Jun 2020* | A2 |
| Mechanics 1 | WME01 | WME01/01 | Jan, Jun, Oct | Jun 2019* | AS |
| Mechanics 2 | WME02 | WME02/01 | Jan, Jun, Oct | Jun 2020* | A2 |
| Mechanics 3 | WME03 | WME03/01 | Jan, Jun | Jun 2020* | A2 |
| Statistics 1 | WST01 | WST01/01 | Jan, Jun, Oct | Jun 2019* | AS |
| Statistics 2 | WST02 | WST02/01 | Jan, Jun, Oct | Jun 2020* | A2 |
| Statistics 3 | WST03 | WST03/01 | Jan, Jun | Jun 2020* | A2 |
| Decision Mathematics 1 | WDM11 | WDM11/01 | Jan, Jun | Jun 2019 | AS |

\* First sitting under the 2018 specification. The specification says the Further,
Mechanics and Statistics units "have not changed" from the 2013 specification, so these
codes and papers run back continuously into 2016 and earlier: one subject each.

Cash-in codes (not papers, never a subject): IAS XMA01 / XFM01 / XPM01; IAL YMA01 / YFM01 / YPM01.

October 2024 boundaries list WMA11-14, WME01-02 and WST01-02 only, which matches the
October availability above.

### Paper variants Phase 2 must handle

- `/01R`: a second paper for some regions, same series (for example `wma11-01r-que-20240510`,
  `wma12-01r-que-20240515`).
- `/01A`: an alternative paper sat the same day (for example `wma11-01a-que-20250509`,
  whose cover prints "WMA11/01A"; also `wma12-01a`, `wma13-01a` in 2025).
- Proposed encoding (not implemented): `paper_number` 1 with `paper_variant` 1 = `/01`,
  2 = `/01R`, 3 = `/01A`. `get_profile("WMA11/01R")` already reaches the WMA11 profile.

## International Advanced Level, 2013 specification (legacy, last sat November 2020)

| Unit | Code | Paper | Duration, marks | Today |
|---|---|---|---|---|
| Core Mathematics C12 | WMA01 | WMA01/01 | 2h30, 125 | No 1:1 unit: content now in P1 + P2 |
| Core Mathematics C34 | WMA02 | WMA02/01 | 2h30, 125 | No 1:1 unit: content now in P3 + P4 |
| Decision Mathematics 1 | WDM01 | WDM01/01 | 1h30, 75 | Became WDM11 (content updated) |
| F1, F2, F3 | WFM01-03 | /01 | 1h30, 75 | Same code today |
| M1, M2, M3 | WME01-03 | /01 | 1h30, 75 | Same code today |
| S1, S2, S3 | WST01-03 | /01 | 1h30, 75 | Same code today |

WMA01, WMA02 and WDM01 appear in grade boundaries from January 2017 to November 2020 and
not from January 2021. They have registry profiles keyed by their printed codes, so a
legacy paper never maps onto a current unit's code. Their catalogues are not written yet
(question for the owner, below).

## GCE AS and A level (UK), 2017 specifications

June series only. Printed paper references:

| Subject | Code | Papers |
|---|---|---|
| AS Mathematics | 8MA0 | 8MA0/01 Pure (2h, 100); 8MA0/02 Statistics and Mechanics (1h15, 60) |
| A Level Mathematics | 9MA0 | 9MA0/01 Pure 1, 9MA0/02 Pure 2, 9MA0/03 Statistics and Mechanics (each 2h, 100) |
| AS Further Mathematics | 8FM0 | 8FM0/01 Core Pure (1h40, 80); Paper 2 options printed as sections 8FM0/21 FP1, /22 FP2, /23 FS1, /24 FS2, /25 FM1, /26 FM2, /27 D1, /28 D2 (40 marks each, about 50 min) |
| A Level Further Mathematics | 9FM0 | 9FM0/01, 9FM0/02 Core Pure (1h30, 75 each); options 3A FP1, 3B FS1, 3C FM1, 3D D1, 4A FP2, 4B FS2, 4C FM2, 4D D2 (1h30, 75 each), printed "9FM0/3A" |

The AS Further Mathematics Paper 2 is one sitting of 1h40 and 80 marks taken as one of
ten two-option routes (2A FP1+FP2, 2B FP1+FS1, 2C FP1+FM1, 2D FP1+D1, 2E FS1+FM1, 2F FS1+D1,
2G FS1+FS2, 2H FM1+D1, 2J FM1+FM2, 2K D1+D2), but each option is printed as its own paper,
8FM0/21 to 8FM0/28, of 40 marks. No time per option is printed; the catalogue gives each 50
minutes, half the sitting.

Catalogue encoding (PR 2):
- Paper numbers: 8FM0 options keep their printed 21-28; 9FM0 options 3A-3D are 31-34 and
  4A-4D are 41-44 (the paper and its option letter, as CAIE's paper and variant).
- Topic codes stay numeric. Mathematics: Pure keeps the specification's numbers; Statistics
  and Mechanics topic n (printed 1-9 in Paper 3) become 10 + n. Further Mathematics: Core
  Pure keeps its numbers; options take blocks of ten (FP1 1x, FP2 2x, FS1 3x, FS2 4x, FM1
  5x, FM2 6x, D1 7x, D2 8x) and their section names end with the option, "Groups (FP2)".

## Pearson file URL patterns seen

- IAL papers 2023+: `.../International-Advanced-Level/Mathematics/2018/Exam-materials/<code>-01[r|a]-<que|rms|pef>-<YYYYMMDD>.pdf`
- IAL papers before that: `.../International%20Advanced%20Level/Mathematics/2018/Exam-materials/WMA11_01_que_20220112.pdf`
- GCE: `.../A-Level/Mathematics/2017/Exam-materials/8fm0-23-que-20250517.pdf`, `8FM0_27_que_20201009.pdf`
- Grade boundaries: `.../Support/Grade-boundaries/International-A-level/...` and
  `.../Support/Grade-boundaries/A-level/2206-gce-notional-component-grade-boundaries.pdf`

## 4MA1 and 4WM

Both catalogues are present and current: 4MA1 "2016 Issue 2" and 4WM "2024 Issue 2" match
the latest specification issues on Pearson's pages.

## Open questions for the owner

1. Pre-2017 UK GCE modular units (6663 C1 and the rest) for the 2016-2018 window: in scope?
   This is a coverage-policy question, so it is not decided here.
2. Legacy IAL C12 (WMA01) and C34 (WMA02): write their own catalogues from the 2013
   specification, or treat them as out of the launch window?
