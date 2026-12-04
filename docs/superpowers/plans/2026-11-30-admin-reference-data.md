# Admin console PR 2: reference data and corpus bucket Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Platform admins read, filter, export and check coverage of five reference datasets in either environment, and in staging add, edit, delete, import, review, publish and roll back rows and corpus files.

**Architecture:** A dataset registry (`lemely/reference_admin/`) gives each dataset one row shape, one natural key and one state hash. Drafts record the hash they were made from; publish and rollback lock the live rows, compare hashes and apply everything in one transaction or nothing. Corpus files go browser → quarantine object → verified → immutable content-addressed object. A database trigger moves `reference_version`, so every writer (console, scripts, seed) invalidates every process cache.

**Tech Stack:** FastAPI, SQLAlchemy 2 + Alembic, PostgreSQL, google-cloud-storage, React 19, TanStack Query, vitest (node), pytest.

**Spec:** `docs/superpowers/specs/2026-11-29-admin-console-design.md`. Where "Decisions made here" below differs from it, this plan wins.

## Global Constraints

- **[owner approved an early start]** Tasks 2–6, 8 and the pure files of Task 10 start from `origin/develop`. Tasks 1, 7, 9, 11, 12 and the rest of 10 wait until PR 1 (`feat/admin-environments`) is merged into this branch: they need `require_stored_platform_admin`, `adminEnv`, per-environment query clients and the admin Worker.
- **Migration number is bound at start, not now.** `alembic heads` on the branch must print exactly one head; that head is `down_revision`. Today it is `0062_quiz_marking_claim` (rebased 3 Dec; was `0063_merge_exam_zones`), and open PRs #385/#386 add their own 0062–0064. Two heads: stop and merge them first. Re-check before merge.
- New worktree, branch `feat/admin-reference-data`. Signed commits by the controller once a phase passes its checks and review (owner approved); subagents do not commit. `pre-commit run --all-files` before each. `graphify query` before searching, `graphify update .` after code changes.
- Python: `/home/sico/Code/Lemely/.venv/bin/python -m pytest --no-cov`, with the worktree on `PYTHONPATH`; first prove `import lemely` resolves there. Postgres tests use `migrated_sessionmaker` (`tests/conftest.py:592`).
- Web, in `web/`: `npx tsc -b`, `npx oxlint`, `npx vitest run`. vitest has no DOM; use `createElement` + `renderToStaticMarkup`. New portal `.tsx` files need a Hallmark stamp scored from the finished file.
- Production is **read only** in this PR. No release, elevation, automation, anomaly or ack code, tables or placeholder buttons.
- No new Python or npm dependency. No native selects, no Binny, nobody types "production". Public UI copy carries no internal detail.
- All new admin routes use `require_stored_platform_admin`, are sync `def`, and get a row in `tests/test_authz_matrix_complete.py::EXPECTED`.
- Limits (constants in `lemely/reference_admin/limits.py`): import file 8 MiB and 5,000 rows (request body ≤ 2 × 8 MiB, since the file arrives quoted inside JSON); draft/publish body 8 MiB; publish 2,000 drafts; page size ≤ 200; corpus file ≤ 100 MiB; PDF 1–500 pages; corpus content types `application/pdf`, `image/png`, `image/jpeg`, `text/csv`, `audio/mpeg` (no ZIP: D12; `limits.py` has no ZIP constants); upload attempt 24 h; signed read 300 s.

## Review Focus

1. **Two writers touch one row** (two admins, or an admin and an ingest script or teacher upload): the second gets a 409 that names the row; nobody's change disappears. Tests: Tasks 4–6.
2. **A publish or rollback fails midway** (constraint, deadlock, lost response): no row, draft, audit row or version bump survives, and a retry with the same `requestId` never applies twice. Tests: Task 6.
3. **The environment is unset, misspelt, or contradicts the Cloud Run service name:** every write is refused. Tests: Task 1.
4. **An upload is swapped, replaced or re-used between verification and promotion:** the canonical object only ever holds the bytes that were verified, and an existing one is never overwritten or deleted. Tests: Tasks 8–9.
5. **An admin switches environment with an unsaved edit, or the row changes under an open editor:** the edit is neither lost silently nor sent to the other environment. Tests: Task 12.

## Decisions made here (spec gaps and conflicts)

