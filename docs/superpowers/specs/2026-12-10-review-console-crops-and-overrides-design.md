# Grading-console review crops and mark overrides

## Intent

Let teachers inspect the scanned answer crop and correct a flagged question from the grading review console. The screenshot currently offers accept/re-run because console papers have no `QuestionResult`; crop lookup rejects console items despite stored scan and source-box data.

## Goals

- Serve a question crop from its authorized `TeacherPaper.storage_path` and `CorrectedQuestion.source_box`.
- Persist teacher mark overrides separately from the original AI report, with actor, timestamp, note, and breakdown.
- Show effective corrected marks and totals in review and grading-console views. Keep original AI marks available as provenance.
- Preserve overrides across regrades; apply only when matching paper/question still exists.
- Keep existing review visibility checks; do not broaden access to `platform_admin`.

## Non-goals

- Creating student `QuestionResult` rows for console uploads.
- Changing attempt-backed review behavior or marking/regrade logic beyond overlaying stored console overrides.
- Changing accept-as-is or dismiss semantics.

## Approaches

1. Write corrected marks into `report_json`: smallest patch, but overwrites AI output and risks losing teacher work during regrade.
2. **Separate per-paper/per-question override records (selected):** small migration and read-path work; preserves AI report, audit trail, and regrade durability.

## Design

- Add an audited console-question override table keyed uniquely by paper and question, storing awarded marks, optional breakdown/note, actor, and timestamp. Enforce mark range against current question maximum in service logic; serialize writes with the paper lock already used for review resolution.
- On review detail and console report reads, overlay a matching override as the effective mark and calculate effective paper totals from question marks. Return original AI mark separately where existing DTOs support it; expose override metadata for review UI.
- On regrade, retain override records. Apply only to questions still present; do not silently transfer marks to a different question. An unmatched record remains stored but has no effect.
- In crop lookup, use the authorized `TeacherPaper` already returned by `_find_any_item`; parse its report, locate the queue question, validate its `SourceBox`, and use the paper’s storage path. Keep absent-item responses collapsed, crop responses `private, no-store`, renderer safeguards, and existing role visibility.
- Render the crop when available. Keep mark-adjust control enabled for console items and show saved override/effective marks; retain existing disabled behavior only when no question data exists.

## Acceptance

- Authorized console review with stored scan and source box returns a crop; missing box/scan stays indistinguishable 404; out-of-scope callers remain denied.
- Teacher override persists with audit fields, appears as effective question mark and paper total, leaves AI report unchanged, and survives regrade for the same question.
- Existing attempt-backed crop/override and console accept/dismiss tests remain valid.

## Open implementation call

Recommended: update the grading-console displayed paper total using the effective per-question marks, while preserving the original AI total for provenance. No additional confirmation needed unless owner prefers otherwise.
