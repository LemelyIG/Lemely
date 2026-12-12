# Grading-console review crops and mark overrides — implementation plan

**Goal:** Let teachers view a flagged console question’s scan crop and save an audited mark correction; show corrected question and paper totals without changing AI report provenance.

**Spec:** `docs/superpowers/specs/2026-12-10-review-console-crops-and-overrides-design.md` (approved).

**Architecture:** Add one table keyed by paper and question, with awarded marks, optional breakdown/note, actor, and timestamp. Use existing review ownership checks and the paper row lock for writes. Overlay matching overrides on authorized reads; leave `report_json` unchanged and retain overrides through regrade. Serve crops from the already-authorized paper’s scan path and validated `SourceBox`.

**Constraints:** No `QuestionResult` rows for console uploads; no access broadening to `platform_admin`; no change to attempt-backed review, accept/dismiss, or regrade behavior; unmatched overrides stay inert. Follow existing migrations, DTOs, repository patterns, and UI conventions.

## Tasks

### Task 1: Add audited override storage
**Files:** `lemely/db/models/ops.py`, `lemely/db/models/__init__.py`, new Alembic migration after current head, focused migration/model tests as appropriate.
- [ ] Add console-question override model with UUID id, paper FK (`ON DELETE CASCADE`), question id, awarded marks, optional JSON breakdown and note, actor FK, timestamp, and unique `(paper_id, question_id)` constraint.
- [ ] Add paper/question lookup index only if needed by the actual query; keep schema minimal.
- [ ] Add additive migration and downgrade. Verify ORM metadata and migration agree; do not edit prior migrations.

### Task 2: Implement repository behavior and prove invariants
**Files:** `lemely/db/review_repo.py`, `tests/test_review_repo.py`.
- [ ] Add focused failing tests for console override create/update, actor/time/note/breakdown persistence, 0..maximum validation, effective mark lookup, and unauthorized access.
- [ ] In `get_item`, load matching override for authorized console paper and return teacher mark/breakdown/actor metadata while keeping AI mark separate.
- [ ] In `resolve`, use `_find_any_item(..., for_update=True)`; for console items, validate question/report and mark range, then upsert override in same transaction as resolving queue item. Preserve attempt path unchanged.
- [ ] Add a shared, small overlay helper that applies only matching question ids to a parsed report copy and recomputes effective total; never mutate or write `report_json`.
- [ ] Confirm `TeacherPaperRepository.finish` does not delete override rows. Test regrade retaining same-question overrides and ignoring removed question ids.
- [ ] Extend crop-source lookup to use the already-authorized `TeacherPaper`, its report’s question and validated `SourceBox`. Missing question/box/scan remains collapsed to not-found.

### Task 3: Wire authorized HTTP reads and writes
**Files:** `lemely/web/routers/review.py`, `lemely/web/schemas_review.py`, `lemely/web/routers/teacher.py`, relevant route tests.
- [ ] Return explicit original AI mark and saved teacher override fields in review detail; keep existing DTO meanings stable.
- [ ] Preserve resolve request shape; verify route maps repository validation and ownership errors to existing status behavior.
- [ ] Overlay effective marks/totals in `GET /papers/{paper_id}` and `GET /grading/queue` only for papers visible under existing `teacher_paper_visible` rules. Preserve original AI values where the DTO exposes them.
- [ ] Keep crop authorization, response content type, renderer safeguards, and `Cache-Control: private, no-store`; verify no `platform_admin` bypass.

### Task 4: Enable UI adjustment and crop
**Files:** `web/src/lib/teacherTypes.ts`, `web/src/portals/teacher/screens/ReviewItem.tsx`, relevant UI tests.
- [ ] Enable “Adjust marks instead” for console items with question and maximum-mark data; keep disabled when required data is absent.
- [ ] Initialize the control from saved teacher marks, otherwise AI marks. Show AI and teacher/effective marks distinctly; retain existing breakdown/note editing and save flow.
- [ ] Render crop when `hasSourceBox` is true; preserve absence state when scan or box is unavailable.
- [ ] Replace obsolete console-specific explanation that claimed no per-question result can be recorded.

### Task 5: Verify, refresh graph, stop
- [ ] Run focused review repository, review-router, crop, and grading-route tests; then relevant frontend tests/typecheck.
- [ ] Run `pre-commit run --all-files` (or report any repository-required wider checks that cannot finish quickly).
- [ ] Run `graphify update .` after code changes per `AGENTS.md`.
- [ ] Inspect final diff for migration/model parity, report immutability, tenancy, and unchanged attempt behavior. Do not commit unless asked.

## Acceptance

- Authorized console review with scan and source box returns crop; missing box/scan and unknown item do not reveal which is absent.
- Mark correction persists with audit fields, appears on review and grading-console question/total reads, leaves AI report untouched, and survives same-question regrade.
- Out-of-range and unauthorized writes fail; platform admins gain no new crop/review access.
- Existing attempt-backed crop/override and console accept/dismiss behavior remain intact.
