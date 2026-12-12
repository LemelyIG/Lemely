# U10 progress (#300, #282)

- Branch claude/project-thread-w71p38 off origin/develop 23fea6c1.
- Neither issue fixed on develop (no oom_score_adj in equivalence_worker; refused-ambiguous for log10((x); Abs not in regex; _cost_delta iterates after only; 8 bare mkdtemp; sandbox names lemely.core.equivalence._ParseWorker).
- Plan: failing tests first, then fixes. Files: equivalence.py, equivalence_worker.py, process_start.py, sandbox.py, accuracy/harness.py, tests/test_equivalence.py, tests/test_accuracy_harness.py, tests/test_correction_ai.py (item 4 names it).
- Red first: 9 new/changed tests failed on develop as expected.
- Fixed: shared OOM helper in runtime/process_start.py (parse child + scan children); refused-malformed outcome (in PARSE_UNDECIDED_OUTCOMES); Abs in _FUNCTION_ARGUMENT_TIMES_X_RE; _cost_delta iterates vanished tags; 8 mkdtemp cleanups; sandbox names equivalence_worker._ParseWorker.
- Green: test_equivalence, test_accuracy_harness, test_sandbox, test_question_generation, test_correction_ai (local pg lemely_test_u10); pre-commit --all-files green.
