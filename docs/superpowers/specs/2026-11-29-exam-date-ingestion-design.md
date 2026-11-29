# Exam date ingestion

Provide published dates for ongoing and upcoming sessions for supported subjects. An agent finds official timetables and prepares source-attributed records; a human can correct or supply records when extraction is uncertain. Never invent dates.

## Approaches

A scheduled PDF parser could automate routine updates but depends on stable source discovery and document layouts. The chosen agent-assisted approach handles changing timetables and produces reviewable records, with a workflow validating and loading them. Scheduling an agent is future work.

## Design

Document a repeatable agent procedure to locate official timetables, cover published ongoing and upcoming sessions, cite sources and report gaps. Store prepared data as reviewable files in the repository. Validate records and source attribution, support dry runs, and ingest idempotently using the existing exam calendar service. A manually dispatched workflow selects staging or production and reports failures. Do not infer or fabricate missing information. Provide manual correction and re-ingestion instructions. Actual coverage depends on published source documents and must be reported rather than assumed.
