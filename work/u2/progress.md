# U2 progress: PR #467 (ci/fast-sharded-tests)

Removed before merge.

## Findings (2026-12-12)
- 23 tests failed across the shards on e45ca1ae. 22 also fail serially on develop (23fea6c1):
  - migration 0082 (#508): head pins in 3 migration test files, test_db_schema lists
  - corpus growth (0620 schemes #499-#510, 5070 theory): marker default rules, fin4 file count,
    binding gate shift pin, student overview subject name
  - wall clock past the seeded period end (10 Dec 2026): subscription/merchant charge tests
- 1 is xdist-only: test_escalation_cap relied on leaf marking order with concurrency 6.
- Blocker (data, ingestion-owned): corpus/mark-schemes/0620_w23_ms_42.json points keep "M1 ... (1)"
  labels; the binding gate holds the simulated perfect student (G6 wrong kind, 13 of 34).
  22 0620 schemes carry such labels. test_gate_holds_at_most_2_percent_... fails on develop.

## Done
- tests-only fixes for all of the above except the blocker.

## Next
- push, watch shards; report the blocker to the coordinator.

## Dec 12, afternoon
- CI on d6909251: every shard green except 3.12/3, 3.13/3, 3.14/3, each failing on the known
  0620_w23_ms_42 gate test plus tests/test_automation_timetable.py::test_june_2027_is_drafted_and_not_published.
- Timetable cause: #517 added 0610/0620 June 2027 rows to exam-dates/2027-may-june; the fixtures
  model only KNOWN subjects. Filtered `want` to KNOWN, as #517 did in tests/test_timetable_pdf.py.
- Merged develop (#514, #523, #527, #534, #535); test_migration_0081 conflict taken from develop.
- Local: 42 targeted files, 1818 pass, 1 fail (the 0620 test). pre-commit --all-files clean.
- CI on 335f4437: 3.12/2 failed test_equivalence::test_bracketed_lost_base_log_is_one_grouped_term[a/log2 (8)]
  (equal_sampled, not equal_proven). Proof takes 8 ms alone; under xdist it ran behind simplify
  threads that earlier tests abandon on purpose (_run_bounded) and missed its 2 s bound.
  conftest autouse fixture now joins the _run_bounded threads a test started (capped at 60 s).
  test_equivalence -n 4: 515 pass x2; all 27 equivalence-using files: 2188 pass.
