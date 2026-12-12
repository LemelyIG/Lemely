# U12 progress (#279, #283, #302, #280 code part)

Branch u12/cli-audit-fixes off origin/develop 23fea6c1. Removed before merge.

- [x] Read issues; none fixed on develop yet (cli.py main still drops rv; measurer docs still say "understates"; audit script unchanged).
- [x] #279: failing test tests/test_cli_main_exit_status.py, fix in lemely/app/cli.py main().
- [x] #302: audit_stored_scan_pages.py robustness (allowlist, isolation, INCOMPLETE, attempted, progress, reader note, == in cap test).
- [x] #283: measurer agent + workflow docs point at the price tables; stale cli.py:984 and lemely.toml line pins replaced.
- [x] #280 code part: scripts/rebaseline_review_rate.py + tests (reproduces DA33 0.4838). Paid repeats left to owner.
- [ ] pre-commit, static checks, PR
