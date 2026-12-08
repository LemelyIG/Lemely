# Preparing exam dates

Dates differ by Cambridge administrative zone, so every load names its zone and a student sees only the zone of their exam location. Reviewed files live in `exam-dates/<year>-<session>/`: one `zone-<zone>.json` per zone, `sources.json` mapping each zone to its official PDF, and a `README.md` recording coverage.

## Agent procedure

1. Starting from the [Cambridge exam timetables page](https://www.cambridgeinternational.org/exam-administration/cambridge-exams-officers-guide/phase-1-preparation/timetabling-exams/exam-timetables), find all published final timetables for ongoing and upcoming sessions and each administrative zone. Record discovery date, session, zone, official document URL and version; distinguish missing, unpublished and inaccessible documents.
2. For supported syllabuses 0580, 0606 and 0625, transcribe only explicitly published paper variants and dates. Check the document's session, year, zone and all fields against the original. Never infer missing dates, paper numbers or variants. Report uncertainties and conflicts for human review; omit uncertain rows.
3. Keep one JSON list per source document in a reviewable repository file, alongside a coverage report listing every session, zone and subject checked, sources, counts, omissions and reasons. Mark coverage as partial whenever any expected document or row is missing or uncertain. Explicitly record when no source is published; never claim coverage solely because some rows exist.
4. A reviewer compares each row and its provenance with the official document. For unclear extraction, manually correct the JSON from the source, or leave the row out and report the gap. Never substitute an estimate. Repeat review after any correction.
5. Run the dry run below for each reviewed source. The URL must be the official document, not a search result. It checks format and conflicts within that file; it cannot establish the document's authenticity, completeness or cross-zone correctness. Review those independently.

```sh
python -m scripts.ingest_exam_dates --zone 3 --from-json path/to/zone-3.json \
  --source https://www.cambridgeinternational.org/Images/official-timetable.pdf --dry-run
```

A record uses the existing calendar payload format, for example the following **illustrative values are not a published timetable and must not be imported**:

```json
[{"subjectCode":"0580","sessionMonth":"may_june","sessionYear":2099,"paperNumber":2,"paperVariant":"21","examDate":"2099-05-01"}]
```

Optional `durationMinutes` and `startsAtLocal` may be included only when explicitly supported by the document. Retain leading zeroes in subject codes and paper variants. Set `zone` on each row so a file loaded under the wrong zone is rejected.

## Loading

- **Staging:** merging a change under `exam-dates/` to `develop` runs the **Load reference data** workflow, which validates every file and then loads them. The exam-zone migration must already be deployed there.
- **Production:** Actions → **Load reference data** → Run workflow, choose production, tick **Load reviewed exam dates**, then approve the production gate.
- **Correcting a date:** edit the file from the source, review it again and reload. Loading updates existing rows. Removing a row from a file does not delete it from the database.
