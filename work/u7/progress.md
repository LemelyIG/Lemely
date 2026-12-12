# U7 progress (#251, e2e seed purges xp_event unscoped)

Branch fix/u7-e2e-seed-scope off origin/develop 23fea6c1. Owns scripts/seed_e2e.py, web/e2e/global-setup.ts (+ new test).

- [x] Read #251 and the code. Since the issue was filed, develop drops and recreates `lemely_e2e`
      on every run (scripts/reset_e2e_db.py from global-setup.ts), and playwright.config.ts
      never reuses a server on :8000, so a second concurrent full run already fails at the busy
      port before its reset. No lock added to global-setup.ts (it would duplicate that guard).
- [x] Failing test first: tests/test_seed_e2e_xp_purge.py (import of the scoped helper failed on base).
- [x] Scoped the purge to the board students' user ids (`purge_seeded_xp`); unscoped mutation turns the DB test red.
- [ ] pre-commit, targeted pytest, whole-tree mypy/pyright.
- [ ] Open PR, report number and head sha.
