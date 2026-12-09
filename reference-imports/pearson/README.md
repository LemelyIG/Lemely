# Pearson Edexcel International GCSE Mathematics A: boundaries and exam dates

Console import files for 4MA1 (linear) and the modular qualification (subject
`4WM`; its papers print as 4WM1F/01 ...), read from Pearson's own PDFs by
`lemely/reference_admin/sources/pearson_thresholds.py` and `pearson_timetable.py`.
Nothing here is loaded by `scripts/load_exam_dates.sh` (that script is
Cambridge-only), so these live outside `exam-dates/`.

| File | Console dataset | Rows | Loads |
|---|---|---|---|
| `grade-boundaries-4ma1-4wm.json` | Grade boundaries (`component`) | 92 | now |
| `grade-boundaries-4ma1-january.json` | Grade boundaries (`component`) | 40 | once migration 0081 is live |
| `exam-dates-summer-2027.json` | Exam dates | 8 | now (needs the catalogue's 4MA1 and 4WM) |
| `raw-boundaries-9-1.json` | not imported: the numbers Pearson printed, with each PDF's URL and SHA-256 | 132 papers, 19 documents | |

## Grade boundaries

Each row is one paper's notional component boundaries. Pearson prints raw marks
for grades 9 to 1; the files hold them as the existing A* to G scale, rounding up
(owner decision 87):

| Pearson | 9 | 8 | 7 | 6 | 5 | 4 | 3 | 2 | 1 |
|---|---|---|---|---|---|---|---|---|---|
| Lemely | A* | A* | A | B | B | C | D | E | G |

Where two Pearson grades share a letter the letter's threshold is the lower
mark (the mark of grade 8 earns an A*, the mark of grade 5 a B). Nothing maps to
F. Foundation papers print grades 5 to 1 (so B to G), Higher papers 9 to 3 (A* to
D). Paper identity is L9a's (`lemely/db/pearson_paper.py`): `paperNumber` is the
real paper (1 or 2, or the modular unit's number) and `paperVariant` carries tier
and regional R paper: 1 Foundation, 2 Higher, 3 Foundation R, 4 Higher R.

### What Pearson publishes for the modular units (4WM1F ... 4WM2HR)

Per unit, Pearson prints **both raw and UMS boundaries** (raw out of 100, UMS out
of 120), in the modular document, for **June 2025, November 2025 and June 2026**.
Only raw rows are read (they are what a marked paper is graded against), so the
units have grade rows: 20 of them. The overall qualification (the cash-in,
`4XMAF` / `4XMAH`) is **UMS only** (out of 240) and has no row; it is not a paper
a student sits. No unit is UMS-only in any document read. The June 2024 and
November 2024 modular documents print no Mathematics A units at all, and
no earlier modular document exists, so for those sessions there is nothing, not
a UMS-only table. If a unit ever has only a UMS line, `plan_document(...).ums_only`
lists it and it yields no row.

### Coverage

| Series | 4MA1 | 4WM units |
|---|---|---|
| June 2019, June 2022, June 2023, June 2024, June 2025, June 2026 | 8 papers each | June 2025, June 2026: 8 units each |
| November 2020 | 8 papers | none printed |
| November 2021, 2023, 2024, 2025 | 4 papers each (no R in November) | November 2025: 4 units |
| January 2019, 2020, 2021, 2022, 2023 | 8 papers each, in the January file | none printed |

Pearson's index lists no boundary document for November 2019, June 2020, June
2021 or November 2022, so those sessions have no rows. The legacy 4MA0 papers
(A*-G natively, in the 2019 "legacy" documents) are not read.

### January series

Pearson sat 4MA1 in January up to January 2023. Those 40 rows are in their own
file because `SessionMonth.january` arrives with migration 0081 (L9a's PR #458).
The console rules accept `january` for Edexcel rows only (see below). Until 0081
is live on an environment, import the main file only.

## Exam dates

Summer 2027, main papers (4MA1 1F, 1H, 2F, 2H and the matching 4WM units), zone
3, from the final timetable. Pearson prints Morning or Afternoon; the clock times
are Egypt's local start times from Pearson's start-times document (May/June:
11:00 and 15:30, i.e. UK 9:00 and 13:30 plus the printed two-hour offset). The
zone stays "3": the student calendar looks up a student's Cambridge zone, and
Egypt is zone 3. Bahrain, Kuwait, Qatar and Saudi Arabia are in it too and, in
May/June, Pearson's table gives them the same times as Egypt, so the summer rows
fit the whole zone. **In November it does not** (they start at 12:00 and 16:30),
so a November row in zone 3 would carry Egypt's times only.

Not in the file, on purpose:

- The R-paper timetable (Summer 2027): R papers are sat in listed countries
  (Australia, UAE, Oman, Pakistan, ...), not Egypt, and the zone model has no
  country list to attach them to.
- November 2026 (final): already sat on 2026-12-08.
- November 2027 (provisional): may still move; load it when it is final.

## Console rules that changed for these files

Four small, board-aware changes in existing admin files (Cambridge behaviour
pinned by `tests/test_pearson_reference_rules.py`):

- `datasets/boundaries.py`: a component threshold may carry A* when the board is
  Edexcel (Cambridge's component tables have no A*); `january` is a valid month
  for boundaries and exam dates, and refused for any other board or non-Pearson
  subject. The shared `Month` type, used by mark schemes and corpus files, is
  unchanged.
- `datasets/exam_dates.py`: a Pearson subject (`4MA1`, `4WM`) takes a source on
  `qualifications.pearson.com` and only that; every other subject keeps the
  Cambridge rule and its message.
- `anomalies/rules.py`: `january` joins the history order (first in the year).
  Without it a January row never had history and was not history for the June row
  after it.
- `sources/timetable.py`: `january` has a session window (a lookup cannot raise
  `KeyError`).

Still open: the coverage grid (`coverage.py`) has no January column, so Pearson
January sessions are not shown there (adding one changes the Cambridge grid); and
the mark-scheme dataset takes `Month`, so a January Pearson mark scheme cannot be
imported until it learns `january` and `SESSION_MONTH_LABELS` has a label for it.

## How these were made and checked

Words (with positions) and text lines were taken with `pdfplumber`:

```python
with pdfplumber.open(io.BytesIO(data)) as pdf:
    words = [Word(n, w["x0"], w["x1"], w["top"], w["text"])
             for n, page in enumerate(pdf.pages) for w in page.extract_words()]
    lines = [t for page in pdf.pages for t in (page.extract_text() or "").split("\n")]
```

- Boundaries: each mark is placed by its x position under the header's grade
  columns; a row is read only if its grades are exactly its tier's, the U column
  is 0, the row's tier word and label agree, and marks rise with the grade. One
  bad row refuses the whole document. Each document's title must name the session
  it was fetched for. Every one of the 132 raw rows (19 documents, 2019 to 2026)
  was also compared with an independent `pdftotext -layout` reading of the same
  PDF: the same marks in the same order, no exception.
- Exam dates: the week view and the subject view must agree on date, slot and
  duration for every paper, each weekday must match its date in the title's
  year, and the date must lie in the series' window.
- `tests/test_pearson_thresholds.py` and `tests/test_pearson_timetable.py`
  recompute the import files from the raw file and run every row through the
  console's own row rules (no finding at all).
