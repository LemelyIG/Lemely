# June 2027 exam dates

Cambridge IGCSE 0580, 0606, 0610, 0620 and 0625, May/June 2027, transcribed
from the seven final timetables listed in `sources.json` (published on the
[Cambridge exam timetables page](https://www.cambridgeinternational.org/exam-administration/cambridge-exams-officers-guide/phase-1-preparation/timetabling-exams/exam-timetables),
read 2026-11-30 for 0580, 0606 and 0625 and 2026-12-12 for 0610 and 0620;
every PDF is still Version 1, November 2026).

## Coverage

| Session | Zones | Rows | State |
|---|---|---|---|
| June 2027 | 1, 2, 3, 4, 5, 6, UK | 168 (24 per zone) | Complete: every 0580, 0606, 0610, 0620 and 0625 paper code in each PDF is here |
| November 2026 | all | 0 | Not loaded: the last supported paper was 4 November (zone 1) or 5 November (other zones) |
| March 2027 | India only | 0 | No final timetable listed on the page above (checked again 2026-12-12) |
| November 2027 | all | 0 | Not published yet: the page above lists no November 2027 timetable (checked 2026-12-12) |

## How it was checked

- Each date's weekday matches the weekday printed in the PDF.
- Two sections of each PDF, the by-syllabus view and the weekly view, were
  extracted separately and agree on date, duration and AM/PM for all 168 rows.
- The 84 rows loaded on 2026-11-30 were re-read from the same PDFs on
  2026-12-12 and still match.
- Clock start times are left out: the timetable prints only AM or PM.

## Loading 0610 and 0620

`exam_dates.subject_code` references `subjects.code`, so the 0610 and 0620
rows load only once those subjects exist in the target database (their
catalogues are imported), and only once `scripts/ingest_exam_dates.py` accepts
the two codes.
