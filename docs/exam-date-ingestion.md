# Preparing exam dates

Live ingestion is disabled. The exam calendar currently identifies a date by subject, session, year and variant, without the Cambridge administrative zone. The same variant can have different dates in different zones. Loading any zone would risk overwriting another or showing the wrong date. Dry runs are available for review only.

## Agent procedure

1. Starting from the [Cambridge exam timetables page](https://www.cambridgeinternational.org/exam-administration/cambridge-exams-officers-guide/phase-1-preparation/timetabling-exams/exam-timetables), find all published final timetables for ongoing and upcoming sessions and each administrative zone. Record discovery date, session, zone, official document URL and version; distinguish missing, unpublished and inaccessible documents.
2. For supported syllabuses 0580, 0606 and 0625, transcribe only explicitly published paper variants and dates. Check the document's session, year, zone and all fields against the original. Never infer missing dates, paper numbers or variants. Report uncertainties and conflicts for human review; omit uncertain rows.
3. Keep one JSON list per source document in a reviewable repository file, alongside a coverage report listing every session, zone and subject checked, sources, counts, omissions and reasons. Mark coverage as partial whenever any expected document or row is missing or uncertain. Explicitly record when no source is published; never claim coverage solely because some rows exist.
4. A reviewer compares each row and its provenance with the official document. For unclear extraction, manually correct the JSON from the source, or leave the row out and report the gap. Never substitute an estimate. Repeat review after any correction.
5. Run the validation-only command below for each reviewed source. The URL must be the official document, not a search result. This checks format and conflicts within that file; it cannot establish the document's authenticity, completeness or cross-zone correctness. Review those independently.

```sh
python -m scripts.ingest_exam_dates --from-json path/to/records.json \
  --source https://www.cambridgeinternational.org/Images/official-timetable.pdf --dry-run
```

A record uses the existing calendar payload format, for example the following **illustrative values are not a published timetable and must not be imported**:

```json
[{"subjectCode":"0580","sessionMonth":"may_june","sessionYear":2099,"paperNumber":2,"paperVariant":"21","examDate":"2099-05-01"}]
```

Optional `durationMinutes` and `startsAtLocal` may be included only when explicitly supported by the document. Retain leading zeroes in subject codes and paper variants. Store the zone and document identity in the coverage report and filename: the current row schema does not accept zone.

## Before enabling writes

Add zone to timetable entries, persisted exam dates and their unique key, ingestion conflict detection, and calendar query/API/UI selection. Establish how each student gets an authoritative zone and handle unknown zones without guessing. Migrate existing rows safely, resolve or quarantine rows of unknown zone, and test conflicting zone dates and idempotent re-ingestion. Only then connect reviewed records to the existing service and provide staging/production dispatch. Re-running a corrected file today remains validation-only.