| # | Topic | Choice and reason |
|---|---|---|
| D1 | Environment gate | `settings.environment: Literal["staging","production"] \| None = None`. Writes need `environment == "staging"` **and** `K_SERVICE` unset or exactly `lemely-backend-staging`. Anything else is read only. It does not block boot. |
| D2 | Tables | Only the ones used now: `reference_changesets`, `reference_change_rows`, `reference_drafts`, `reference_version`, `corpus_files`, `corpus_uploads`. PRs 3–4 create theirs. |
| D3 | `rolled_back_by` | Dropped. A unique `reverts_id` says the same and makes a second rollback impossible. "Rolled back by" is derived. |
| D4 | Lost updates | Drafts gain `base_sha256` and `revision`. Publish takes `[{id, revision}]` plus `requestId`, not bare ids. |
| D5 | Ingest scripts overwriting admin edits | New nullable `admin_changeset_id` on `component_thresholds`, `option_thresholds`, `exam_dates`, `subjects`. Publish sets it; `ingest_thresholds`, `ExamCalendarService.ingest` and `seed_reference_data` skip rows where it is set and report the count. Mark schemes use `provenance` (`admin:<changeset id>`), which `store_corpus` already refuses to overwrite. |
| D6 | Teacher schemes | Protected when `provenance` is NULL, is not `corpus:`/`admin:`, or `source_document` is set. Never drafted, published, deleted or rolled back over. |
| D7 | Keys the spec leaves out | Boundary keys are `{kind:"component",…}` or `{kind:"option",…,optionCode}`; catalogue keys are `subject`, `paper` or `topic`. Papers travel as identity, never as uuid. |
| D8 | Unaddressable rows | Exam dates with NULL zone and papers with NULL year are listed but read only: they have no unique key. |
| D9 | Catalogue deletes | Subjects are deactivated, never deleted. A topic with children outside the same change is refused: the FK cascades and would lose rows no changeset recorded. |
| D10 | Upload key | Spec's by-hash upload target is replaced by `<upload id>` in a separate uploads bucket (D21). Deleting a bad upload at the shared hash key could delete a good file. |
| D11 | Upload clean-up | One lifecycle rule on the uploads bucket: delete at age 2 days. The corpus bucket has no lifecycle rule. |
| D12 | ZIP | The server accepts no ZIP (owner, 3 Dec): create answers 422 `invalid` with reason `zip_not_accepted` before any storage call, and finalize refuses bytes that are a ZIP (signature at the start, or a real end record in the tail) under every declared type, same reason. Bulk ZIPs are opened in the browser with bounds, and every member takes the single-file path. |
| D13 | CSP | Only the `https://admin.lemelyig.com/*` document adds `connect-src https://storage.googleapis.com/upload/`. Public hosts keep `'self'`. |
| D14 | Cache coverage | All three process caches (boundaries, topics, paper timings), not only boundaries. |
| D15 | Coverage dates | Boundaries, schemes and question papers are expected from 1 Jun (Feb/Mar), 1 Sep (May/Jun), 1 Feb next year (Oct/Nov). Exam dates from 1 Sep, 1 Dec (both previous year) and 1 May. Specimen is excluded. |
| D16 | Audit | Adds `reference.draft`, `reference.draft_discard`, `reference.import`, `reference.corpus_upload` to the spec's publish and rollback. Audit rows hold keys and hashes, not payloads. |
| D17 | Row identity | `id`, `created_at`, `updated_at` are not part of a row; a restored row may get a new `id`. Nothing references these ids by FK except topic parents, which travel as `parentCode`. Papers created by a publish stay after its rollback. |
| D18 | Rollback | All or nothing: every row must still equal the changeset's `after`, otherwise 409. |
| D19 | Admin removals | A row whose latest console change removed it is not re-added by ingest scripts (an admin re-adds it). Ingest transactions and `store_corpus` take the reference advisory lock in shared mode, publish takes it exclusively. Teacher uploads take no lock and always win. |
| D21 | Two buckets, retention (owner approved one year, unlocked) | A bucket retention policy covers every object, so it would block deleting rejected uploads. Uploads go to `<project>-corpus-uploads-<env>`; verified files to `<project>-corpus-<env>`, which has a one-year unlocked retention policy. On the corpus bucket the runtime account has only `objectCreator` + `objectViewer` + `legacyBucketReader`, so it can neither delete nor overwrite; on the uploads bucket `objectAdmin` + `legacyBucketReader`. CORS is on the staging uploads bucket only. |
| D20 | Bucket check | No startup bucket check exists today (the spec assumes one); `lemely doctor` and the deploy step do the checking. The corpus bucket gets the tutor-evidence check: private and ours, at first use. |

---

## File ownership

| Files | Owns | Task |
|---|---|---|
| `lemely/runtime/config.py`, `lemely/reference_admin/gate.py`, `.github/workflows/deploy.yml` | environment, write gate | 1 |
| `lemely/db/migrations/versions/<NNNN>_reference_admin.py`, `lemely/db/models/{reference_admin,admin_audit}.py`, `lemely/db/user_purge.py` | schema | 2 |
| `lemely/io/reference_version.py` + the three cache modules | cache coherence | 3 |
| `lemely/reference_admin/{types,canonical,limits,registry}.py`, `datasets/{boundaries,exam_dates,catalogue,mark_schemes,corpus_files}.py` | row shape, keys, validation, apply | 4–5 |
| `lemely/reference_admin/{drafts,imports,changesets}.py` | draft, import, publish, rollback | 6 |
| `lemely/reference_admin/{coverage,export}.py`, `lemely/web/routers/admin_reference.py`, `lemely/web/schemas_admin_reference.py` | HTTP | 7 |
| `lemely/io/storage*.py`, `scripts/gcp-bootstrap.sh`, `scripts/gcs-corpus-{lifecycle,cors}.json` | bucket | 8 |
| `lemely/io/corpus_verify.py`, `lemely/reference_admin/uploads.py`, `lemely/web/routers/admin_corpus.py` | upload verification | 9 |
| `web/public/_headers`, `web/src/lib/{adminReference,corpusUpload,corpusFilename,zipEntries}.ts` | CSP, client API, browser upload | 10 |
| `web/src/portals/admin/screens/reference/*` | screens | 11–12 |

## Shared contracts

