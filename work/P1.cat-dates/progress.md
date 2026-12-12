# P1.cat-dates progress (0610, 0620, 0625 catalogues; 2027 exam dates)

Updated 2026-12-12 ~04:50 UTC by the P1 catalogues and 2027 dates thread.

| Unit | State | PR |
|---|---|---|
| P1.0610.CAT | Done before this run: reference/catalogue/0610.json already matches the 2026-2028 syllabus v3 (Aug 2026), active:false | none needed |
| P1.0620.CAT | Merged: reference/catalogue/0620.json from 2026-2028 v2 (Aug 2026), active:false | #515 |
| P1.0625.CAT | Merged: reference/catalogue/0625.json moved to 2026-2028 v2 (Dec 2025); keeps active:true and seeded P5/P6 practical:true (live subject) | #516 |
| P1.*.DATES (0580, 0610, 0620, 0625) | June 2027: 0580/0625 already on develop; 0610/0620 rows (84) merged after T0.3d (#518) | #517 (d3672d2e) |
| March 2027 (India) / November 2027 | Not published on the Cambridge exam timetables page as of 2026-12-12 | recorded in exam-dates/2027-may-june/README.md |

Review: independent reviewer passed #515 and #516; #517 held only for the loader codes; merged once #518 landed (develop merged in, 103 targeted tests and whole-tree pre-commit green).
Open notes for the owner: 0625 P6 is practical:true while 0610/0620 P6 is false (seeded behaviour kept).
