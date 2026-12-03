# Exam Date Ingestion Implementation Plan

> For agentic workers: use executing-plans or subagent-driven-development. Steps use checkboxes.

**Goal:** Load official, agent-prepared exam dates with clear provenance and validation.

**Architecture:** A documented agent procedure produces reviewed source-attributed files. A CLI validates and uses the existing calendar service; a manually dispatched workflow runs it against the chosen environment.

**Tech Stack:** Python, existing exam calendar service, GitHub Actions.

**Spec:** docs/superpowers/specs/2026-11-29-exam-date-ingestion-design.md

## Global Constraints

No fabricated dates; official document source required; cover published ongoing and upcoming sessions and report gaps. No production data writes during implementation. No commits unless requested.

## Review Focus

- Invalid or missing source must reject the run before writes.
- Invalid dates and incomplete records must reject the run before writes.
- Dry run must not open a database connection.
- Repeated import must use existing idempotent service behavior.
- Partial or missing timetable coverage must be reported, not presented as complete.

### Task 1: Prepare and validate timetable records

**Files:** scripts/ingest_exam_dates.py, tests/test_ingest_exam_dates.py; agent procedure in docs.

- [ ] Inspect existing partial script and calendar service, preserving only behavior fitting the approved agent-assisted design.
- [ ] Add tests for invalid data, missing provenance, dry run without DB access, and valid payloads.
- [ ] Implement validation and import, using `parse_timetable_payload` and `ExamCalendarService.ingest(entries, *, source)`.
- [ ] Document agent discovery, source review, coverage reporting and manual corrections.
- [ ] Run focused tests and lint.

### Task 2: Dispatch ingestion

**Files:** .github/workflows/data-ingest.yml, docs/deployment.md.

- [ ] Add an environment-protected, manually dispatched workflow using existing deployment database configuration and verify row counts.
- [ ] Document dry run, staging and production execution and source limitations.
- [ ] Validate workflow syntax and run relevant tests.