```python
# lemely/reference_admin/types.py
DatasetId = Literal["grade_boundaries", "mark_schemes", "exam_dates", "catalogue", "corpus_files"]
@dataclass(frozen=True) class RowState: row: dict[str, JsonValue]; owner: str | None   # owner = provenance or admin_changeset_id
@dataclass(frozen=True) class Issue: row: int | None; field: str | None; message: str; level: Literal["error", "warning"]
@dataclass(frozen=True) class Change: dataset: DatasetId; key: dict[str, JsonValue]; op: Literal["upsert", "delete"]; payload: dict[str, JsonValue] | None
@dataclass(frozen=True) class ChangeRow: dataset: DatasetId; key: dict[str, JsonValue]; before: RowState | None; after: RowState | None
class Dataset(Protocol):
    id: DatasetId; label: str; schema_version: int            # 1 for all five
    def key(self, row: Mapping[str, JsonValue]) -> dict[str, JsonValue]: ...
    def list(self, session: Session, query: RowQuery) -> RowPage: ...
    def state(self, session: Session, keys: Sequence[dict[str, JsonValue]], *, lock: bool) -> dict[str, RowState]: ...  # by key_id
    def validate(self, session: Session, changes: Sequence[Change]) -> list[Issue]: ...
    def protected(self, state: RowState) -> str | None: ...    # reason code, or None
    def apply(self, session: Session, changes: Sequence[Change], *, owner: str | None) -> list[ChangeRow]: ...
    def restore(self, session: Session, rows: Sequence[ChangeRow]) -> list[ChangeRow]: ...  # writes each row's `before`, owner included
    def export(self, session: Session) -> Iterator[dict[str, JsonValue]]: ...
# lemely/reference_admin/canonical.py
def canonical_json(value: JsonValue) -> bytes      # sorted keys, no spaces, UTF-8; enums by value, dates ISO
def key_id(key: Mapping[str, JsonValue]) -> str    # sha256 hex of canonical_json
def state_sha256(state: RowState) -> str           # row and owner
```

`after` is always re-read from the database, never copied from the payload. All writes use Core statements; ORM cascades are never involved.

**HTTP** (prefix `/api/admin/reference`; camelCase; unknown fields are refused). "S" = staging only, otherwise 409 `{code:"edit_in_staging"}`, checked after 401/403 and before any read or storage call.

| Route | Request → response |
|---|---|
| `GET /summary` | → `{environment, writable, schemaRevision, referenceVersion, datasets:[{id,label,available,count,coveragePct,gaps,pendingDrafts}]}`; `question_papers` has `available:false` and null figures |
| `GET /{dataset}/rows` | `subject,session,status(live\|draft\|locked),source,q,sort,dir,page,pageSize` → `{rows:[Row],total,page}` |
| `GET /{dataset}/row?key=` | → full `Row` (mark-scheme payload only here) |
| `GET /{dataset}/coverage` | → `{sessions:[…],subjects:[{code,name,cells:[{session,state,have,expected}]}]}`; state is `loaded\|ready\|missing\|not_expected\|not_offered` |
| `GET /{dataset}/export?format=csv\|json` | streamed attachment |
| S `POST /{dataset}/drafts` | `{op,key,payload?,baseSha256:string\|null,draftRevision?:int,origin:"admin"}` → 201 `Draft` |
| S `GET /drafts`, S `DELETE /drafts/{id}?revision=` | → paged `Draft`s with live state and `stale`; 204 |
| S `POST /{dataset}/import?dryRun=true` | `{format,content}` → `{previewSha256,counts:{added,changed,unchanged},rows,issues}` |
| S `POST /{dataset}/import` | the same body + `previewSha256` → 201 `{created, importId}` |
| S `POST /publish` | `{requestId,drafts:[{id,revision}],reason?}` → 201 `Changeset` |
| `GET /changesets`, `GET /changesets/{id}` | history; paged rows with before/after |
| S `POST /changesets/{id}/rollback` | `{requestId,reason?}` → 201 `Changeset` |
| `GET /corpus_files/{sha256}/link` | → `{url,expiresInSeconds:300}` |
| S `POST /corpus_files/uploads` | `{sha256,bytes,filename,contentType}` (contentType one of `application/pdf`, `image/png`, `image/jpeg`, `text/csv`, `audio/mpeg`; `application/zip` → 422 `invalid`, reason `zip_not_accepted`) → `{status:"upload",uploadId,uploadUrl,expiresAt}` or `{status:"exists",uploadId}` |
| S `POST /corpus_files/uploads/{id}/finalize` | `{kind,paper?,sourceUrl?}` → 201 `Draft` |

`Row = {keyId,key,row,rowSha256,owner,lockedReason,draft,updatedAt}`. Errors are `{code,…}`: 409 `row_changed{current}`, `draft_exists{draft}`, `draft_changed{draft}`, `stale_drafts{rows}`, `rows_changed{rows}`, `already_rolled_back{by}`, `protected_row{reason}`, `has_dependents{rows}`, `preview_stale`, `request_reused`, `object_conflict`, `busy_retry`, `upload_incomplete` (finalize before the upload object exists), `upload_exists` (local PUT to an attempt already written); 413 `too_large` (body over its cap); 422 `invalid{issues}` (a refused upload adds `reason`: the verifier's code, or `zip_not_accepted` for a ZIP at create or finalize); 404 `dataset_unavailable`, `not_found` (no such attempt, another admin's, expired, or no live corpus row for a link); 503 `busy_retry` (finalize hit a storage, sandbox or unexpected failure: retry the same id).

---

### Task 1: Environment and fail-closed write gate

**Files:** Modify `lemely/runtime/config.py` (`Settings`), `.github/workflows/deploy.yml` (`env_vars`), `docs/deployment.md`. Create `lemely/reference_admin/gate.py`, `tests/test_reference_gate.py`.

**Produces:** `Settings.environment`; `reference_writable(settings: Settings, k_service: str | None) -> bool`; dependency `require_reference_writes`.

- [ ] **Step 1: Failing tests.** `test_writable_only_in_staging`: parametrize `(environment, k_service, expected)` with `("staging", None, True)`, `("staging", "lemely-backend-staging", True)`, `("staging", "lemely-backend-production", False)`, `("staging", "other", False)`, `("production", "lemely-backend-staging", False)`, `("production", None, False)`, `(None, None, False)`. `test_empty_environment_is_none`: `LEMELY_ENVIRONMENT=""` gives `None`. `test_unknown_environment_is_read_only_and_never_blocks_boot`: `"stage"` gives `None` (read only) and logs one warning with the value's length and type, never the value (D1 wins over the original "raises `ValidationError`"). `test_deploy_sets_the_environment`: deploy.yml holds `LEMELY_ENVIRONMENT=${{ needs.resolve-env.outputs.environment }}`.
- [ ] **Step 2:** Run. Expected: `ImportError` for `reference_writable`.
- [ ] **Step 3:** Implement, with blank → `None` through the existing `_blank_to_none`. `require_reference_writes` depends on `require_stored_platform_admin`.
- [ ] **Step 4:** Run. Expected: pass. **Commit** `feat(admin): add the environment setting and the reference write gate`

