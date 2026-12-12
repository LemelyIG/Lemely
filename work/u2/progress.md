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
