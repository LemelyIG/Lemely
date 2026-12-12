# U13: PR #491 (fix/ai-read-v5)

- Merged origin/develop (23fea6c1) into the branch: clean, no conflicts.
- Review comments on #491: none (CodeRabbit skipped, non-default base).
- Pytest CI on 1abc60fe: 4 failures, all in tests/test_subscription_plan_changes.py (billing, unrelated).
- Targeted tests, offline (no API keys in env): test_ai_read_v5, test_ai_read_v4, test_ai_read,
  test_ai_read_offline_guard pass (1 skip: a split file on another machine).
- tests/test_exclusive_flags_fin4.py fails on plain develop too (corpus grew to 198 files, test pins 98).
- pre-commit run --all-files on the merged tree: green (ruff, mypy, pyright, import-linter).
- Open: the PR body says review 483h S1 is not done; its text is not on GitHub.