### Task 2: Schema

**Files:** Create the migration and the two model modules. Modify `lemely/db/models/{thresholds,academic}.py` (D5 column), `lemely/db/user_purge.py` (new user FKs and FK-less uuids), `tests/test_db_schema.py`, `tests/test_user_purge.py`. Create `tests/test_migration_reference_admin.py`.

**Produces** (columns beyond the spec, or changed):
- `reference_changesets`: `position bigint NOT NULL UNIQUE` (assigned after the advisory lock; history orders by it), `kind CHECK IN ('publish','rollback')`, `datasets`, `summary`, `reason text`, `request_id uuid UNIQUE`, `request_sha256`, `created_by` FK users `ON DELETE SET NULL`, `reverts_id uuid UNIQUE NULL` FK self.
- `reference_change_rows`: `changeset_id`, `seq`, `dataset`, `key_id`, `natural_key`, `before`, `after`; PK `(changeset_id, seq)`, unique `(changeset_id, dataset, key_id)`; BEFORE UPDATE OR DELETE trigger raises. `before`/`after` store `{"row":…, "owner":…}`.
- `reference_drafts`: spec columns plus `key_id`, `base_sha256 NULL`, `revision int DEFAULT 1`, `import_id uuid NULL`, `upload_id uuid NULL`; partial unique `(dataset, key_id) WHERE status='pending'`; `created_by` SET NULL.
- `corpus_files`: spec columns plus `admin_changeset_id`. `corpus_uploads`: `id`, `sha256`, `bytes`, `filename`, `content_type`, `object_path UNIQUE`, `generation bigint NULL`, `status CHECK IN ('open','verifying','verified','rejected','expired')`, `facts jsonb`, `error`, `lease_until`, `expires_at`, `created_by` SET NULL, `created_at`.
- `reference_version(id smallint PK CHECK (id = 1), version bigint NOT NULL)`, seeded `(1, 1)`.
- `admin_changeset_id uuid NULL` FK `reference_changesets` on the four tables in D5.
- `reference_version_bump()`: an `AFTER INSERT OR UPDATE OR DELETE … DEFERRABLE INITIALLY DEFERRED FOR EACH ROW` constraint trigger on `component_thresholds`, `option_thresholds`, `exam_dates`, `mark_schemes`, `subjects`, `syllabus_papers`, `subject_topics`, `corpus_files`. It updates the row once per transaction, guarded by `set_config('lemely.reference_bumped', txid_current()::text, true)`. Deferred, so the lock is held only at commit and an ingest never blocks a teacher upload.
- `AdminAuditLog` mapped exactly to migration 0057; check PR #383 first and import its model if it has merged. Never put `idempotency_key` in `after` (0057 has a unique index on it).

- [ ] **Step 1: Failing tests.** `test_one_head`; `test_bump_once_per_transaction` (100 threshold inserts → +1); `test_rolled_back_write_does_not_bump`; `test_on_conflict_do_nothing_does_not_bump`; `test_open_ingest_does_not_block_a_teacher_upload` (two connections, 2 s `lock_timeout`); `test_second_revert_of_a_changeset_violates_unique`; `test_two_pending_drafts_for_a_key_violate_unique`; `test_change_rows_refuse_update_and_delete`; `test_downgrade_refuses_when_changesets_exist`, else up/down/up is clean; `test_purging_an_admin_keeps_changesets` (`created_by` NULL).
- [ ] **Step 2:** Run; expected: failures on missing tables. **Step 3:** Implement; revision id ≤ 32 characters. **Step 4:** Run plus `tests/test_db_schema.py tests/test_user_purge.py`; expected: pass. **Step 5: Commit** `feat(db): add the reference admin schema`

### Task 3: Cache coherence

**Files:** Create `lemely/io/reference_version.py`, `tests/test_reference_version.py`. Modify `lemely/io/{grade_boundaries,syllabus_topics,paper_timing}.py`.

**Produces:** `VersionedCache[T](load: Callable[[Session], T], *, ttl_seconds: float = 30.0, clock: Callable[[], float] = time.monotonic)` with `get(sm) -> T` and `invalidate() -> None`. The modules keep their public functions and `invalidate_reference_cache()`.

Rule: read the version **before** loading, in the same session, and stamp the value with it. A commit during the load then causes a reload at the next check, never a stale value with a new stamp. If the version read or the reload fails with a database error (`SQLAlchemyError`), serve the last good value even when the version moved, and try again at the next check (TTL); with no value, raise. Any other error (including `EmptyGradeBoundaryStoreError`) drops the value and raises. A call that passes its own `session=` bypasses the cache entirely. **[corrected after review]**

- [ ] **Step 1: Failing tests** (fake clock, two caches as two instances): `test_other_instance_sees_a_publish_after_30s` (29 s old, 30 s new); `test_commit_during_load_reloads`; `test_invalidate_during_load_is_not_overwritten`; `test_version_read_failure_keeps_last_value`; `test_empty_boundaries_still_refuse` (`EmptyGradeBoundaryStoreError`); `test_script_write_invalidates` for each of the three modules.
- [ ] **Step 2:** Run; expected: `ImportError`. **Step 3:** Implement. **Step 4:** Run plus `tests/test_loader_cache.py tests/test_grade_boundaries_db.py tests/test_topics.py`; expected: pass. **Step 5: Commit** `fix(reference): keep every process cache in step with the database`

