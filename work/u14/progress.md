# U14: PR #454 (keep your place)

- Merged origin/develop twice (no force-push). Conflicts resolved:
  - ChangePaperSheet.tsx removed (the PR replaces it with PaperPicker); develop's Pearson January session months ported into PaperPicker (sessionMonthsFor, toSubjectOptions).
  - CheckPaper.tsx keeps the PR layout plus develop's coverage-window refusal ("No, change paper").
  - CorrectPaper.tsx drops ChangePaperSheetHost; picker subjects come from toSubjectOptions.
  - MarkPapers.tsx keeps both import sets.
  - Tests updated to render PaperPicker for the session-month cases.
- Checks on the merged tree: pre-commit --all-files green; web typecheck, lint, check:copy, vitest (12395 passed) green.
- Targeted server tests on lemely_test_u14: test_discard_upload, test_upload_repo_claim, test_marking_detect, test_authz_matrix_complete, test_student_correct_claim.
- No review comments on the PR.
