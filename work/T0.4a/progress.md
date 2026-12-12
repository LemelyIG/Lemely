# T0.4a Pearson January plumbing — progress

- Reproduced: a 4MA1 January scheme failed at `loose_schemas.SessionMonth` (no "January") and at the
  console's `MarkSchemePayload` (`Month` had no `january`). Separately the console's mark-scheme
  rules refused every non-caie board, so any Pearson scheme (June too) failed, and the
  mark-schemes automation fails closed on one bad file.
- `SESSION_MONTH_LABELS` already held January on develop; no KeyError there any more.
- Fixed: loose SessionMonth.JANUARY (model-facing JSON schema byte-identical), January only on a
  Pearson code; one shared `Month` with january for boundaries, exam dates, mark schemes and
  corpus files; `board_findings` (caie for 4-digit codes, edexcel for Pearson codes) and
  `january_findings` on mark-scheme rows; `january_findings` on corpus-file rows;
  `PaperChoiceDTO.subjectCode` takes Pearson codes; console `?session=j19` filter.
- Migration 0081: additive, unchanged. Its test pinned the head to 0081 and failed on develop once
  0082 landed; now compares to the script head.
- Not changed: `pearson_scan.py` is not wired into an upload route (student scans, not ingestion);
  `pearson_files.py` needs nothing for ingestion.
- Tests: tests/test_pearson_january_ingestion.py (35) + 31 related files, 1026 passed.