### Task 4: Registry core, boundaries, exam dates, catalogue

**Files:** Create `types.py`, `canonical.py`, `limits.py`, `registry.py`, `datasets/{boundaries,exam_dates,catalogue}.py`, `tests/test_reference_datasets.py`. Modify `scripts/ingest_thresholds.py`, `lemely/db/exam_calendar_repo.py`, `lemely/db/seed.py` (D5 skip and counts: `components_protected`, `options_protected`, `IngestResult.protected`), plus their tests.

**Produces:** `REGISTRY: dict[DatasetId, Dataset]`. Validation values:
- Boundaries: `1 ≤ mark ≤ max_mark`, `max_mark > 0`; a better grade never below a worse one (equal is a warning); no A\* on a component; at least one grade; `source_url` https; `verified=true` refused for a `ciegt.pooruli.com` source; options need non-empty `component_numbers`.
- Exam dates: zone in `1`–`6`/`uk`; date within the session's calendar year; `source` an https URL on `cambridgeinternational.org` or a subdomain (exact host match, no credentials or port). Only new or edited rows are checked.
- Catalogue: parent exists live or in the same change; no topic cycle; subject `code` immutable; deactivation warns with the count of active enrolments; D9.
- Apply order: subjects, papers, topics parent-first, then the rest; deletes run in reverse. Inserts carry no `ON CONFLICT`; a unique violation becomes `rows_changed`. Ingest skips use a predicate evaluated under the row lock (`ON CONFLICT … WHERE admin_changeset_id IS NULL`; `SELECT … FOR UPDATE` in the exam-date and seed paths).

- [ ] **Step 1: Failing tests.** For each kind (component, option, exam date, subject, syllabus paper, topic): `test_apply_then_restore_returns_the_exact_state` for add, change and delete, owner included. Each validation rule gets one accepted and one refused case. `test_canonical_hash_is_stable_across_a_jsonb_round_trip`; `test_null_zone_date_is_locked`; `test_topic_delete_with_outside_child_is_refused` and no child row is lost; `test_subject_delete_is_refused`. Writers: `test_ingest_skips_admin_row_and_updates_the_rest` (thresholds, options, dates); `test_seed_does_not_reactivate_an_admin_deactivated_subject`.
- [ ] **Step 2:** Run; expected: `ImportError`. **Step 3:** Implement. **Step 4:** Run plus `tests/test_ingest_thresholds.py tests/test_ingest_exam_dates.py tests/test_seed.py`; expected: pass. **Step 5: Commit** `feat(admin): add the boundary, date and catalogue datasets`

### Task 5: Mark schemes and corpus files datasets

**Files:** Create `datasets/{mark_schemes,corpus_files}.py`, `tests/test_reference_mark_schemes.py`, `tests/test_reference_corpus_rows.py`.

**Rules:** Mark-scheme key is the full `PaperIdentity` with a non-null year; payload parses as the stored `MarkScheme`, its metadata identity equals the key, and `metadata.maximum_mark` equals both `maximum_mark` and the syllabus paper's `total_marks` when known (warning when unknown). The subject must exist before `resolve_paper` is called. Update and delete carry `WHERE provenance LIKE 'corpus:%' OR provenance LIKE 'admin:%'` and `source_document IS NULL`; a row count other than expected becomes `protected_row`. `source_document` is never written. Corpus rows: only `kind`, `paper`, `sourceUrl`, `filename` are editable; `sha256`, `bytes`, `contentType`, `pages` must equal a verified upload; deleting a row never deletes an object.

- [ ] **Step 1: Failing tests.** Apply/restore round trip for both. `test_protected` for provenance NULL, `teacher_upload:deterministic`, `question_bank`, and `corpus:x` with a `source_document`: publish, delete and restore all refused, row byte-identical. `test_teacher_upload_racing_a_publish_wins` (two connections, both orders): the final row is the teacher's, and the publish either 409s or finished first and can no longer be rolled back. `test_store_corpus_never_overwrites_admin`. `test_corpus_row_without_verified_upload_is_refused`; `test_corpus_immutable_fields`; `test_missing_object_blocks_publish`.
- [ ] **Step 2:** Run; expected: `ImportError`. **Step 3:** Implement. **Step 4:** Run plus `tests/test_scheme_corpus_repo.py tests/test_ingest_scheme_corpus.py`; expected: pass. **Step 5: Commit** `feat(admin): add the mark scheme and corpus file datasets`

### Task 6: Drafts, import, publish, rollback

**Files:** Create `lemely/reference_admin/{drafts,imports,changesets}.py`, `tests/test_reference_drafts.py`, `tests/test_reference_imports.py`, `tests/test_reference_changesets.py`. Modify `scripts/ingest_thresholds.py`, `lemely/db/{exam_calendar_repo,scheme_corpus_repo}.py` (D19, with `lemely/reference_admin/guards.py`).

**Produces:** `save_draft(session, *, dataset, op, key, payload, base_sha256, draft_revision, origin, admin_id, import_id=None, upload_id=None) -> DraftView`; `discard_draft(session, *, draft_id, revision, admin_id) -> None`; `preview_import(session, *, dataset, format, content) -> ImportPreview`; `commit_import(…, preview_sha256, admin_id) -> ImportResult`; `publish(sm, *, request_id, drafts, reason, admin_id) -> ChangesetView`; `rollback(sm, *, changeset_id, request_id, reason, admin_id) -> ChangesetView`; `guards.removed_by_admin(session, dataset, keys) -> set[str]`; `guards.lock_reference(session, *, shared: bool) -> None`.

