# Pearson Edexcel International GCSE Mathematics A: boundaries and exam dates

Console import files for 4MA1 (linear) and the 4WM units (modular), read from
Pearson's own PDFs by `lemely/reference_admin/sources/pearson_thresholds.py` and
`pearson_timetable.py`. Nothing here is loaded by `scripts/load_exam_dates.sh`
(that script is Cambridge-only), so these live outside `exam-dates/`.

| File | Console dataset | Rows |
|---|---|---|
| `grade-boundaries-4ma1-4wm.json` | Grade boundaries (`component`) | 92 |
| `exam-dates-summer-2027.json` | Exam dates | 8 |
| `raw-boundaries-9-1.json` | not imported: the numbers Pearson printed, with each PDF's URL and SHA-256 | 132 papers, 19 documents |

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
D). `paperNumber` is the real paper (1 or 2). `paperVariant` is an int
column, so tier and R paper are encoded in it: 1 Foundation, 2 Higher,
3 Foundation R, 4 Higher R (so 1FR is `p13`, 2H is `p22`). The 4WM units use
subject code `4WM` with the unit number as the paper number. **Both conventions
are this lane's choice, to be replaced by L9a's and L9f's if they differ.**

### Coverage

| Series | 4MA1 | 4WM units |
|---|---|---|
| June 2019, June 2022, June 2023, June 2024, June 2025, June 2026 | 8 papers each | June 2025, June 2026: 8 units each |
| November 2020 | 8 papers | none printed |
| November 2021, 2023, 2024, 2025 | 4 papers each (no R in November) | November 2025: 4 units |

Pearson's index lists no boundary document for November 2019, June 2020, June
2021 or November 2022, so those sessions have no rows. The modular documents of June
and November 2024 print no Mathematics A units. Pearson's modular tables carry
raw boundaries per unit as well as UMS; only raw rows are used. The cash-in
(`4XMAF`, `4XMAH`) is UMS only and has no row. If a unit ever has only a UMS
line, `plan_document(...).ums_only` lists it and it yields no row (none does
today). The legacy 4MA0 papers (A*-G natively, in the 2019 "legacy" documents) are not read.

### Held back: January series

Pearson sat 4MA1 in January up to January 2023. `SessionMonth` has no January
until migration 0081, so those 40 rows (January 2019, 2020, 2021, 2022, 2023, 8
papers each) are read, checked and kept in `raw-boundaries-9-1.json`, but are
not in the import file. TODO(0081): in `pearson_thresholds.py` set
`JANUARY_IMPORTABLE = True` and regenerate; that also needs `Month` in
`datasets/boundaries.py` and `_SESSION_CODE_BY_MONTH` / `_MONTH_ORDER` in
`io/grade_boundaries.py` to know `january` (the latter raises `KeyError` on a
January row today).

### What the console says today

A preview of these files against current `develop` reports:

- 46 errors, "a component threshold has no A*": every Higher row. The rule is
  Cambridge's (a Cambridge component has no A*); a Pearson Higher paper
  legitimately reaches A*, so the rule must become board-aware.
- Nothing else.

## Exam dates

Summer 2027, main papers (4MA1 1F, 1H, 2F, 2H and the matching 4WM units), zone
3, from the final timetable. Pearson prints Morning or Afternoon; the clock times
are Egypt's local start times from Pearson's start-times document (May/June:
11:00 and 15:30, i.e. UK 9:00 and 13:30 plus the printed two-hour offset).
Zone 3 also holds Saudi Arabia, Qatar, Kuwait and Bahrain; in May/June Pearson's
table gives them the same times as Egypt, so the summer rows fit the whole zone.
**In November it does not** (they start at 12:00 and 16:30), so a November row
in zone 3 would carry Egypt's times only.

Not in the file, on purpose:

- The R-paper timetable (Summer 2027): R papers are sat in listed countries
  (Australia, UAE, Oman, Pakistan, ...), not Egypt, and the zone model has no
  country list to attach them to.
- November 2026 (final): already sat on 2026-12-08.
- November 2027 (provisional): may still move; load it when it is final.

What the console says today: each row fails "the source must be an https URL on
cambridgeinternational.org", and "subject 4MA1 / 4WM does not exist" until the
catalogue has them (L9f). Every other exam-date rule passes.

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
  is 0, and marks rise with the grade. One bad row refuses the whole document.
  Each document's title must name the session it was fetched for. Every one of
  the 132 raw rows (19 documents, 2019 to 2026) was
  also compared with an independent `pdftotext -layout` reading of the same
  PDF: the same marks in the same order, no exception.
- Exam dates: the week view and the subject view must agree on date, slot and
  duration for every paper, each weekday must match its date in the title's
  year, and the date must lie in the series' window.
- `tests/test_pearson_thresholds.py` and `tests/test_pearson_timetable.py`
  recompute the import file from the raw file and run every row through the
  console's own row models.
