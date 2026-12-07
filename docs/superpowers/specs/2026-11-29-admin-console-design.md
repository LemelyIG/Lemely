# Admin console: reference data, releases, automations

Date: 2026-11-29 · Status: approved · Mock: v7 (artifact `iorprato5ix25iwletpn7qllua`)

> Corrected 2026-11-30 against origin/develop `a5465232` while planning PR 1.
> Corrected passages are marked **[corrected]**. The phase-specific plans define
> the delivery contracts for reference data, releases and automations.
> Corrected again 2026-12-04 when releases shipped (phase 3): passages marked
> **[corrected]** (Rn) follow decision Rn of the releases plan
> (`2026-12-01-admin-releases.md`) and its owner decisions of 1 Dec 2026.

## Goal

Platform admins manage every reference dataset (grade boundaries, mark schemes,
exam dates, catalogue, and later question papers) from one console at
`admin.lemelyig.com`. That console switches between staging and production.
Day-to-day reference-data work happens in the console. The first admin in each
environment is provisioned through GitHub Actions. Automations prepare staging
drafts for review. Admins publish drafts to staging, promote reviewed releases
to production, and can roll releases back.

## Decisions (agreed)

| Topic | Decision |
|---|---|
| Hosting | New Worker env `admin` on `admin.lemelyig.com`. It serves the existing SPA build and proxies `/api/staging/*` and `/api/production/*`. Bare `/api/*` returns 404. |
| Sessions | One login per environment, kept in separate storage keys. Each backend still accepts only its own tokens. |
| Production writes | Only through a release (or a rollback). Drafts and direct edits exist in staging only. |
| Release transport | Browser-mediated. The console exports a bundle from staging with the staging login, then uploads it to production with the production login, in chunks. Production validates the bundle, snapshots the rows it will change, and applies everything in one transaction. |
| Automations | Jobs start disabled. Cloud Scheduler calls the staging backend every minute to pick up due jobs and manual runs. Data-changing jobs prepare drafts for human review. Alerts appear in the Automations screen and go to `alerts@lemelyig.com`. |
| Confirmation tiers | Undo toast → click-again arm → re-auth (10 min) + read-then-confirm (3 s unlock) + 10 s cancel window. The final tier applies to production releases and rollbacks. |
| Rollback | All-or-nothing by default. After previewing blocked rows, an admin may explicitly keep those rows and roll back the rest. |
| Audit | Reuses develop's `admin_audit_log` table (migration 0057). The ORM model is identical to PR #383's `AdminAuditLog`; whichever PR lands second drops its copy. |
| Question papers | Registered as a dataset slot showing "Not loaded yet" until its metadata table exists. The files themselves are handled by the corpus-files dataset below. |
| Corpus files | Every corpus file is stored in a per-environment GCS corpus bucket and named by its content hash: question papers, mark schemes, inserts and extra files, and copies of source PDFs. A release copies files using short-lived signed links. Production downloads them itself, and there's no standing access between environments. |
| Theme | Light/dark stays a user preference. Production keeps the faint red tint and the striped danger bar. |
| Order | The data PR (exam zones as `0062`, corpus loader, workflow) lands first. The admin work branches from it. |

## Architecture

```
browser (admin.lemelyig.com)
  ├─ /api/staging/*     ─► Worker admin ─► Cloud Run staging    ─► Supabase staging
  └─ /api/production/*  ─► Worker admin ─► Cloud Run production ─► Supabase production
Cloud Scheduler (every minute) ─► canonical staging Cloud Run URL /api/internal/automations/tick
```

Both backends run the same code. **[corrected]** No `settings.environment` exists
on develop. PR 1 does not need one; PR 2 adds it, set explicitly per environment
by `deploy.yml`. Behaviour that differs by environment keys off it:

- **[corrected]** (plan D1) `LEMELY_ENVIRONMENT` is `staging`, `production` or
  unset. Writes need `staging` *and*, on Cloud Run, `K_SERVICE` equal to
  `lemely-backend-staging`. Unset, production, a mismatch or a misspelt value is
  read only: a misspelt value is treated as unset with one `environment_unknown`
  warning and never fails boot. The gate trusts the label only, so staging's
  database URL must never point at the production database.
- Drafts, publishing and automations are staging-only. On production they return
  409 `edit_in_staging`.
- Release apply is production-only.

### Worker (`web/worker/admin.ts`, `web/worker/proxy.ts`, `web/wrangler.jsonc`) **[corrected]**

- New env `admin`, with vars `STAGING_BACKEND_URL`, `PRODUCTION_BACKEND_URL`,
  `ACCESS_TEAM_DOMAIN` and `ACCESS_AUD`. **[corrected]** No edge secrets: the
  edge guard (`lemely/web/edge.py`) covers only the public waitlist routes, which
  the console does not use. The Worker still deletes any `X-Lemely-Edge-Secret`
  a client sends. **[corrected]** (A1–A3) `AUTOMATION_SECRET` belongs to staging
  Cloud Run and Cloud Scheduler. The admin Worker does not hold it.