**Draft rules:** the first save must carry the live `state_sha256` (`null` = absent) or gets `row_changed`. A later save must carry `draftRevision` or gets `draft_exists`; a wrong one gets `draft_changed`. Saving never moves `base_sha256`: a stale draft must be discarded and redone from the current row. A payload equal to live is refused (422).
**Import rules:** CSV or JSON, UTF-8 (BOM accepted), strict known columns, mark schemes JSON only. All or nothing; a duplicate key in the file, or another pending draft on a key, is a row issue. Import never deletes rows it does not mention. `previewSha256` covers the content and every target row's live hash; any change gives `preview_stale`. An empty CSV cell is null, never "keep".

**Publish, in one READ COMMITTED transaction** (rollback is the same from step 3, with `after` as the expected state):
1. `SET LOCAL lock_timeout='5s'`; `lock_reference(shared=False)` (advisory transaction lock).
2. `request_id` already used: same `request_sha256` returns the stored changeset, different gives `request_reused`.
3. Lock drafts in id order; check pending, revision and count. Lock live rows in `(dataset, key_id)` order.
4. Collect **all** of: stale (`state_sha256` ≠ `base_sha256`), protected, invalid. Any error aborts.
5. Insert the changeset, apply, re-read `after`, insert change rows, mark drafts published, write the audit row, commit.

Unique violation → `rows_changed`; foreign-key violation → `has_dependents`; lock timeout, deadlock or serialization failure → `busy_retry`. An empty reason becomes a generated sentence.

- [ ] **Step 1: Failing tests.** Drafts: each rule above. Import: each rule, plus 5,001 rows → 422 and `=HYPERLINK` text stored as text. Publish: `test_stale_draft_aborts_everything_and_lists_all`; `test_fault_after_each_step_leaves_nothing` (raise after apply, change rows, drafts, audit: rows, drafts, changesets, audit and version unchanged); `test_two_publishes_of_one_draft_apply_once`; `test_two_admins_add_the_same_key`; `test_lost_response_retry_returns_the_same_changeset`; `test_mixed_datasets_publish_subject_before_its_papers`. Rollback: exact prior state, owner included; `test_later_edit_blocks_whole_rollback`; `test_second_rollback_is_refused`; `test_rollback_of_rollback_restores`; `test_teacher_row_blocks_rollback`. Writers: `test_ingest_does_not_resurrect_a_removed_row` and the two-connection race, both orders. Every mutation writes exactly one audit row with keys and hashes only.
- [ ] **Step 2:** Run; expected: `ImportError`. **Step 3:** Implement. **Step 4:** Run; expected: pass. **Step 5: Commit** `feat(admin): draft, import, publish and roll back reference data`

### Task 7: Read API, coverage, export, routes

