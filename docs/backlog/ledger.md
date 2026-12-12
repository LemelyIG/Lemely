# Backlog run ledger (open PRs + open non-design issues)

Tracking file for the backlog run on `develop`. Branch `backlog/control` only; never merged.
Triage at `origin/develop` 23fea6c1 (2026-12-12 04:20 UTC). Design-labelled issues (#333–#362) are out of scope.

Plans: **fix**, **finish**, **rebase-merge**, **close-superseded** (owner asked first), **verify-close** (looks fixed on develop; prove with a test, then close with evidence), **owner**.
§0.7 = ingestion-owned files. "none" means no §0.7 file is touched.

## Units (no two units edit the same file; "after" = start only once that unit's PR merges)

| Unit | Items | Owns files | Weight | Start | Thread |
|---|---|---|---|---|---|
| U2 | PR #467 | `.github/workflows/ci.yml`, `pyproject.toml`, `tests/conftest.py`, `scripts/check.sh`, `docs/ci-cd.md`, 6 test files in the PR | heavy | started | U2 |
| U3 | PR #444 → #448, #452, #453, #455, #456 | `lemely/db/**` (migrations, repos in the stack), `lemely/core/missing_pages/**`, stack's web/routers + services, `lemely/io/question_paper_pages.py`, also `.github/workflows/ci.yml` (clash with U2) | heavy | started | U3 |
| U4 | #248, #394, #395 | `lemely/web/routers/review.py`, `lemely/db/review_repo.py`, `lemely/web/routers/teacher.py`, `lemely/web/routers/class_exams.py`, `tests/test_web_class_exams.py`, `tests/test_web_review.py` | heavy | started | U4 |
| U5 | #296 | `lemely/web/routers/student.py`, `lemely/db/upload_repo.py` | heavy | started | U5 |
| U6 | #303, #292 (+ #295 proposed) | `lemely/web/routers/me.py`, `lemely/web/upload_utils.py` (avatar part), `lemely/io/pdf_canonical.py`, `pdf_content_walk.py` (`needs_pass` only) | heavy | started | U6 |
| U7 | #251 | `scripts/seed_e2e.py`, `web/e2e/global-setup.ts` | light | PR #522, gates green locally, awaiting CI + review | triage thread |
| U8 | #285, #287, #288, #289, #290, #305, #306 | `lemely/io/pdf_content_walk.py` (+ `pdf_canonical.py` if #295 not in U6), `tests/test_pdf_content_walk*.py`, `tests/pdf_fakes.py` | heavy | after U6 | – |
| U9 | #286, #291, #294, #301, #304, #250 | `lemely/io/rasterise.py`, `scan_limits.py`, `_scan_common.py`, `scan_render.py`, `answer_extraction.py` (page count only), `tests/test_rasterise.py`, `test_scan_limits.py`, `test_scan_render.py`, `test_review_repo.py` (#250 test only) | heavy | after U6 | – |
| U10 | #300, #282 | `lemely/core/equivalence.py`, `lemely/core/equivalence_worker.py`, `lemely/runtime/process_start.py`, `lemely/runtime/sandbox.py`, `lemely/accuracy/harness.py`, `tests/test_equivalence.py`, `tests/test_sandbox.py` | light | now | – |
| U11 | #293, #254 | `web/src/lib/hooks/useTeacherApi.ts`, the `fetchBlobUrl` module, `ReviewItem.tsx`, web unit tests; server `Retry-After` via `lemely/web/upload_utils.py` only after U6 | light | now (web part) | – |
| U12 | #279, #283, #280 (code only), #302 | `lemely/app/cli.py`, `tests/test_cli*.py`, `.claude/agents/accuracy-measurer.md`, `.claude/workflows/accuracy-measure.js`, `scripts/check_review_rate_gate.py`, `scripts/audit_stored_scan_pages.py` | light | now | – |
| U13 | PR #491 | `lemely/io/ai_read.py`, `lemely/io/prompts/ai_read.py`, `scripts/run_ai_read.py`, `tests/test_ai_read*.py` | light | now | – |
| U14 | PR #454 | `web/src/components/scan/**`, `web/src/lib/scan/**`, `lemely/db/upload_repo.py`, `lemely/web/routers/marking.py`, its tests | heavy | after U5 | – |
| U15 | PR #463 then #469 | `scripts/synth_written/**`, `lemely/core/scoring_rules.py` (new), `tests/test_synth_written_*.py`; #469 also `pyproject.toml`, `tests/conftest.py` | light | #463 now; #469 after U2 | – |
| U16 | PR #471 | `scripts/mall_smoke/**`, `tests/test_mall_smoke_*.py` | light | owner answer first | – |
| U17 | #245 | `lemely/db/review_repo.py`, `lemely/db/teacher_paper_repo.py`, `lemely/web/routers/review.py`, `lemely/web/services/grading.py` | light | after U4 | – |
| U18 | #297 (agent part) | `lemely/io/scan_hygiene.py`, `docs/ci-cd.md` memory budget | heavy | after U9 and U2 | – |
| U19 | #244, #252, #242 | `web/e2e/correct-paper.spec.ts`, `web/e2e/native-feel.spec.ts`, `web/src/components/ui/skip-link.tsx`, scroll/notification code, new non-blocking Playwright job in `.github/workflows/ci.yml` | light | after U2, U3, U7 | – |
| U20 | #298, #265, #277 | tidy-ups across many files (comments, test splits, unit-list and dedupe single sources) | light | last, serial, after U4, U8, U9, U10 | – |
| owner | #307, #281, #299, #201 | analysis comments only | – | now | triage |

## PRs

| id | type | files likely touched | deps | §0.7 | plan | unit | thread | status | PR |
|---|---|---|---|---|---|---|---|---|---|
| #467 | PR ci | ci.yml, pyproject.toml, tests/conftest.py, scripts/check.sh, docs/ci-cd.md, 6 tests | none | none | finish (shards green) | U2 | U2 | in progress | #467 |
| #444 | PR feat(db) | 89 files: lemely/db (3 migrations), missing_pages, web routers, ci.yml, io/question_paper_pages.py | none | adjacent only (`io/question_paper_pages.py`, not the §0.7 json) | rebase-merge | U3 | U3 | in progress | #444 |
| #448 | PR feat(core) | missing_pages, web/src/lib, tests | #444 | none | rebase-merge | U3 | U3 | queued | #448 |
| #452 | PR feat(db) | lemely/db, tests | #444 | none | rebase-merge | U3 | U3 | queued | #452 |
| #453 | PR feat(api) | missing_pages, web routers/services, db, pyproject.toml | #444 | none | rebase-merge | U3 | U3 | queued | #453 |
| #455 | PR feat(api) | 22 files incl. web/src/lib, web routers | #453 | none | rebase-merge | U3 | U3 | queued | #455 |
| #456 | PR feat(db) | lemely/db (2), tests | #452 | none | rebase-merge | U3 | U3 | queued | #456 |
| #454 | PR feat(scan) | 85 files: web scan components/lib, `lemely/db/upload_repo.py` (soft delete races `claim_run`), `lemely/web/routers/marking.py`; conflicts with develop (dirty) | U5 (same `upload_repo.py`); its base #438 merged | none | finish | U14 | – | waiting U5 | #454 |
| #463 | PR feat(synth_written) | scripts/synth_written (units.py, chem.py), tests | base `eval/synthetic-written` is NOT on develop and has no PR (~80 files: scripts/synth_written, lemely/core/binding*, io/binding) | none | rebase-merge (carries base) | U15 | – | owner note | #463 |
| #469 | PR feat(synth_written) | adds lemely/core/scoring_rules.py, pyproject.toml, tests/conftest.py, synth_written | #463; U2 (pyproject/conftest) | none | rebase-merge | U15 | – | waiting #463, U2 | #469 |
| #471 | PR eval(mall_smoke) | scripts/mall_smoke (guard, ledger, run_smoke), 2 tests | base `redesign/l06-mall-smoke` NOT on develop, no PR; `scripts/mall_smoke` absent on develop | none | owner (useful? land base?) then finish offline-only | U16 | – | owner question | #471 |
| #491 | PR feat(ai_read) | ai_read.py, prompts/ai_read.py, scripts/run_ai_read.py, 3 tests | none | none | finish (offline + replayed fixtures) | U13 | – | ready | #491 |

## Issues

| id | type | files likely touched | deps | §0.7 | plan | unit | thread | status | PR |
|---|---|---|---|---|---|---|---|---|---|
| #248 | P1 security | routers/review.py `_raise_for`, db/review_repo.py | none | none | fix | U4 | U4 | in progress | – |
| #296 | P1 money | routers/student.py, db/upload_repo.py | none | none | **verify-close**: fixed by merged PR #418 on develop (claim token fence); open only because auto-close fires on main | U5 | U5 | verify-close | #418 |
| #303 | P1 security | routers/me.py, web/upload_utils.py, io/scan_limits.py (avatar) | none | none | **verify-close**: fixed by merged PR #416 on develop (avatar checked in the extraction worker); open only because auto-close fires on main | U6 | U6 | verify-close | #416 |
| #292 | P1 | io/pdf_canonical.py `_check_opened`, pdf_content_walk.py `needs_pass` | none | none | fix (still open on develop) | U6 | U6 | in progress | – |
| #251 | P1 data | scripts/seed_e2e.py (global-setup.ts unchanged: :8000 reuse already refused) | none | none | fix | U7 | triage thread | PR open, awaiting CI + review | #522 |
| #394 | P1 | routers/teacher.py, routers/class_exams.py, db/review_repo.py | none | none | fix | U4 | U4 | in progress | – |
| #395 | P1 tests | tests/test_web_class_exams.py | none | none | fix | U4 | U4 | in progress | – |
| #304 | P2 | rasterise.py, scan_limits.py, scan_render.py, answer_extraction.py | U6 | none | fix | U9 | – | waiting U6 | – |
| #301 | P2 | rasterise.py | U6 | none | fix | U9 | – | waiting U6 | – |
| #300 | P2 | core/equivalence.py (+ equivalence_worker.py, runtime/process_start.py) | none | none | fix | U10 | – | ready | – |
| #295 | P2 | io/pdf_canonical.py (every handler) | same file and same fix shape as #292 | none | fix (propose folding into U6) | U6 or U8 | – | ask coordinator | – |
| #294 | P2 | rasterise.py (`except SandboxFailure`) | U6 | none | fix | U9 | – | waiting U6 | – |
| #293 | P2 | web/src/lib/hooks/useTeacherApi.ts, fetchBlobUrl; Retry-After in web/upload_utils.py | U6 for server header | none | fix | U11 | – | ready (web) | – |
| #291 | P2 | io/_scan_common.py `single_channel_or_rgb` | U6 | none | fix | U9 | – | waiting U6 | – |
| #290 | P2 | pdf_content_walk.py (per-page distinct-image budget) | U6 | none | fix | U8 | – | waiting U6 | – |
| #289 | P2 | pdf_content_walk.py (JPEG SOF probe) | U6 | none | fix | U8 | – | waiting U6 | – |
| #288 | P2 | pdf_content_walk.py (inline `BI` images) | U6 | none | fix | U8 | – | waiting U6 | – |
| #287 | P2 | pdf_content_walk.py (`/DecodeParms /Columns`) | U6 | none | fix | U8 | – | waiting U6 | – |
| #286 | P2 | scan_limits.py `_pdfium_plan`, rasterise.py | U6 | none | fix | U9 | – | waiting U6 | – |
| #285 | P2 | pdf_content_walk.py (font programs, `/AcroForm /DR`), tests/pdf_fakes.py | U6 | none | fix | U8 | – | waiting U6 | – |
| #279 | P2 | lemely/app/cli.py `main()` | none | none | fix | U12 | – | ready | – |
| #254 | P2 | web ReviewItem.tsx / useReviewQueue | none | none | fix | U11 | – | ready | – |
| #245 | P2 | db/review_repo.py `_console_item_detail`, teacher_paper_repo.py, routers/review.py crop route | U4 (same files) | none | fix | U17 | – | waiting U4 | – |
| #306 | P3 | pdf_content_walk.py caps (constants in _scan_common.py read-only) | U6 | none | fix (measure; keep refused if over 40%) | U8 | – | waiting U6 | – |
| #305 | P3 | pdf_content_walk.py colour charge | U6 | none | fix (measure first) | U8 | – | waiting U6 | – |
| #302 | P3 | scripts/audit_stored_scan_pages.py | none | none | fix | U12 | – | ready | – |
| #298 | P3 | test_scan_render.py, scan_render.py, pdf_content_walk.py (comment), sandbox.py, test_rasterise.py split, file-drop.tsx, scanAccept test | U8, U9, U10 | none | fix | U20 | – | waiting | – |
| #297 | P3 shared | io/scan_hygiene.py, docs/ci-cd.md | U9, U2 | none | fix agent part; owner keeps instance-size decision | U18 | – | waiting U9 | – |
| #282 | P3 | core/equivalence.py, accuracy/harness.py, runtime/sandbox.py, tests | none | none | fix | U10 | – | ready | – |
| #277 | P3 | equivalence.py, question_gates.py, question_points.py, correction_ai.py, scan_limits.py, attempt_repo.py, self_review_repo.py, routers/student_self_review.py, routers/teacher.py | U4, U9, U10 | none | fix | U20 | – | waiting | – |
| #280 | P3 | scripts (DA33 baseline computation from saved runs), BUILD/review-rate-baseline.json untouched | none | none | fix code only; paid re-baseline left to owner | U12 | – | ready | – |
| #252 | P4 | web/e2e/native-feel.spec.ts, skip-link.tsx, scroll restoration, notification deep link | needs local stack | none | fix | U19 | – | waiting U2/U3 | – |
| #250 | P4 | renderer zeroed buffer (scan_render/rasterise), tests/test_review_repo.py | U6 | none | fix root cause, no retry | U9 | – | waiting U6 | – |
| #244 | P4 | web/e2e/correct-paper.spec.ts | needs local stack | none | fix | U19 | – | waiting | – |
| #242 | P4 | .github/workflows/ci.yml (new non-blocking Playwright job), seed_e2e.py | U2, U3 (ci.yml), U7 (seed) | none | fix | U19 | – | waiting U2/U3/U7 | – |
| #283 | P4 docs | .claude/agents/accuracy-measurer.md, .claude/workflows/accuracy-measure.js | none | none | fix | U12 | – | ready | – |
| #265 | P4 docs | comments in io/answer_extraction.py, correction_ai.py, gemini.py, question_gates.py, reread.py + 11 test files | U9, U10 | none | fix | U20 | – | waiting | – |
| #201 | P4 umbrella | none (issues to file, then close) | owner D5 | none | owner | owner | triage | comment held; coordinator asking owner | – (#284 cites it but left it open on purpose) |
| #307 | owner | io/pdf_canonical.py (OC prune), tests/fakes_reader_agreement.py | – | none | owner (comment) | owner | triage | analysis posted, left open | – |
| #281 | owner | core/equivalence.py (lost-base rule) | – | none | owner (comment) | owner | triage | analysis posted, left open | – |
| #299 | owner | none (upstream Pillow report) | – | none | owner (comment) | owner | triage | analysis posted, left open | – |

## Clashes between started units

- U2 (#467) and U3 (#444) both modify `.github/workflows/ci.yml`. Whichever merges second rebases onto the first.
- U6 owns `pdf_canonical.py`; #295 is the same "re-raise MemoryError in every handler" fix. Fold #295 into U6.
- U8 and U9 wait for U6 (shared `pdf_content_walk.py`, `pdf_canonical.py`, `scan_limits.py`).

## Merged-into-develop check (2026-12-12)

Searched the bodies and titles of the 262 PRs merged into `develop` for `Fixes/Closes/Resolves #N` on every open issue in scope:
- #296 is fixed by #418 and #303 by #416: both are verify-and-close.
- #201 matches #284, but #284 says #201 stays open as the umbrella, so it is not done.
- No other open issue has a merged fix. Plain mentions in #237, #278 and #284 are the PRs whose reviews filed those issues, not fixes.