- A pure function `resolveAdminTarget(pathname, env)` maps
  `^/api/(staging|production)(/.*)?$` to `{backend, env, path:/api$2}`. Any
  other `/api/*` or `/tutors*` path returns 404. Public caching is off.
  **[corrected]** The SPA redirects `/` to `/platform` on the admin host: assets
  are served before the Worker, and `tests/test_deploy_headers.py` forbids a
  per-env `assets` override.
- **[corrected]** The admin Worker is its own entry point (`web/worker/admin.ts`),
  so no public Worker can ever run the two-backend proxy. `workers_dev` and
  `preview_urls` are off, so Access cannot be bypassed by another hostname.
- **[corrected]** The admin Worker returns 404 for `/api/{env}/internal/*`,
  including encoded and doubled-slash spellings. The public Workers still forward
  internal routes. Cloud Scheduler targets the canonical Cloud Run URL for the
  waitlist digest, flashcard generation and the staging automation tick. Each
  checks its own `X-Cron-Secret`. The public Worker block follows verification of
  the deployed scheduler targets.
- Cloudflare Access protects the hostname. This is a one-time setup, documented
  in `docs/deployment.md`.
- **[corrected]** The Worker also verifies Access itself before proxying
  (`web/worker/accessJwt.ts`): the `Cf-Access-Jwt-Assertion` header only, RS256,
  signed by the team's current keys, with the right issuer, audience and expiry.
  A missing or invalid token is a 403; unset or malformed Access vars, or no
  usable signing key, is a 503. No upstream request is made in either case.
- **[corrected]** A backend redirect is never followed. Its `Location` is
  rewritten to `/api/{env}/…` when it stays under that backend's `/api/`, and
  dropped otherwise. A failed upstream request is a fixed 502.
- `deploy.yml` gets a `deploy-admin` job. **[corrected]** It runs after either
  environment's smoke test, only when the push changed admin files (any manual run
  deploys), in one concurrency group so the two runs never overlap. It
  reads both Cloud Run URLs (gcloud describe on both services) and runs
  `wrangler deploy --env admin`. **[corrected]** It first refuses to run unless
  the repository variables `CLOUDFLARE_ACCESS_TEAM_DOMAIN` and
  `ADMIN_ACCESS_AUD` are well formed and Cloudflare's API confirms that audience
  belongs to a self-hosted application for `admin.lemelyig.com`. It ends by
  requiring the Access login redirect on `/`, `/api/staging/health` and
  `/api/production/health`. The job is
  gated by the repository variable `ADMIN_CONSOLE_ENABLED`.

### Frontend environment layer

- `web/src/lib/adminEnv.ts`:
  - `isAdminHost()`.
  - `getAdminEnv()` / `setAdminEnv(env)`, kept in memory and in **sessionStorage**
    under `lemely.admin.env` **[corrected]**. localStorage is shared by tabs, so a
    tab showing staging could silently start writing to production. New tabs
    start in staging.
  - `apiBase(env?)`, which returns `/api/${env}` on the admin host and `/api`
    elsewhere.
- `web/src/lib/api.ts`: all five uses of `BASE` call `apiBase()`. `request()`
  accepts an optional `env` override so the console can read the other
  environment's summary. Every request fixes its environment once at the start
  and uses it for URL, token, refresh and replay **[corrected]**. `refreshInFlight` becomes a `Map<env, Promise>`.
- `web/src/lib/auth/storage.ts`: on the admin host the session key becomes
  `lemely.session.<env>`, and the expired flag is split the same way.
  `deviceId` stays shared. Sign-out clears both sessions.
- **[corrected]** `web/public/shell-init.js` and `useTheme.ts` read
  `lemely.session` to decide signed-in theming. Both must accept the two env keys,
  and the theme must not change on a switch.
- React Query: one `QueryClient` per environment. The provider is keyed by env,
  so data can't leak between environments. The persisted offline cache is off on
  the admin host. A switch cancels the old client's queries (a retry would
  otherwise fetch from the new environment) and is refused while a mutation is in
  flight **[corrected]**.
- **[corrected]** Push, widget, file-handler and service-worker registration are
  all skipped on the admin host.
- Switching to an environment with no session shows that environment's sign-in
  inline, labelled with the environment.

## Data model (staging and production, migration `reference_admin`, number picked at implementation time)