**Files:** Create `lemely/reference_admin/{coverage,export}.py`, `lemely/web/routers/admin_reference.py`, `lemely/web/schemas_admin_reference.py`, `tests/test_web_admin_reference.py`, `tests/test_reference_coverage.py`. Modify `lemely/web/app.py` (router only; body limits are enforced in the router's `_writer` dependency, which reads the body after the gate and answers 413 `too_large`), `tests/test_authz_matrix_complete.py`.

**Coverage:** last five calendar years plus the current one. Expected components = the subject-session's `papers` rows, else one row per `syllabus_papers` number. Inactive subject, no syllabus papers and no `papers`, or a Feb/Mar session with no `papers` and no row in any dataset → `not_offered`. Otherwise before the D15 date → `not_expected`; complete live → `loaded`; complete with pending drafts → `ready`; else `missing`. `coveragePct` counts only loaded/(loaded+ready+missing).
**Export:** server-side cursor, live rows only, stable key order. CSV cells starting with `= + - @` tab or CR get a leading `'`, which the importer removes; the filename is fixed ASCII. Fixed sort columns and bound parameters only; `q` escapes `%` and `_`.

- [ ] **Step 1: Failing tests.** Each coverage state, with the clock on both sides of each D15 date. `test_export_import_round_trip_is_unchanged` per dataset, CSV and JSON. `test_every_write_is_409_outside_staging` parametrized over **every** "S" route with `environment` production and None, asserting zero DB and storage calls. `test_non_admin_and_demoted_admin_are_403_even_in_production`. `test_rows_page_is_stable_with_equal_sort_values`; `test_rows_list_omits_mark_scheme_payload`; `test_question_papers_rows_is_404_dataset_unavailable`; `test_oversized_body_is_413`; `test_responses_are_no_store`.
- [ ] **Step 2:** Run; expected: 404s. **Step 3:** Implement. **Step 4:** Run plus the authz matrix; expected: pass. **Step 5: Commit** `feat(admin): serve reference rows, coverage, export and drafts`

### Task 8: Corpus bucket and storage

**Files:** Modify `lemely/io/{storage,storage_gcs,storage_local}.py`, `lemely/runtime/config.py` (`corpus_bucket`, default `lemely-corpus`; `corpus_uploads_bucket`, default `lemely-corpus-uploads`), `lemely/web/deps.py`, `scripts/gcp-bootstrap.sh`, `.github/workflows/deploy.yml`, `tests/storage_fakes.py`. Create `scripts/gcs-corpus-uploads-{lifecycle,cors}.json`, `tests/test_corpus_storage.py`, `tests/test_deploy_corpus_bucket.py`.

**Produces** a separate `CorpusStore` protocol, so `StorageBackend` users are untouched:
```python
def start_upload(self, path: str, *, size: int, content_type: str, origin: str | None) -> str: ...  # resumable session, if_generation_match=0
def stat(self, path: str) -> ObjectStat | None: ...                     # generation, size, crc32c
def download_to(self, path: str, dest: BinaryIO, *, generation: int, max_bytes: int) -> str: ...  # sha256, counted while streaming
def promote(self, src: str, dest: str, *, generation: int) -> bool: ...  # rewrite loop: source generation pinned, dest if_generation_match=0; False = dest exists
def discard(self, path: str, *, generation: int) -> None: ...           # uploads bucket only; there is no delete for the corpus bucket
def signed_read(self, path: str, *, filename: str, content_type: str) -> str: ...  # attachment, 300 s
```
Generalise the evidence bucket's privacy and owner check to the corpus bucket (D20): placeholder name refused, public access prevention, uniform access, owning project number, checked at first use; deploy.yml verifies it as it does for evidence. Apply the check to both buckets. Bootstrap creates both per environment with the D21 roles (deploy account: `legacyBucketReader` on each), D11 lifecycle, the one-year unlocked retention policy, and CORS on the **staging uploads bucket only**: origin `https://admin.lemelyig.com`, methods PUT and POST, header `Content-Type`. Re-running bootstrap is idempotent and never shortens, removes or locks a retention policy.

- [ ] **Step 1: Failing tests.** `test_promote_never_overwrites`; `test_promote_pins_the_source_generation`; `test_discard_only_touches_the_uploads_bucket`; `test_bootstrap_gives_no_delete_role_on_the_corpus_bucket`; `test_same_bucket_for_both_is_refused`; `test_download_stops_past_max_bytes`; `test_placeholder_public_or_foreign_bucket_is_refused`; `test_other_buckets_work_when_corpus_is_refused`; `test_signed_read_is_attachment_with_safe_filename` (quotes, CRLF, non-ASCII); local path traversal refused. Deploy: bootstrap and deploy.yml derive the same name per environment; lifecycle only on the uploads bucket; retention only on the corpus bucket; no CORS on production or on either corpus bucket.
- [ ] **Step 2:** Run; expected: `ImportError`. **Step 3:** Implement. **Step 4:** Run plus `tests/test_storage_*.py tests/test_deploy_evidence_bucket.py`; expected: pass. **Step 5: Commit** `feat(storage): add the private corpus bucket`

### Task 9: Upload, verify, finalize, read

**Files:** Create `lemely/io/corpus_verify.py`, `lemely/reference_admin/uploads.py`, `lemely/web/routers/admin_corpus.py`, `tests/test_corpus_verify.py`, `tests/test_web_admin_corpus.py`. Modify `lemely/web/app.py`, the authz matrix.

**Produces:** `verify_file(path: Path, *, content_type: str) -> FileFacts(pages: int | None)` raising `CorpusFileRejected(code)`; `create_upload`, `finalize_upload`. With the `local` backend only, `PUT …/uploads/{id}/content` (streamed, bounded, 404 on gcs) stands in for GCS.

**Finalize** (budget 110 s end to end; a lost response is retried on the same upload id, and a lost response must never reject a good file):
1. Same environment, not expired, and the caller is the creator, else 404. Compare-and-set `open → verifying` with a 5 min lease; a live lease → `busy_retry`; `verified` returns its draft. One finalize at a time per process (2 GiB instance).
2. `stat`; a wrong size is rejected. Store the generation; stream that generation to a temp file, hashing and counting.
3. Hash mismatch or a failed check: `discard` that generation, status `rejected`, 422.
4. `verify_file` by content, not filename: magic must match the declared type. **PDF** opened by path in `EXTRACTION_WORKER` (target style of `lemely/io/scheme_parse.py`), 60 s, not encrypted, 1–500 pages, nothing rendered. **ZIP:** refused under any declared type (`zip_not_accepted`, D12); nothing ZIP-specific is parsed. PNG/JPEG: header only, existing pixel caps. CSV: UTF-8, no NUL. MP3: frame or ID3 header.
5. `promote`. When it returns False, the existing object must match size and re-hashed SHA-256, otherwise 409 `object_conflict` and nothing is deleted.
6. One transaction: status `verified`, facts, draft (`upload_id`), audit. Then `discard` the quarantine copy; failure there is only logged.

A sandbox timeout or storage outage returns the attempt to `open` (503, retry), never `rejected`. `exists` needs both a verified upload row and the object; it copies those facts into a new verified attempt.

- [ ] **Step 1: Failing tests.** Every reject rule with a minimal file (`%PDF` polyglot renamed `.png`, encrypted PDF, 501 pages, a ZIP under every declared type). `test_object_replaced_between_stat_and_download`; `test_object_replaced_before_promote`; `test_bad_attempt_never_deletes_the_good_canonical_object`; `test_concurrent_finalize_creates_one_draft`; `test_crash_after_promote_then_retry_succeeds`; `test_expired_lease_is_taken_over`; `test_sandbox_timeout_is_retryable`; `test_other_admins_attempt_is_404`; `test_link_works_in_production_and_start_does_not`; `test_upload_url_is_not_logged_or_audited`.
- [ ] **Step 2:** Run; expected: `ImportError`. **Step 3:** Implement. **Step 4:** Run; expected: pass. **Step 5: Commit** `feat(admin): verify corpus uploads before they become immutable`

### Task 10: CSP, client and browser upload

**Files:** Modify `web/public/_headers` (append the admin host block: `! Content-Security-Policy`, then the full policy with D13's `connect-src 'self' https://storage.googleapis.com/upload/`), `web/tests/unit/{headers,headerParity}.test.ts`. Create `web/src/lib/{adminReference,corpusUpload,corpusFilename,zipEntries}.ts` and their unit tests.

**Produces:** typed calls through `api.ts` (environment fixed at call start); `parseCorpusFilename(name: string): PaperGuess | null` (`0580_s24_qp_22.pdf` → 0580, May/June 2024, question_paper, paper 2 variant 2); `readZipEntries(file: File, limits): AsyncGenerator<File>` with native `DecompressionStream("deflate-raw")`, counting real output bytes; `uploadCorpusFile(file, {signal, onProgress})`: hash, create, PUT (8 MiB chunks, resume with `Content-Range: bytes */N`), finalize. Uploads run two at a time and send no token or cookie to GCS.

- [ ] **Step 1: Failing tests.** Only the admin block has the new `connect-src`, and differs from the public policy in nothing else; every line ≤ 2,000 characters; parser table including specimen and unknown names (null, never a guess); ZIP with a lying size stops at the limit; a PUT carries no `Authorization` and `credentials: "omit"`; abort stops before finalize; a non-`https://storage.googleapis.com/upload/` URL is refused on gcs.
- [ ] **Step 2:** Run; expected: fail. **Step 3:** Implement. **Step 4:** Run; expected: pass. **Step 5: Commit** `feat(admin): add the corpus upload client and its CSP`

### Task 11: Reference data screen, read side

**Files:** Create `web/src/portals/admin/screens/reference/{ReferenceData,DatasetTabs,RowsTable,CoverageGrid,HistoryList,ChangesetSheet,ReferenceFilterMenu,ReferenceSortMenu}.tsx`, `referenceModel.ts`; tests `web/tests/unit/adminReference*.test.ts`. Modify `web/src/portals/admin/data.ts` (`{to:"/platform/reference", label:"Reference data"}` only), `web/src/portals/admin/index.tsx`, `web/src/routes.tsx`, `adminRoutes.test.ts`, `navigation.test.ts`.

Filters, sort, page and view live in the URL; saved views in localStorage hold filters only, never row data. Menus follow the review screen's `FilterMenu`/`SortMenu` patterns. Question papers tab says "Not loaded yet". Compare with mock `v7-01-staging.png` and `v7-03-prod.png`; the Anomalies view, live-in-production strip and "New release" button wait for PRs 3–4.

- [ ] **Step 1: Failing tests.** Production markup has no edit, import, upload, publish or rollback control, and `writable:false` in staging hides them too; URL ↔ filter round trip; bad params fall back; each coverage state has text, not only colour; loading, empty and error states; nav holds exactly one new item.
- [ ] **Step 2:** Run; expected: fail. **Step 3:** Implement. **Step 4:** Run; expected: pass. **Step 5: Commit** `feat(admin): show reference data, coverage and history`

### Task 12: Reference data screen, staging editing

**Files:** Create in `screens/reference/`: `{RowEditor,ImportDialog,ReviewSheet,UploadPanel,ConflictNotice}.tsx`, `useArm.ts`, `draftModel.ts`; tests. Modify `web/src/lib/adminEnvSwitch.ts`, `web/src/portals/admin/environment/useEnvSwitch.ts`.

**Produces:** `registerUnsaved(check: () => boolean): () => void`; `switchAdminEnv` also returns `"unsaved"` before any animation or state change. Publish, discard and rollback use click-again (`useArm`). `requestId` is created when the review opens and kept across retries until an answer arrives.

- [ ] **Step 1: Failing tests.** `switch is refused with an unsaved edit or a running upload`, toast "Save or discard your changes, then switch."; a background refetch never replaces form values or `baseSha256`; `row_changed` keeps the typed values beside the current row and offers no overwrite button; a stale draft cannot be selected for publish; a timed-out publish retries with the same `requestId`; bulk upload creates nothing until matches are confirmed, and an unmatched file needs a paper or an explicit "no paper"; arm resets after 4 s, on blur and when the selection changes.
- [ ] **Step 2:** Run; expected: fail. **Step 3:** Implement. **Step 4:** Run; expected: pass. **Step 5: Commit** `feat(admin): edit, import, upload and publish in staging`

### Task 13: Docs and full gate

**Files:** Modify `docs/deployment.md`, `docs/ci-cd.md`, `docs/superpowers/specs/2026-11-29-admin-console-design.md` (mark D1–D21 **[corrected]**).

- [ ] **Step 1:** Playwright at `http://admin.localhost:5173`, API mocked per environment: 1440/1024/390, light and dark, both environments, editor, conflict, review, upload. Assert axe clean, keyboard-only publish, no horizontal overflow at 390. One unmocked run against the local backend: add → publish → roll back; upload → publish → open.
- [ ] **Step 2:** `npx tsc -b && npx oxlint && npx vitest run && npm run build && npm run check:bundle && npm run check:native`; full pytest; `ruff check . && ruff format --check .`; `alembic heads` prints one line. Expected: all pass.
- [ ] **Step 3:** `graphify update .`, then an important review of the whole branch (scope: authorization and fail-closed writes, lost updates and atomicity, teacher-upload protection, upload trust boundary, migration and lock safety).
- [ ] **Step 4: Commit** `docs: document reference data and the corpus bucket`

---

## User-only steps

1. Run `scripts/gcp-bootstrap.sh` before the first deploy (two buckets per environment, retention, staging CORS).
2. After the staging deploy: upload one PDF, publish, open it, and confirm in DevTools that the admin document's CSP has the new `connect-src` and `lemelyig.com` does not.
3. Keep "Load reference data" for production until PR 3; its runs change production without a changeset.

## Open risks

- Cloudflare's proxy timeout (planned as 125 s), not Cloud Run's 300 s, bounds finalize. Design for 110 s: the response may be lost while the server finishes, so the client polls/retries finalize on the same upload id and a `verified` attempt returns its draft. Measure 100 MiB in staging before the bulk seed.
- A verified file is structurally bounded, not malware-scanned. Links always download and go only to admins.
- A publish waits up to 5 s for a running ingest, then says busy.
- The one-year retention is unlocked, so a project owner can still remove it.
- Two admins share one draft per row. The second sees the first's draft and edits it under its revision.