- `reference_changesets`:
  - Columns: `id uuid`, `kind` (publish | release | rollback | automation),
    `label` (`R-0004` for releases, from a sequence), `datasets text[]`,
    `summary jsonb` (added/changed/removed per dataset), `created_by uuid null`
    (null for automations), `automation_run_id null`,
    `rolled_back_by uuid null`, `reverts_id uuid null`, `created_at`.
  - **[corrected]** (plan D3) No `rolled_back_by` column: it is derived from the
    rollback whose `reverts_id` names the changeset, and `reverts_id` is unique,
    so a changeset is reverted at most once. Each changeset also carries a unique
    `request_id`, so a retried publish is not applied twice.
  - A release's status (live, rolled back or superseded) is derived, not stored.
- `reference_change_rows`: `changeset_id`, `dataset`, `natural_key jsonb`,
  `before jsonb null` (null means the row didn't exist), `after jsonb null`
  (null means the row was deleted). This table is the rollback snapshot.
- `reference_drafts` (used in staging only):
  - Columns: `id`, `dataset`, `natural_key jsonb`, `op` (upsert | delete),
    `payload jsonb`, `origin` (admin | import | automation:<job> | anomaly_fix),
    `created_by`, `created_at`, `status` (pending | published | discarded),
    `changeset_id null`.
  - Partial unique index on (dataset, natural_key) where status = pending, so
    there is at most one pending draft per row.
  - **[corrected]** (plan D4) Each draft also stores `base_sha256` (the live row
    it was made from) and a `revision` that every edit bumps; publish names each
    draft with the revision the admin reviewed and is refused (409) when either
    moved.
- `release_uploads` (used in production only): `release_id`, `seq`, `dataset`,
  `rows jsonb`, `sha256`, `created_by`, `created_at`. Rows are purged after
  commit, or after 24 h.
  - **[corrected]** (migration `0068_reference_release`) Three tables instead:
    `release_transfers` (`direction` outgoing for a staging bundle, incoming for a
    production transfer; `manifest jsonb`, `manifest_sha256`, `status` open |
    committed | abandoned, `changeset_id`, `created_by` SET NULL on purge,
    `expires_at` 24 h), `release_chunks` (`transfer_id`, `dataset`, `seq`,
    `body bytea` ≤ 4 MiB, `sha256`) and `release_files` (`transfer_id`,
    `sha256`, `upload_id`, `status` needed | staged | promoted, `error`, plus the
    staged file's facts). Chunks are deleted on commit and with expired
    transfers; a committed transfer is kept, without chunks, as the release's
    record.
  - **[corrected]** (R11, R24) `reference_changesets` gains `release_no int
    unique` (set exactly when `kind = 'release'`; `R-NNNN` is formatted from it,
    `max + 1` under the exclusive reference lock, not a sequence), `source jsonb`
    (manifest hash, bundle id, staging `referenceVersion`, `previewSha256`) and
    `kept jsonb` (rows a `keepBlocked` rollback left alone). A release's
    `request_id`/`request_sha256` are the transfer id and `previewSha256`.
    Released corpus rows get `origin = 'release'`.
- **[corrected]** `reference_anomaly_acks` stores the row key, finding fingerprint,
  admin, reason and timestamp. A changed finding can surface again.
- **[corrected]** `automation_jobs` stores scheduling, revision, failure count
  and cursor for all six jobs. The migration seeds every job disabled.
- **[corrected]** `automation_runs` stores the trigger, status, step, attempts,
  cursor, lease, summary and timestamps. `automation_run_steps` stores individual
  step results. Drafts link to the run that created them. Closed runs are kept
  two years (they feed the audit log as System entries); their step results are
  dropped after 90 days.
- `source_link_checks` and `corpus_object_checks` store the latest observations.
  `anomaly_scan_fingerprints` stores the current unmarked high findings for
  comparison on the next scan.
- `admin_alerts` stores open and resolved alerts. `admin_alert_emails` records
  claimed batches and their send status.
- `corpus_files`:
  - Columns: `sha256 text pk`, `kind` (question_paper | mark_scheme | insert |
    source_pdf | other), `paper_id uuid null` (FK papers),
    `source_url text null`, `filename`, `content_type`, `bytes`, `pages int null`,
    `uploaded_by uuid null`, `origin` (admin | automation:<job>), `created_at`.
  - The object lives at `gs://<corpus-bucket>/sha256/<aa>/<sha256>`. Objects are
    immutable and never overwritten.
  - Index on (kind, paper_id).
- `reference_version`: a single row with a bigint that every changeset bumps.
  The per-process grade-boundary cache re-reads it at most every 30 s and drops
  stale entries. This fixes today's gap where `invalidate_reference_cache()`
  only clears one Cloud Run instance. **[corrected]** (plan D14) Deferred
  triggers on the watched tables bump it on every commit, whoever writes (console,
  script or SQL), and all three process caches follow it: grade boundaries,
  paper timing and syllabus topics.

## Dataset registry (`lemely/reference_admin/`)

`datasets.py` defines `Dataset` with:

- `id`, `label`, `schema_version`, and `key(row)`.
- `list(filters, sort, page)`, `coverage()`, `export(keys | all)`,
  `validate(rows) -> issues`, and `apply(session, rows) -> list[ChangeRow]`.

Implementations:

| Dataset | Tables | Key | Validation |
|---|---|---|---|
| grade_boundaries | `component_thresholds` (+ `option_thresholds`) | board, subject, session, paper, variant | grades monotonic, ≤ max_mark, max_mark > 0, `source_url` https |
| mark_schemes | `mark_schemes` via paper identity (resolved with `resolve_paper`) | paper identity | payload parses, total = `maximum_mark`. Rows whose provenance isn't `corpus:`/`admin:` (teacher uploads) are never overwritten. |
| exam_dates | `exam_dates` | subject, session, variant, zone | zone in 1–6/uk (never null), official Cambridge source URL, real date |
| catalogue | `subjects`, `syllabus_papers`, `subject_topics` | code / (subject, paper) / (subject, topic) | parent exists; deactivating a subject warns about enrolled students |
| corpus_files | `corpus_files` + corpus bucket object | sha256 | the object exists and its hash matches; content type allowed (pdf, png, jpg, mp3, csv; **[corrected]** no zip, plan D12); ≤ 100 MiB; a PDF has 1–500 pages; `paper_id` resolves when set |
| question_papers | slot only, `available=false` (it lists `corpus_files` of kind question_paper once its metadata table exists) | n/a | n/a |

`schema_version` belongs to each dataset, not to alembic. A release is refused
only when the bundle's version differs from production's version for that
dataset. Unrelated migration drift doesn't block releases.

## API (router `lemely/web/routers/admin_reference.py`, `platform_admin`)

All paths are under `/api/admin/reference`.

- `GET /summary`: per dataset, counts, coverage %, gaps, pending drafts, and
  open anomalies by severity. Also the environment name, alembic revision, and
  the latest live release.
- `GET /{dataset}/rows`: filters (subject, session, status, source, q), sort,
  page.
- `GET /{dataset}/coverage`: subject × session cells (loaded, ready, missing,
  not expected yet, not offered). Expected sessions come from `papers` and
  `syllabus_papers`.
- `GET /{dataset}/export?format=csv|json`.
- `GET /anomalies` lists findings for the current environment. In staging,
  `includeAcked=true` includes findings marked expected. `POST /anomalies/ack`
  marks a finding expected, and `DELETE /anomalies/ack/{id}` removes the mark.
  Both actions are staging-only.
- Staging only:
  - `POST /{dataset}/drafts` (add, edit or delete)
  - `POST /{dataset}/import` (CSV/JSON upload, validated into drafts, row-level
    errors returned)
  - `GET /drafts`, `DELETE /drafts/{id}`
  - `POST /publish {draft_ids, reason?}`, which creates a changeset of kind
    publish. **[corrected]** (plan D4) The body is
    `{requestId, drafts: [{id, revision}], reason?}`, 1 to 2,000 drafts per
    publish; a stale revision is 409.
- `GET /changesets` (history) and `GET /changesets/{id}` (rows, paged).
- `POST /changesets/{id}/rollback {reason?}` applies the `before` values as a
  new rollback changeset. Restoring is a rollback of a rollback. Production
  requires elevation. **[corrected]** (plan D18) The body is
  `{requestId, reason?}`; in this phase rollback is all-or-nothing, and a row
  changed since is a 409 naming the blocked rows.
  **[corrected]** (R13–R16) `POST /changesets/{id}/rollback/preview {}` works in
  either environment and lists blocked rows (`teacher`, `changed` with the later
  `byRelease`, `in_use`, `object_missing`) with a `previewSha256`; one preview
  per admin at a time, then a 5 s cooldown (429 `too_many_requests`). Staging
  rollback keeps the phase-2 body. Production rollback needs elevation and
  `{requestId, previewSha256, reason?, keepBlocked?=false}`: any blocked row is
  409 `rollback_blocked` unless `keepBlocked` is true, in which case the rest is
  undone and the blocked rows are recorded in `kept`; a changed preview is 409
  `preview_stale`. History rows carry `releaseNo`, a derived `status` (live,
  rolled_back, superseded) and `revertTargetId`, the newest link of the revert
  chain, which is what Roll back or Restore names.
- Releases:
  - Staging only: `GET /release/bundle?datasets=` returns
    `{datasets:{id:{schema_version, rows_sha256, count}}, chunks}`, then
    `GET /release/bundle/{dataset}/{seq}` returns chunks of at most 4 MB.
  - Production only:
    - `POST /release` creates a pending release id.
    - `PUT /release/{id}/chunks/{dataset}/{seq}` (hash checked).
    - `POST /release/{id}/preview` returns the diff counts, sample rows and
      checks.
    - `POST /release/{id}/commit {reason?}`, which requires elevation.
  - Chunks exist because Cloud Run caps HTTP/1 request bodies at 32 MiB, and the
    mark-scheme payloads can get close to that.
  - Commit applies every dataset in one transaction and writes a release
    changeset `R-NNNN` plus its audit row.
  - **[corrected]** (R1, R2, R9–R12, R17) The shipped routes, all under
    `/api/admin/reference/release`:
    - Staging only: `POST /bundles {datasets}` stores the bundle from one
      REPEATABLE READ export and returns `{manifest, manifestSha256, expiresAt}`;
      `GET /bundles/{id}/chunks/{dataset}/{seq}` returns chunk bytes (≤ 4 MiB);
      `POST /bundles/{id}/links {sha256}` issues one 900 s copy link for a file
      of that bundle (R10: links are never inside chunks).
    - Production only (`environment = production` **and** `K_SERVICE =
      lemely-backend-production`; an unset `K_SERVICE` is refused, else 409
      `release_in_production`): `POST /transfers`, `GET /transfers/{id}`,
      `PUT /transfers/{id}/chunks/{dataset}/{seq}` (raw bytes, header
      `X-Chunk-Sha256`), `DELETE /transfers/{id}`, `POST /transfers/{id}/files
      {sha256, url}` (R9: production downloads and verifies the file into its
      uploads bucket before preview), `POST /transfers/{id}/preview {accept}`,
      `GET /transfers/{id}/rows` and `POST /transfers/{id}/commit {previewSha256,
      accept, reason?}` (elevated; 201 changeset, or 202 `promoting` while held
      files are promoted, resent until 201).
    - Comparison is three-way (R3–R8): `added`, `changed`, `removed`, `adopted`,
      `unchanged`, `drift`, `kept`. Removals and drift block until their list
      hash is accepted; teacher rows are always kept. `previewSha256` binds the
      manifest, next number, every row's live and target state and the accepted
      lists; anything different under the lock is 409 `preview_stale` (R12).
    - Limits: chunk 4 MiB, bundle 48 MiB / 50,000 rows / 64 chunks,
      20,000 changed rows and 500 files per release, transfer life 24 h. Each
      request has a 110 s budget (under Cloudflare's 125 s); the commit
      transaction gets at most 90 s of it, enforced by PostgreSQL's
      `transaction_timeout`, and lock waits are 5 s.
- Every mutation writes `admin_audit_log`: action `reference.publish`,
  `reference.release`, `reference.rollback`, `reference.anomaly_ack`,
  `automation.mode`, or `automation.run`; `target_kind=reference_changeset` or
  `automation_job`; `target_id` = changeset or run uuid. `reason` defaults to a
  generated sentence when the admin leaves it empty, because the column is
  NOT NULL. **[corrected]** (plan D16) Staging work is audited too:
  `reference.draft`, `reference.draft_discard`, `reference.import` and
  `reference.corpus_upload`.

### Corpus files (buckets)

- **Buckets:** each environment uses a private `<project-id>-corpus-uploads-<env>`
  bucket for quarantine and a private `<project-id>-corpus-<env>` bucket for
  verified objects. Quarantine objects expire after two days. Verified objects
  have a one-year unlocked retention policy and no lifecycle deletion. The
  runtime can create and read verified objects and has no delete permission on
  that bucket. Bootstrap, deployment and `lemely doctor` check the configuration.
  The `local` backend provides the same upload and promotion flow for development.
- **Upload (staging only):**
  - `POST /api/admin/reference/corpus_files/uploads {sha256, bytes, filename,
    content_type}` returns a signed resumable-upload URL. If the hash is already
    stored, it returns `exists` and nothing is uploaded.
  - The browser hashes the file (Web Crypto) and uploads it straight to GCS, so
    large files never pass through Cloud Run.
  - `POST .../uploads/{id}/finalize {kind, paper?, source_url?}` verifies the
    quarantined object. If verification fails, only the quarantined generation
    is discarded. Successful verification promotes the object and creates a
    `corpus_files` draft. **[corrected]** (plan D10) The upload object is named
    by the upload id in the uploads bucket, not by its hash. A finalize has a
    110 s budget (under Cloudflare's 125 s proxy timeout); a step that overruns
    is abandoned and the attempt reopened for a retry.
  - **[corrected]** (plan D12) Accepted types are PDF, PNG, JPEG, CSV and MP3.
    The server never accepts a ZIP: an upload declared `application/zip` is 422
    `zip_not_accepted`, and finalize refuses ZIP bytes whatever was declared.
    PDFs with embedded files or attachments (C2PA content credentials included),
    JavaScript, launch, form-submit or import actions, XFA or rich media are
    refused (`pdf_embedded`, `pdf_active`); links (`/URI`) are allowed.
  - Bulk upload accepts a folder or zip. Paper identity is parsed from
    Cambridge filenames (`0580_s24_qp_22.pdf`), and the admin confirms the
    matches before drafts are created. **[corrected]** A zip is unpacked in the
    browser and each file uploaded on its own.
  - The bucket needs CORS for `admin.lemelyig.com` (PUT/POST only).
    **[corrected]** (plan D21) Only the staging uploads bucket has CORS; its
    headers are `Content-Type`, `Content-Range` and `Range`, so a resumed upload
    can read the `308` reply's `Range`. The corpus bucket has none.
- **Release:**
  - The staging bundle's corpus_files chunk carries each row plus a signed GET
    URL (15 min TTL) for its object.
  - Before preview, production checks which hashes it is missing. During commit
    it downloads each missing object from the signed URL straight into its own
    bucket, verifies the hash, and only then commits the rows.
  - Hosts are allowlisted to `storage.googleapis.com`, which prevents SSRF.
  - The browser carries only links and metadata.
  - Objects are copied before the transaction. If the copy fails, nothing is
    committed, and the copied orphans are harmless because content-addressed
    objects get reused on retry.
  - **[corrected]** (R9, R10) Links are not in the chunks. For each file
    production lacks, the console asks staging for one link (`POST
    /bundles/{id}/links`, 900 s, signed by staging's runtime account over its
    corpus bucket only) and hands it to production (`POST /transfers/{id}/files`).
    Production accepts only a bare V4 GET link to
    `storage.googleapis.com/<release source bucket>/sha256/<aa>/<sha256>` (the
    bucket is `LEMELY_STORAGE__RELEASE_SOURCE_BUCKET`, staging's corpus bucket;
    unset refuses every link), follows no redirects and no proxy, checks size and
    hash, and holds the file in its own uploads bucket (`staged`). Commit
    promotes held files into the corpus bucket (up to 45 s per call; 202
    `promoting` until none remain) and only then opens the transaction. The link
    is a credential: only the links route returns it and nothing logs it.
- **Rollback:** objects are immutable and never deleted by a release or
  rollback, so restoring old rows always finds its files.
- **Orphan inventory** **[corrected]** (A21): the weekly staging `corpus_gc`
  job reports objects older than 30 days that no live row, draft or changeset
  snapshot references. The console has no deletion action for these objects.
- **Read:** admins open a file through a 5-minute signed link (the same pattern
  as tutor evidence). Student-facing serving is out of scope for release 1.

### Re-auth

- `POST /api/auth/reauth {password}` (`platform_admin` only, one attempt per 5 s
  per user) checks the caller's stored email and role, then the password through
  the existing GoTrue password check **[corrected]**. A wrong password is 403
  `wrong_password`, so 401 keeps meaning "stale session". `api.ts` skips refresh
  for every `/auth/` path, so PR 3 must exempt `/auth/reauth` from that rule.
- It returns an `elevatedToken`: HS256, own audience `lemely-elevated`,
  `typ=elevated`, `sub`, `session_id`, `exp` 10 min.
- The dependency `require_elevated` reads `X-Lemely-Elevated`, checks the
  signature and expiry, and that `sub` and `session_id` match the access token.
- It is required on production release commits and rollbacks, and on future
  high-risk actions.
- **[corrected]** (R1, R16) The release commit and the production rollback
  route check the environment gate first (409), then elevation (403
  `elevation_required`). Previews, transfers and staging rollback need no
  elevation. An elevated token sent as the bearer token is 401. Release,
  rollback and restore share the same confirmation: re-auth, the 3 s read lock
  and the 10 s cancel window.
- The client keeps the elevated token in memory per environment and drives the
  "Elevated · 9:58" chip from it.

### Automations (`lemely/reference_admin/automations/`)

- **[corrected]** (A1–A5) Cloud Scheduler calls `POST /api/internal/automations/tick`
  every minute at the canonical staging Cloud Run URL with `X-Cron-Secret`.
  The staging gate also applies. A tick claims at most one run and starts no
  new step after 45 seconds. Each step has a 30-second budget. Job failures
  are recorded on the run and the tick returns 200. A database connection
  failure returns 503.
- **[corrected]** (A6–A11) All jobs start disabled. `POST
  /api/admin/automations/{id}/run` queues a run for the next tick, including for
  a disabled job, and returns 202 with its id. Interrupted steps resume from
  the same cursor, with a limited number of attempts. Each write checks the
  lease inside its transaction. Runs produce staging drafts that carry their
  run id and respect teacher rows, pending human drafts and human edits.
  Only an admin can publish or release. Human actions on jobs, drafts and
  alerts are audited.
- `GET /api/admin/automations` lists jobs and their latest runs. `GET
  /api/admin/automations/runs/{id}` shows the steps and draft count. `PATCH
  /api/admin/automations/{id}` sets `enabled` using the current `revision`.
- Jobs in release 1 **[corrected]** (A12–A17, A21):
  - **thresholds:** checks the session index and selectively reads threshold
    PDFs. A verified draft agrees with the published document's mirror copy.
  - **mark_schemes:** compares the packaged corpus manifest with the database
    and stages eligible changes.
  - **timetable:** drafts dates from official Cambridge PDFs when two
    independent sections agree. A refusal logs the source for review without
    creating drafts from that document.
  - **anomaly_scan:** compares corpus object sizes and tracks the current high
    findings to alert on new ones.
  - **link_check:** checks allowlisted sources with rate-limited HEAD requests.
    A URL is marked broken after two 404 or 410 responses at least 20 hours
    apart. Other failures are unknown.
  - **corpus_gc:** reports old unreferenced objects for review.
- **[corrected]** (A22) The staging Alerts tab lists alerts and lets an admin
  resolve them. Open alerts are emailed in batches to `alerts@lemelyig.com`,
  up to six batches per UTC day, of which normal-only batches can use four.
  The waitlist digest keeps its existing recipient.
- **[corrected]** (A23) The console derives "Production is behind staging"
  from the two summaries, without a scheduler job.

### Anomaly rules (release 1)

| Rule | Severity |
|---|---|
| Boundary is ≥ 8 marks from the mean of the same component's previous 3 sessions | high |
| Expected grade blank, grades out of order, or above max | high |
| Dataset empty, or production schema revision behind staging | high |
| Mark scheme total ≠ paper maximum | medium |
| Source URL failed two link checks at least 20 hours apart with 404 or 410 | medium |
| Paper has boundaries but no mark scheme | medium |
| Corpus file row whose object is missing or differs in size | high |
| Paper has a mark scheme or boundaries but no question-paper file | medium |
| Corpus file with no linked paper | low |
| Row unverified | low |
| Exam date differs between zones | low |
| Expected session has no data yet | low |

**[corrected]** (A17–A20) Staging computes findings from current data and
caches the evaluation by `reference_version`. It stores acknowledgements and
check results. "Fix" opens the row editor and saves an `anomaly_fix` draft.
"Mark expected" records a reason and the finding hash, so a changed value can
surface again. "Show marked" exposes past acknowledgements and lets an admin
undo them. Component grades never expect A*. Production evaluates empty
datasets, and the console compares schema revisions across environments.

## Frontend screens

Screens go under `web/src/portals/admin/screens/reference/`. Every file gets a
Hallmark stamp.

- **Reference data:** dataset tabs, search (`/`), filter menus built on the
  existing themed `FilterMenu`/`SortMenu` patterns (no native select), saved
  views kept locally, Rows / Coverage / Anomalies views, bulk bar, sortable
  headers, pagination, export, import, the live-in-production strip with Roll
  back, and the review sheet. Edits stay inline in staging. On production the
  screen is read-only, with "New release from staging".
- **Releases:** staging → production builder, diff preview, checks, impact
  ("~N students": active enrolments in the affected subjects), and history with
  Roll back / Restore. It needs the admin host, because it reads both
  environments. Elsewhere it links to `admin.lemelyig.com`.
  **[corrected]** (R17–R20) Building and preview work from either environment;
  commit and rollback buttons need production active. Impact is the distinct
  enrolled students in the affected subjects, in production. The confirmation
  does not say grades recalculate: a marked paper keeps the grade stored when
  it was marked. The source check reads "Every row cites a source" with a count
  of rows citing a mirror.
- **Automations:** jobs table, enable switch, Run now, expandable run log and
  links to staging drafts or items that need review.
- **Shell:** the sidebar environment key switch with pending counts and a health
  line (API latency, schema revision). Production gets the danger bar, the red
  tint (single 650 ms wave, reduced motion respected), and the top bar plus
  drawer below 860 px.
- **Shared kit:**
  - `useArm(label)` for click-again buttons.
  - `CountdownConfirmDialog` (consequence list, 3 s unlock).
  - `CancelWindowToast` (10 s progress, Cancel). The cancel happens before the
    commit request is sent, so nothing reaches the server until the window ends.
  - `ReauthDialog`.
  - `EnvSwitch` and `DangerBar`.
- **Nav:** add Reference data, Releases and Automations to `platformNavItems`.
  The other v7 sidebar items (Inbox, Users, Admins and access, Controls, Health,
  Audit log) belong to release 2 and won't ship as placeholders.

## Error handling

- Validation issues come back per row (`{row, field, message}`) and block
  publishing or committing. Warnings show in the checks list but don't block.
- If the release upload fails partway, the pending release can be resumed or
  abandoned. Production is untouched until commit.
- A commit failure rolls back the whole transaction and shows the failing
  dataset and row.
- When elevation has expired, the server returns 403 `elevation_required`
  **[corrected from 401, which the client answers with a token refresh]**, and
  the client opens `ReauthDialog` and retries once.
- When an environment session has expired, that environment shows its inline
  sign-in. The other environment stays signed in.
- **[corrected]** A database that is busy (lock, statement, transaction or idle
  timeout, deadlock, serialization failure) answers `busy_retry`: 503 in
  production, 409 in staging. A release request with too little of its 110 s
  budget left is 503 `busy_retry` before it takes any lock. The client retries
  both by code.

## Testing

- **Backend (pytest, throwaway Postgres):**
  - Each dataset's apply → before/after → rollback round trip.
  - Teacher-upload protection.
  - Release chunk hashing and commit atomicity (fault injected midway).
  - Schema version refusal.
  - `require_elevated` (expired, wrong session, wrong user).
  - Staging-only and production-only guards.
  - Role gates for every non-admin role.
  - Automation lease, resume and expiry.
  - Each anomaly rule.
  - The audit row written by each mutation.
  - `reference_version` cache invalidation.
- **Web (vitest, pure functions):**
  - `resolveAdminTarget` (including blocking `/api/internal`).
  - `apiBase`, env-keyed storage, and the per-env refresh map.
  - Arm and countdown state machines.
  - Admin routes.
- **Visual:** playwright screenshots of the three screens in light, dark, and at
  1440/1024/390, compared with mock v7 before each PR.

## Delivery (4 PRs, after the data PR)

1. **Environments:**
   - Worker `admin` env, `/api/internal` block on it, deploy job, JWT boot check.
   - `adminEnv`, `api.ts`, storage, per-env query clients.
   - `EnvSwitch`, `DangerBar`, inline per-env sign-in.
   - `reauth` endpoint and `require_elevated`.
2. **Reference data:** the reference-admin migration (number picked at implementation time; 0062 is merged and PRs #385/#386 add 0062-0064), the corpus bucket (bootstrap, deploy, CORS,
   storage backend), registry (5 datasets including corpus_files, plus the
   question-paper slot), signed upload and finalize, rows/coverage/export/import/drafts/publish APIs, audit model, cache
   version, and the Reference data screen.
3. **Releases:** bundle/chunk/preview/commit, changesets, rollback/restore, the
   confirmation kit, and the Releases screen.
4. **Automations and anomalies:** staging Scheduler tick, six jobs, anomaly
   rules and acknowledgments, Automations and Alerts, and the Anomalies view.

## Before launch

- Production must refuse to boot with the default JWT secret
  (`docs/deployment.md:149-159`). Nothing stops it today. PR 1 adds the startup
  check for every Cloud Run service (default, empty or under 32 bytes).
- Each environment needs at least one `platform_admin` account. **[corrected]**
  Self-signup excludes the role (`lemely/web/routers/auth.py:81-95`) and
  `lemely/web/deps.py:387` says it is provisioned out of band. The "Grant platform
  admin" workflow (`.github/workflows/grant-platform-admin.yml`) does it, with no
  SQL. The admin management UI belongs to release 2 (Admins and access).
- Configure Cloudflare Access for `admin.lemelyig.com` and set
  `CLOUDFLARE_ACCESS_TEAM_DOMAIN` and `ADMIN_ACCESS_AUD`, before
  `ADMIN_CONSOLE_ENABLED`. All three are repository variables.
- Run `scripts/gcp-bootstrap.sh` to create the corpus buckets and staging
  upload CORS rule.
- Seed staging from the files already on disk (PaperScraper, `corpus/`) with the
  console's bulk upload.
- Remove the production option from Load reference data after the first console
  release to production. Subsequent production data changes use console releases
  or rollbacks. **[corrected]** (R22) The staging option stays.
- **[corrected]** Every environment runs PostgreSQL 17 or later: releases and
  production rollbacks bound their transaction with `transaction_timeout`.
- **[corrected]** Production must have `LEMELY_STORAGE__RELEASE_SOURCE_BUCKET`
  (`deploy.yml` sets it to staging's corpus bucket, named once in `resolve-env`) and its corpus and
  corpus-uploads buckets before the first release.

## Out of scope (release 2+)

The general-purpose inbox, Users (⌘K, 360 page, act-as-user), Admins and access,
Controls (flags, AI kill switch, maintenance, announcements), Health page, Audit
log viewer and row history, re-grading, scheduled releases, shared saved views, the
question-paper metadata table and parser (files can already be uploaded and
released as corpus_files), serving corpus files to students, and billing (PR #383).
