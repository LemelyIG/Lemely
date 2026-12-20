# CI/CD: staging & production

The automated counterpart to [`docs/deployment.md`](deployment.md)'s manual
cloud-deploy recipe. One GitHub Actions workflow
([`.github/workflows/deploy.yml`](../.github/workflows/deploy.yml)) deploys
both environments; everything below is what it needs and how it behaves.
Read `docs/deployment.md` first if you haven't — this doc assumes its
architecture (Supabase Cloud, no CORS, GCS-backed uploads, gated migrations)
rather than re-explaining it.

```
   push to `develop`                      push to `main`
         |                                       |
         v                                       v
   ┌──────────────────────── deploy.yml ────────────────────────┐
   │ resolve-env → approve* → migrate → deploy-backend →         │
   │                                    deploy-frontend → smoke-test │
   └───────────────────────────────────────────────────────────┘
         |                                       |
         v                                       v
   staging.lemelyig.com                     lemelyig.com
   Cloud Run: lemely-backend-staging        Cloud Run: lemely-backend-production
   Supabase: Lemely-staging                 Supabase: Lemely

   * production only — pauses for one manual approval click, see below.
```

**Frontend and backend are different origins in this deploy** (Cloudflare
vs. Cloud Run), unlike the local Docker Compose stack where nginx makes them
one origin. That would normally force a CORS decision
([`docs/deployment.md` §4](deployment.md#4-when-you-actually-do-need-cors)).
It doesn't here: [`web/worker/index.ts`](../web/worker/index.ts) is a
Cloudflare Worker deployed alongside the built SPA (Workers Static Assets)
that reverse-proxies `/api/*` to Cloud Run, so the browser still only ever
talks to one origin. `lemely/web/app.py` needed no CORS middleware and still
doesn't.

## Triggers

| Trigger | Environment | Notes |
| --- | --- | --- |
| Push to `develop` | staging | Automatic, no approval |
| Push to `main` | production | Pauses for one manual approval (see below) |
| Manual run (Actions tab → "deploy" → Run workflow) | your choice | Redeploy either environment on demand — no new commit needed. Good for prototyping/iteration or re-running a flaky step. |
| Manual run with **"Also ingest CAIE grade thresholds"** ticked | your choice | Additionally runs `scripts/ingest_thresholds.py` against that environment's database (`docs/deployment.md` §3.5). Off by default and never on a push: it fetches from two small third-party hosts. Required once per environment before any grading works. |

Both environments are fully separate resources top to bottom: their own
Supabase project, their own Cloud Run service, their own Worker/domain. A
bad staging deploy cannot touch production data.

## Why a separate gate job

GitHub's environment "required reviewers" protection is enforced per *job*,
not per workflow run. If `migrate`, `deploy-backend`, and `deploy-frontend`
each declared `environment: production` directly, approving a production
deploy would mean clicking Approve three separate times. Instead, one small
`approve` job targets a dedicated `production-gate` environment (protection
rule lives there, no secrets in it); once approved, `migrate` /
`deploy-backend` / `deploy-frontend` proceed against the real `production`
environment (holding the actual secrets, no protection rule of its own) with
no further prompts. Staging's `approve` job targets an unprotected
`no-gate` environment and passes through instantly.

`production-gate` is the only environment you must remember to protect by
hand (see checklist below) — every other environment referenced in the
workflow (`staging`, `production`, `no-gate`) is created automatically,
unprotected, the first time the workflow runs.

## One-time setup

Do these once, in order. Nothing here recurs per-deploy.

### 1. GCP project + billing

Cloud Run requires a billing account linked even to stay within the Always
Free tier (2M requests, 360k GiB-seconds, 180k vCPU-seconds/month — free
only in `us-central1`/`us-east1`/`us-west1`, which is why `deploy.yml`
targets `us-central1`). Create a project and link/create a billing account
at [console.cloud.google.com](https://console.cloud.google.com).

Then run the bootstrap script once (Cloud Shell is easiest — gcloud is
already installed and authenticated there):

```bash
PROJECT_ID=<your-gcp-project-id> \
BILLING_ACCOUNT_ID=<your-billing-account-id> \
BUDGET_USD=<a-plain-number-of-dollars> \
./scripts/gcp-bootstrap.sh
```

`BILLING_ACCOUNT_ID` and `BUDGET_USD` are optional, but matter more than a
Cloud Run cost tripwire now: the web process enforces no Gemini spend cap of
its own (`docs/deployment.md` §5.1/§5.4; spec DS3), so the billing budget
this creates — alerts at 50/90/100%, named `lemely-<project-id>` — is the
*only* guard left on that spend. Leave either unset and the script skips the
budget and prints exactly what it skipped.

For each of `staging` and `production` the script also creates, idempotently:

- The upload bucket (`<project-id>-uploads-<env>`, `us-central1`, uniform
  bucket-level access, public-access prevention enforced, a 90-day object
  lifecycle from `scripts/gcs-lifecycle.json`).
- The runtime service account Cloud Run deploys the revision as
  (`lemely-backend-<env>@<project-id>.iam.gserviceaccount.com`), holding
  `roles/storage.objectAdmin` on that bucket only — never a project-level
  storage role.
- The two admin corpus buckets (`docs/deployment.md` §3.2, the bootstrap step):
  `<project-id>-corpus-uploads-<env>` for unverified uploads (objects deleted
  after two days, runtime `objectAdmin`, browser CORS in staging only, headers
  `Content-Type`, `Content-Range`, `Range`) and `<project-id>-corpus-<env>` for
  verified files (one-year unlocked retention, no lifecycle or CORS, runtime
  `objectCreator` + `objectViewer` only, so it can neither delete nor overwrite).
  The bootstrap refuses to continue while a runtime account holds a delete-capable
  role on that bucket or, directly, on the project; group, folder and organization
  grants it cannot see, so the project owner checks those.
  `deploy.yml` sets `LEMELY_ENVIRONMENT` to the environment it deploys and checks
  both buckets after the rollout; only staging writes reference data, and
  staging's database URL must never point at production.

Plus, once per project: the Artifact Registry repo, the Workload Identity
Federation pool + provider (locked to the `LemelyIG/Lemely` repo specifically
— no other repo can impersonate anything), and the deploy service account.

**No new GitHub secret or variable is needed for the buckets or the runtime
identities** — `deploy.yml` derives both names itself from `GCP_PROJECT_ID`
(step 4, below) and the environment it is deploying to, inputs it already
has. The script's final output prints the three values step 4 actually asks
you to set, plus the derived bucket/service-account names and the billing
budget's outcome, for the record.

**No GCP service-account key is ever created or stored anywhere.** WIF lets
GitHub Actions exchange its own OIDC token for short-lived GCP credentials
at run time — nothing long-lived to leak.

That one script covers both environments in a single run — there is no
separate object-storage bootstrap. It sets up how GitHub Actions *deploys*
(WIF, deployer roles, Artifact Registry) **and** what the deployed service
*stores*: it creates `<project-id>-uploads-<env>` and
`<project-id>-avatars-<env>` — the names `deploy.yml` computes by default, so
no new GitHub variables are needed — and grants the Cloud Run **runtime**
service account (the default compute SA, since `deploy.yml` pins none)
`roles/storage.objectAdmin` on each plus `roles/iam.serviceAccountTokenCreator`
on itself, which is what lets it sign avatar and upload URLs. Both scripts
are idempotent.

### 2. Supabase — already provisioned

Both projects exist already (created via the Supabase MCP tools available
in this session, org `LemelyIG`):

| | Production (`Lemely`) | Staging (`Lemely-staging`) |
| --- | --- | --- |
| Project ref | `ynrmqjiqcvmcakondjbp` | `respcqftujbbyvsbkibk` |
| URL | `https://ynrmqjiqcvmcakondjbp.supabase.co` | `https://respcqftujbbyvsbkibk.supabase.co` |
| Region | eu-west-1 | eu-west-1 |
| `uploads` storage bucket | created, now **unused** | created, now **unused** |

**The `uploads` Supabase Storage bucket in each project is unused.** Every upload this
app keeps now goes to the GCS bucket step 1 provisions instead — the Supabase Storage
client was removed from the codebase, not just deprecated (spec DS7). Supabase Cloud
still does real work here (Postgres, GoTrue auth); only the Storage bucket in each
project is dead weight. Deleting it (Dashboard → Storage → the `uploads` bucket) is
optional and safe — nothing reads or writes it — and left undone here since removing
it buys nothing at the free tier's storage allowance.

Both projects run PostgreSQL 17, and the CI Postgres service in `ci.yml` is
`postgres:17` to match: reference releases and production rollbacks set
`transaction_timeout`, which PostgreSQL 16 does not have. A project still on 16
must be upgraded before its first release.

> **These Supabase buckets are no longer the ones the deployed backend
> writes to.** Object storage now defaults to Google Cloud Storage
> (`LEMELY_STORAGE__BACKEND=gcs`), and `deploy.yml` points each environment
> at its own pair of GCS buckets. The Supabase buckets above are kept because
> there is no Supabase Storage backend any more — DS7 deleted it, and the
> only backends are `gcs` and `local`. Create the buckets with
> `scripts/gcp-bootstrap.sh` — see the GCP section below and
> `docs/deployment.md` §3.2 step 5.

Both are on the free tier (2 free projects/org — this uses both slots; a
third project needs either Pro ($25/mo) or a separate organization). Free
projects pause after 7 days with no database activity — a week of nobody
touching staging will pause it; restore it from the dashboard, or just push
to `develop` again.

What's *not* provisioned (can't be, via the tools available here — these
need the dashboard): the JWT secret, the service_role key, and the database
password for each project. See the credentials table below.

### 3. Cloudflare

`lemelyig.com` is already on Cloudflare, so no nameserver/registrar changes
are needed — `wrangler deploy` (via the `custom_domain: true` routes in
[`web/wrangler.jsonc`](../web/wrangler.jsonc)) provisions the DNS + TLS for
`lemelyig.com` and `staging.lemelyig.com` itself on first deploy.

**The hostname must have no existing DNS record of its own.** A Custom
Domain is Cloudflare creating the record, and it refuses rather than
overwrite one that is already there:

```
Hostname 'lemelyig.com' already has externally managed DNS records
(A, CNAME, etc). Delete them first or try a different hostname. [code: 100117]
```

That is what happened on the first production deploy — the apex still
carried the A record of an older static deployment, and `deploy-frontend`
failed on it. The Worker script uploads fine and only the trigger fails, so
the job goes red with the Worker deployed but routed nowhere; wrangler says
as much (`Successful trigger changes were not rolled back`). Delete the
existing record in Cloudflare DNS, re-run the job, and it succeeds.

Worth stating plainly because the opposite is easy to assume: **wrangler
will not take a hostname away from whatever is already serving it.** There
is no `--force`, and being non-interactive in CI does not change it.

You need an API token: [dash.cloudflare.com/profile/api-tokens](https://dash.cloudflare.com/profile/api-tokens)
→ **Create Token** → start from the **"Edit Cloudflare Workers"** template
→ scope it to the account holding the `lemelyig.com` zone, and to that zone.

**The template alone is not enough.** It grants Account: Workers Scripts
Edit and Zone: Workers Routes Edit, which cover deploying the script — but
`custom_domain: true` also creates a DNS record, so the token additionally
needs **Zone → DNS → Edit** on `lemelyig.com`. Add it before the first
deploy; without it the script uploads and the Custom Domain step fails.

**A User API Token can only carry permissions its user actually holds.** If
the zone lives in an account you are a *member* of rather than own, check
your membership roles there first — a member with only domain/zone roles
cannot mint a Workers-capable token, and `wrangler deploy` fails its very
first call with `Authentication error [code: 10000]` against
`/accounts/<id>/workers/services/<name>`. Either have the account's super
admin grant a Workers role, or have them create an **Account API Token**,
which is owned by the account and not tied to any member's roles.

#### `www` subdomains redirect to their root domain

A Custom Domain requires an exact hostname match, so the Worker attached to
the apex (`lemelyig.com`) never receives `www.lemelyig.com` traffic, and
likewise `staging.lemelyig.com` never receives `www.staging.lemelyig.com`
traffic — there is no DNS record for either `www` host by default, so
visitors who type one get an unreachable/`NXDOMAIN` error. This is exactly
the case Cloudflare's own docs call out ([Custom Domains → Redirect between
www and root
domain](https://developers.cloudflare.com/workers/configuration/routing/custom-domains/#redirect-between-www-and-root-domain)):
it's zone-level DNS + rules configuration, not something `wrangler deploy` or
a `custom_domain: true` route can fix, and not config this repo carries.

**Done** for both `www.lemelyig.com` and `www.staging.lemelyig.com`, via the
Cloudflare API against the `lemelyig.com` zone:

1. A proxied `A` record per `www` host, content `192.0.2.0` (the [reserved
   placeholder for an originless
   setup](https://developers.cloudflare.com/dns/manage-dns-records/how-to/create-dns-records/#originless-setups)
   — traffic never actually reaches it). Proxied is required — an unproxied
   (DNS-only) record can't be matched by a redirect rule.
2. One zone-level Redirect Rule per host in a single ruleset (`http_request_dynamic_redirect`
   phase, name "Redirect rules ruleset"): `www.lemelyig.com` → `https://lemelyig.com`
   and `www.staging.lemelyig.com` → `https://staging.lemelyig.com`, both 301,
   preserving path and query string.

If either ever needs recreating (e.g. the zone gets rebuilt), redo both
steps for the affected host — the dashboard equivalents are **DNS → Records
→ Add record** and **Rules → Redirect Rules → Create rule** (or start from
the built-in ["Redirect from www to
root"](https://developers.cloudflare.com/rules/url-forwarding/examples/redirect-www-to-root/)
template).

Verify with `curl -I https://www.lemelyig.com` and `curl -I
https://www.staging.lemelyig.com` — expect `301` with `Location:` pointing at
the corresponding root domain.

### 4. GitHub — environments, secrets, variables

Repo → **Settings → Environments**:

- Create **`production-gate`** → enable **Required reviewers** → add
  yourself (or whoever should approve prod deploys). This is the only
  environment you must create by hand; the rest auto-create on first run.
- Create **`staging`** and **`production`** (or let the first workflow run
  auto-create them) and add the secrets listed below to each — **the same
  secret *names* in both, different *values***, which is the whole point of
  GitHub Environments: `deploy.yml` doesn't hardcode which environment's
  value it gets, the environment it's running against decides.

Repo → **Settings → Secrets and variables → Actions**:

- **Variables** tab (repo-level, shared by both environments — nothing
  below is sensitive):
  `GCP_PROJECT_ID`, `GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_SERVICE_ACCOUNT`
  (all three printed by `gcp-bootstrap.sh`), `CLOUDFLARE_ACCOUNT_ID`.
- **Secrets** tab (repo-level): `CLOUDFLARE_API_TOKEN`.

### Admin console deployment

`deploy-admin` runs after the smoke test of either environment's run (staging from
`develop`, production from `main`) when the repository variable
`ADMIN_CONSOLE_ENABLED` is `true` and the push changed admin files. The
`admin-changes` job decides that: admin screens and clients, the shared shell and
components, the admin Worker and its proxy, `wrangler.jsonc`, `_headers`, the web
package files and `deploy.yml`. A manual run, or a push it can't compare (first or
forced push), always deploys. Both runs deploy the same Worker, so the last
deploy to finish is what admins get; a job-level concurrency group keeps two from
overlapping. It resolves both Cloud Run backends, checks the
configured Access application through Cloudflare's API, deploys `lemely-web-admin`,
and checks that the console and both API prefixes redirect to Access sign-in.

| Repository variable | Value |
| --- | --- |
| `ADMIN_CONSOLE_ENABLED` | Set to `true` after configuring Cloudflare Access. |
| `CLOUDFLARE_ACCESS_TEAM_DOMAIN` | Access team hostname, such as `example.cloudflareaccess.com`. |
| `ADMIN_ACCESS_AUD` | Audience tag of the self-hosted Access application for `admin.lemelyig.com`. |

The existing `CLOUDFLARE_API_TOKEN` also needs **Access: Apps and Policies Read**
for the account when the console is enabled. See the [admin console rollout](deployment.md#36-admin-console).

**Reference releases need no new secret or variable.** `deploy-backend` sets
`LEMELY_STORAGE__RELEASE_SOURCE_BUCKET` to staging's corpus bucket in
production and blank in staging: production copies release files only from
staging's corpus bucket, through 900 s links staging signs with its runtime
account (the `serviceAccountTokenCreator` self-grant `gcp-bootstrap.sh`
already makes). Both read one name from the `resolve-env` job: the repository
variable `GCS_STAGING_CORPUS_BUCKET`, else `<project-id>-corpus-staging`. Rename
staging's corpus bucket only there; an environment-level `GCS_CORPUS_BUCKET` on
staging stops the deploy, since production could not follow it. Production needs outbound HTTPS to `storage.googleapis.com`
for the copy, which Cloud Run has by default. The release flow, limits and owner
steps are in [`docs/deployment.md` §3.7](deployment.md#37-reference-releases-staging-to-production).

## Configuring the deployed service

The API reads its settings in this order: environment variables, then
`.env`, then `lemely.toml`, then built-in defaults
(`lemely/runtime/config.py`). The Docker image ships no `lemely.toml` and no
`.env`, so on Cloud Run a setting is either an environment variable or its
default.

**Naming.** Any setting maps to an environment variable: prefix `LEMELY_`,
section and key joined by `__`, in capitals. `[grading] equivalence_gate`
becomes `LEMELY_GRADING__EQUIVALENCE_GATE`; `[storage] bucket` becomes
`LEMELY_STORAGE__BUCKET`.

**Where the value comes from.** `deploy.yml` sets the service's environment
in the Cloud Run step's `env_vars` block. Each line takes its value from
GitHub:

- `${{ vars.NAME }}` for anything that is not a secret, such as feature
  flags, bucket names and URLs.
- `${{ secrets.NAME }}` for credentials.

Both are defined per environment under **Settings → Environments →
`staging` / `production`**. The deploy job runs inside the environment it
targets, so the same line picks up staging's value on a staging deploy and
production's value on a production deploy.

**Adding a new setting takes two steps.** Setting a GitHub variable alone
does nothing:

1. Add a line to `env_vars` in `deploy.yml`, with a default:
   `LEMELY_SECTION__KEY=${{ vars.SECTION_KEY || 'default' }}`.
2. Set `SECTION_KEY` in each environment where it should differ from the
   default, then redeploy that environment.

### Traffic pinning

Never leave a Cloud Run service pinned to a named revision. While traffic
targets a named revision instead of `LATEST`, a deploy creates a new revision
that receives 0% of traffic, and the old code keeps serving. The deploy step
still reports success, and so do the smoke tests, which only ask whether
*something* answers. On 2026-10-05 this left `lemely-backend-staging` on a
two-week-old revision across three deploys while `migrate` had already
dropped `question_results.plagiarism_flagged`, so every marking insert failed.

**Check** where traffic goes:

```bash
gcloud run services describe lemely-backend-staging --region us-central1 \
  --format='value(status.traffic)'
```

Healthy output has one entry with `latestRevision: True` at `percent: 100`.
A `revisionName` at `percent: 100` is a pin.

**Restore** it:

```bash
gcloud run services update-traffic lemely-backend-staging --region us-central1 --to-latest
```

This keeps existing tags.

**The pipeline now enforces and verifies it.** The deploy step passes
`revision_traffic: LATEST=100`, so every deploy sends 100% of traffic to its
own revision, even when the service was pinned. The "Verify the serving
revision runs this commit" step then finds the revision holding 100% of
traffic and fails the job unless its `commit-sha` label equals the commit
being deployed. The error names the serving revision and its commit. The check
reads what is serving, not what the deploy created.

**To keep a debug revision reachable without pinning**, give it a tag at 0%
traffic and leave `LATEST` at 100%. Read "Tags" below first: a tag is not
harmless to the pipeline.

```bash
gcloud run services update-traffic lemely-backend-staging --region us-central1 \
  --update-tags debug-foo=lemely-backend-staging-00040-xyz
```

The tag gets its own URL (`https://debug-foo---<service-url>`) and no share of
traffic. `gcloud run deploy ... --tag debug-foo --no-traffic` does the same for
a fresh revision. Remove the tag with `--remove-tags debug-foo` when done.

#### Tags

A tagged revision has its own URL (`https://<tag>---<service-host>`), separate
from the service's canonical URL, and it keeps serving that revision's code
whatever `LATEST` is. A tag left on an old revision is therefore a live,
public copy of old code, not a harmless bookmark.

On 2026-10-06 that is what broke staging. With `revision_traffic: LATEST=100`
the deploy action's `url` output became the URL of the first traffic entry,
which was a stale `debug238` tag on revision 00040. The pipeline gave that URL
to the Worker as `BACKEND_URL`, so the public site proxied `/api` to old code on
a migrated database and every marking insert failed with
`UndefinedColumn: plagiarism_flagged`. The serving-revision check passed,
because it reads the service's traffic, not the URL the frontend was given.

What the pipeline does now:

- `deploy-backend` no longer uses the deploy action's `url` output. The
  "Resolve the canonical backend URL" step reads `status.url` from
  `gcloud run services describe` and fails the job if it is empty or contains
  `---` (the tag-URL marker). That value is the job's `url` output, used by the
  direct health check and by the Worker's `BACKEND_URL`.
- `/api/health` reports `revision`, the Cloud Run revision answering the
  request (`K_REVISION`; `null` outside Cloud Run).
- The `smoke-test` job's "Public domain reaches the revision just deployed" step
  fetches `https://<host>/api/health` and requires `revision` to equal the
  revision `deploy-backend` verified is serving this commit (its `revision`
  output). It retries for about 90 seconds for the Worker deploy to propagate.
  A mismatch, or a backend that reports no revision, fails the run and says the
  frontend's `BACKEND_URL` points at a different revision.

Remove debug tags when you are done with them. To check for stray ones:

```bash
gcloud run services describe lemely-backend-staging --region us-central1 \
  --format='value(status.traffic)'
```

### Memory budget

The backend runs at `--memory=2Gi`. Scan work (#260, #271) runs in two
child processes, each under a hard memory limit, so the instance has to hold
both children at their limits at the same time as the web process, the
equivalence parse worker and the scan pages the web process holds while it
marks. At worst the sum does not fit in 2 GiB. The owner **accepted** that
worst case on 2026-10-05, at the corrected figure below (2993.0 MiB, a margin
of -945.0): keep 2 GiB, and cap marking runs at one at a time.
The measurements and the rule that sets the limits are in the docstring of
`lemely/runtime/sandbox.py`.

The worker returns a scan's pages to the web process, and the web process
holds all of them until the Gemini calls that read them are done
(`answer_extraction`), not just while the worker renders. Before the first
call it runs `scan_hygiene` on each page, one at a time, in the web process,
and that costs far more than the page itself: a float64 copy plus the
Laplacian arrays. This is a marking run.

**Runs are capped at one per process** (`lemely/io/run_cap.py`). Teacher
grading jobs, student corrections and every other caller of the extractor
share the one slot. A second run waits until the first has released its
pages, and never fails for waiting. While it waits, a student's progress
stream gets an `extraction_queued` frame that says so, and an
`extraction_dequeued` frame when its run has the slot. The container runs
one web process, so the cap is per instance.

A waiting run is heard from at least once a minute: it publishes
`extraction_queued` again every 60 s (`QUEUED_HEARTBEAT_SECONDS`). A teacher's
row is written on each one, so its `updated_at` stays inside the 900 s
stale window and a queued paper is not shown as a lost run, nor claimable by a
duplicate regrade. A student's stream gets a frame inside Cloud Run's 300 s
request timeout; a student who waits longer than that in total is still cut by
it (`--timeout=300`), and the cap has no answer for that, only the heartbeat
for the frames.

**Mark-scheme parse.** A user's mark-scheme PDF is parsed with pdfplumber, which inflates every content stream it reads with no bound of its own: the reviewer's 204 KB PDF took the parse to 475 MiB, and the same shape at 1 GiB needs 2.1 GiB. Both places that parse a user's scheme run it in the extraction worker (`lemely.io.scheme_parse`): `POST /api/schemes`, off the event loop, and a scheme attached alongside a scan, in the grading thread. The parse itself is cut at `scheme_parse_timeout_seconds`, 20 s, on both. That adds no child and no budget term. Real schemes peak at 47–71 MiB, and a synthetic 102-page scheme at 149 MiB, and parse in under 2 s, well inside 640 MiB. The memory limit does not bound CPU time, though: a 29 KB PDF of ruling-line grids takes 21 s, growing linearly with its pages, so the parse is cut at 20 s and not held for the extraction timeout (180 s). A scheme parse shares the worker's lock with scan extraction, which a marking run's render can hold for up to the extraction timeout. `POST /api/schemes` that arrives during an extraction longer than 20 s answers 503, as the scan upload check does, and the client retries. On the grading path a busy worker is not a failure of the scheme: the parse waits for the worker for up to the extraction timeout (180 s), and its own 20 s runs from the moment it has the worker, so a lock released late still leaves the parse its whole budget. Only a worker still busy at the extraction timeout fails the paper (same fixed text; `scheme_parse_failed` logs `reason=unavailable`, `error=busy`, as the route's 503 does). The worst case is therefore 180 s + 20 s = 200 s, inside the Cloud Run request timeout of 300 s (`--timeout=300` in `deploy.yml`). A parse timeout, memory failure, crash or error is not retried. A failed parse is a 422 with the fixed text "Could not read this mark scheme"; the cause goes only to the `scheme_parse_failed` log line.

One run costs the web process the worst of three cases. The pages held
scale with the scan's total pixels (cap 160 Mpx), and the `scan_hygiene`
transient scales with its largest page (cap 16 Mpx), so the worst scan maxes
both at once: ten 16 Mpx pages.

| Case | Pages held | `scan_hygiene`, one page | Run |
|---|---|---|---|
| The adversarial 40-page PDF (4.1 Mpx pages) | 477.3 MiB | 129.2 MiB | 606.5 MiB |
| One 16 Mpx image page | 45.8 MiB (incompressible PNG) | 504.7 MiB | 550.5 MiB |
| **Ten 16 Mpx pages (160 Mpx, the worst)** | **458.0 MiB** (10 x 45.8, incompressible) | **501.0 MiB** | **959.0 MiB** |

The third row was measured on 2026-10-05, in the final review (R4, I1): ten
4000 x 4000 noise pages (200 DPI of a 20 in square), held as PNG, assumed as
incompressible as the 40-page case, and `scan_hygiene` on one of them as
`VmHWM` growth over the resident size. The budget first accepted counted the
run at 606.5 MiB (total 2640.5, margin -592.5), which was the 40-page row, not
the worst.

The budget, with every term at its worst at the same time:

| Part | Kind | Size |
|---|---|---|
| Extraction worker, `RLIMIT_DATA` (`RLIMIT_AS` 768 MiB) | limit | 640 MiB |
| Interactive worker, `RLIMIT_DATA` (`RLIMIT_AS` 768 MiB) | limit | 640 MiB |
| Web process, idle after start-up | measured peak | 226.4 MiB (237.4 MB) |
| One marking run in the web process (the worst case above) | measured peak | 959.0 MiB |
| Equivalence parse worker, at its `RLIMIT_AS` | limit | 512 MiB |
| `multiprocessing` resource tracker | measured peak | 15.6 MiB (16.4 MB) |
| **Total** | | **2993.0 MiB of 2048** |

The margin is **-945.0 MiB**: the instance can run out of memory. The
owner accepted this on 2026-10-05, at this corrected figure, keeping 2 GiB and
the cap of one run, because it needs every term at its worst at once: both
workers at their limits, the parse worker at its limit, and the run holding
ten 16 Mpx pages and running `scan_hygiene` on one. With the cap, a second run
adds nothing; without it, each run in flight would add 959.0 MiB.

Not in the table: an admin corpus finalize (`lemely/reference_admin/uploads.py`)
copies the upload to a temporary file before checking it, up to 100 MiB, and
Cloud Run's `/tmp` is in memory, so it counts against the same 2 GiB. One
finalize runs at a time per process, only in staging (production refuses
reference writes), and within a 110 s budget (under Cloudflare's 125 s proxy
timeout), so production's budget is unchanged. Its PDF and image
checks run in the extraction worker, within that worker's limit.

The interactive worker went from 576 / 704 MiB to 640 / 768 MiB on
2026-10-05, by the 1.5x-growth rule: a crop of a whole page of a 160 Mpx
1-bit image peaks at 429 MiB `VmData` (431.5 MiB when it is transparent).

The table leaves out one transient, because it was not measured: the
re-reads decode whole pages in the web process, up to
`gemini.reread_concurrency` (4) at once. The budget the owner first accepted
(2003.9 MiB, a 44.1 MiB margin) counted the parse worker idle (68.6 MiB),
left out `scan_hygiene` and assumed one set of held pages with nothing
capping it.

The figures in the table were measured on 2026-10-04 and 2026-10-05:

- The web process, the held pages and the parse worker's idle size were
  measured in Task 11.
- `scan_hygiene` was measured on synthetic pages, as `VmHWM` growth over the
  starting RSS.

The OOM priority does not protect the web server from all of this. Every
worker child sets `oom_score_adj=1000`, so when the instance runs out, the
kernel kills a worker child first. When the pressure is in the web process,
though, killing an idle worker child frees only its resident size, about 70
to 80 MiB. The kernel's next choice is then the web process itself, and with
it every request and SSE stream in flight.

The extraction worker serves extraction and the upload check, and the
interactive worker serves preview and crop. Each handles one call at a time,
and a call's timeout includes the wait for the worker. That has three
consequences:

- **An upload check or a scheme parse can fail behind an extraction.** An
  upload arriving during an extraction waits up to its 20 s timeout and then
  gets 503 "Scan rendering is temporarily unavailable" (a scheme upload, 503
  "Reading mark schemes is temporarily unavailable"), though the file is
  fine. The slowest extraction measured takes 33 s.
- **An extraction can wait behind an upload check or a scheme parse.** With
  runs capped at one, an extraction no longer queues behind another
  extraction on the same instance. It can still wait behind an upload check
  or a scheme parse, at most 20 s each. A marking run's scan render waits
  for the worker for up to 180 s and then has its own 180 s (#294), so its
  worst case is 360 s, past Cloud Run's 300 s request timeout: a student's
  stream can be cut by `--timeout=300` before the render fails. If the
  render outlives its own 180 s, it fails with "Could not render this
  scan", and the paper is marked as failed rather than retried.
- **Thumbnails can come back busy.** One interactive worker serialises every
  preview and crop, so a page that asks for many thumbnails at once can get
  503 "busy" under load.

The service sets no `--concurrency` flag.

The limits and timeouts are settings, so each can be changed with an
environment variable (and a line in `env_vars`, as described above). The
defaults are the measured values. A timeout bounds one call, including any
wait for a busy worker, with two exceptions: a scheme parse on the grading
path and a marking run's scan render each wait for the worker for up to the
extraction timeout, and their own timeout then runs from the moment they
have it (#294: a busy worker is not a bad scan). The extraction timeout is
180 s because the slowest extraction measured takes 33 s. Starting a worker's child is not counted in
a call's timeout; it has its own bound.

| Environment variable | Default |
|---|---|
| `LEMELY_SANDBOX__EXTRACTION_DATA_LIMIT_BYTES` | 671088640 (640 MiB) |
| `LEMELY_SANDBOX__EXTRACTION_ADDRESS_LIMIT_BYTES` | 805306368 (768 MiB) |
| `LEMELY_SANDBOX__INTERACTIVE_DATA_LIMIT_BYTES` | 671088640 (640 MiB) |
| `LEMELY_SANDBOX__INTERACTIVE_ADDRESS_LIMIT_BYTES` | 805306368 (768 MiB) |
| `LEMELY_SANDBOX__START_TIMEOUT_SECONDS` | 30 |
| `LEMELY_SANDBOX__EXTRACTION_TIMEOUT_SECONDS` | 180 |
| `LEMELY_SANDBOX__UPLOAD_CHECK_TIMEOUT_SECONDS` | 20 |
| `LEMELY_SANDBOX__SCHEME_PARSE_TIMEOUT_SECONDS` | 20 |
| `LEMELY_SANDBOX__PREVIEW_TIMEOUT_SECONDS` | 15 |
| `LEMELY_SANDBOX__CROP_TIMEOUT_SECONDS` | 10 |

Raising a data limit raises the total above. `tests/test_sandbox.py` pins
the defaults to the measured growth rule, and pins the accepted total
(2993.0 MiB, one run): a raised limit or a second concurrent run fails it,
and should come with a new decision.

The sandbox settings are read by `sandbox_settings()`, which does not go
through the app's `get_settings` dependency, so a test that overrides
`dependency_overrides[get_settings]` does not change them; patch
`sandbox.sandbox_settings` instead (`tests/sandbox_fixtures.py`).

### The marking flags

Three settings change how answers are marked:

| Setting | GitHub variable | Default | Effect |
|---|---|---|---|
| `LEMELY_GRADING__EQUIVALENCE_GATE` | `GRADING_EQUIVALENCE_GATE` | `false` | Marks non-MCQ answers on the verdicts path with the SymPy award gate. |
| `LEMELY_GRADING__ECF_SUBSTITUTION` | `GRADING_ECF_SUBSTITUTION` | `false` | Applies error-carried-forward by substitution. Has no effect unless `GRADING_EQUIVALENCE_GATE` is also `true`. |
| `LEMELY_GRADING__REREAD_SUBSTITUTION` | `GRADING_REREAD_SUBSTITUTION` | `false` | Marks an answer on its second, cropped read when that read disagrees with the first read and is not blank. The teacher-review flag fires on the disagreement either way. |

All three apply to every marking path: paper uploads, the teacher grading job,
quiz marking and the CLI. Turning one on changes marks for real students, so
measure it first with an accuracy sweep. The harness reads the same
settings, and a flag-on sweep gets a different `params_fingerprint` from a
flag-off one, so the two can be compared.

To try a flag on staging only:

1. **Settings → Environments → `staging` → Environment variables → Add**:
   `GRADING_EQUIVALENCE_GATE` = `true`.
2. Re-run the deploy workflow for staging (`workflow_dispatch` with
   `environment: staging`, or push to `develop` — see "Triggers" above).
3. Confirm the new revision's mode in Cloud Run logs. Every revision logs one
   `marking_flags` line at startup with both values. Find it with the query
   `jsonPayload.event="marking_flags"`. If ECF is on without the gate, that
   entry's payload has `level: "warning"` and `ecf_inert: true` — our JSON
   logs carry a `level` field, not the `severity` field Cloud Logging reads
   for its own severity column, so the entry does not show at WARNING
   severity; look at the payload fields instead of filtering by severity.

Production is unaffected until its own `production` environment variable is
set and production is redeployed.

## Credentials checklist

Everything the pipeline needs, where to get it, and where it goes. Add
these directly in GitHub — nothing here needs to be typed anywhere else.

| Name | Scope | Where to get it |
| --- | --- | --- |
| `GCP_PROJECT_ID` | Repo variable | Output of `scripts/gcp-bootstrap.sh` |
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | Repo variable | Output of `scripts/gcp-bootstrap.sh` |
| `GCP_SERVICE_ACCOUNT` | Repo variable | Output of `scripts/gcp-bootstrap.sh` |
| `CLOUDFLARE_ACCOUNT_ID` | Repo variable | [dash.cloudflare.com](https://dash.cloudflare.com) → any domain's overview page → right sidebar "Account ID" |
| `CLOUDFLARE_API_TOKEN` | Repo secret | [dash.cloudflare.com/profile/api-tokens](https://dash.cloudflare.com/profile/api-tokens) → Create Token → "Edit Cloudflare Workers" template |
| `SUPABASE_URL` | Env secret (staging + production) | Already known — see table above (`https://<ref>.supabase.co`) |
| `SUPABASE_ANON_KEY` | Env secret (staging + production) | Already known — see below. **Not as harmless as "anon keys are public-facing" suggests — read the note under the values before relying on that.** |
| `SUPABASE_JWT_SECRET` | Env secret (staging + production) | Dashboard → project → Settings → API → **JWT Secret** (click reveal). **The one thing that will silently break auth if left wrong** — `docs/deployment.md` §2 explains why. |
| `SUPABASE_SERVICE_ROLE_KEY` | Env secret (staging + production) | Dashboard → project → Settings → API → **service_role** key (click reveal) |
| `SUPABASE_DB_URL` | Env secret (staging + production) | Dashboard → project → Settings → Database → Connection string → **Session pooler** tab (not "Direct connection" — GitHub Actions runners are IPv4-only and the direct connection is IPv6-only). Paste it exactly as shown, including your DB password; `deploy.yml` rewrites the `postgresql://` prefix itself. If you don't have the DB password (these two projects were created via API, so it was never shown to anyone), reset it from the same Database settings page. |
| `GEMINI_API_KEY` | Env secret (staging + production) | Reuse the key from your local `.env`, or mint a new one at [aistudio.google.com/apikey](https://aistudio.google.com/apikey). Fine to reuse the same key for both environments. |
| `ANTHROPIC_API_KEY` | Env secret (staging + production) — required only when a task tag resolves to a `claude-` model (development option; not used by default) | [console.anthropic.com](https://console.anthropic.com) → API Keys. The default `gemini.correction_model` is `gemini-3.1-flash-lite`, so leaving it empty is fine unless you configure a `claude-` model. Set a spend limit on the Anthropic workspace. Never put the value in the repo. |
| `RESEND_API_KEY` | Env secret (staging + production) — **optional** | [resend.com](https://resend.com) → API Keys → Create, with *Sending access* only. Leave it unset and the deploy still succeeds: an absent secret renders as the empty string, which the backend reads as *not configured* and falls back to the offline mock provider, so nothing sends. Setting it is the entire switch-on. **Reusing one key across both environments shares one 100/day free-tier allowance** — a staging smoke test spends production's quota, so mint a second Resend account for staging or leave staging unset. See `docs/email-delivery.md`. |
| `EDGE_ORIGIN_SECRET` | Env secret (staging + production) — optional | A long random string you make up (`openssl rand -hex 32`; letters, digits and `_ . ~ + / : = @ -` only). One value feeds both the backend (`LEMELY_EDGE__ORIGIN_SECRET`) and the Worker (`ORIGIN_SECRET`), so they cannot drift. Unset, the edge check is off. See "Edge secret and scheduled jobs" below. |
| `EDGE_ORIGIN_SECRET_PREVIOUS` | Env secret (staging + production) — optional, only while rotating | The value being rotated out: the backend still accepts it, the Worker never sends it. Leave unset otherwise. |
| `TURNSTILE_SECRET_KEY` / `TURNSTILE_SITE_KEY` | Env secret (staging + production) — optional | Cloudflare dashboard → Turnstile → add a widget for `lemelyig.com` / `staging.lemelyig.com`. The site key is public, the secret key is not. Unset, the waitlist skips the bot check. |
| `WAITLIST_DIGEST_SECRET` | Env secret (staging + production) — optional | A random string. The backend's digest endpoint and the Cloud Scheduler job's `X-Cron-Secret` header both use it. Unset, the endpoint answers 404 and the scheduler job is skipped with a warning. |
| `SWEEP_JOBS_SECRET` | Env secret (staging + production) — **required** | At least 32 printable ASCII characters, no whitespace, different from the digest one (`openssl rand -hex 32`). Reaches the backend as `LEMELY_NOTIFICATIONS__JOBS_SECRET` and is the Cloud Scheduler sweep job's `X-Cron-Secret` header. A **preflight step** in the `migrate` job fails the deploy, before any migration runs, anything is built or any traffic moves, when it is missing or malformed, and the reconciler treats a missing value as an error, so **no billing or notification sweep silently stops while the service is idle** (`docs/deployment.md` §5.2). |
| `SWEEP_JOBS_SECRET_PREVIOUS` | Env secret (staging + production) — optional | Only during a rotation: the old value of `SWEEP_JOBS_SECRET`. Reaches the backend as `LEMELY_NOTIFICATIONS__JOBS_SECRET_PREVIOUS`; the sweep route accepts either value. Same format rules (it must differ from the current one). Clear it and redeploy once a Scheduler run has succeeded with the new value (`docs/deployment.md` §5.2, "Rotating the secret"). |
| `AUTOMATION_SECRET` | Env secret (**staging only**) — optional | A random string (`openssl rand -hex 32`). The admin automations tick (`POST /api/internal/automations/tick`) and its staging-only every-minute Cloud Scheduler job's `X-Cron-Secret` header both use it; deployed as `LEMELY_AUTOMATION__SECRET`, rendered blank in production whatever is set there. Unset, the endpoint answers 404 and the reconcile skips the job with a warning. Every automation job starts disabled either way. |
| `FLASHCARD_WORKER_SECRET` | Env secret (staging + production) — **required** while `TASKS_BACKEND` is unset (`inline`, the default); kept as a safety net under `cloud` | A random string (`openssl rand -hex 32`). The flashcard writer endpoint (`POST /api/internal/flashcards/generate`) and its every-minute Cloud Scheduler job's `X-Cron-Secret` header both use it; deployed as `LEMELY_FLASHCARD_WORKER_SECRET`. Create it in GitHub for both environments before the first deploy. Unset, the endpoint answers 404, the reconcile skips the scheduler job with a warning, and under `inline` AI decks are never written and time out. |

**No new secret or variable for GCS.** The upload bucket and the runtime service
account `deploy.yml` deploys as are both just names `deploy.yml` derives itself from
`GCP_PROJECT_ID` (already in the table above) and the environment it is running
against: `<GCP_PROJECT_ID>-uploads-<env>` and
`lemely-backend-<env>@<GCP_PROJECT_ID>.iam.gserviceaccount.com`. `scripts/gcp-bootstrap.sh`
provisions the real resources those two names point at (§1); nothing else to add here.

Dashboard links for the two Supabase projects, since you'll need both pages
open: [staging settings](https://supabase.com/dashboard/project/respcqftujbbyvsbkibk/settings/api) ·
[production settings](https://supabase.com/dashboard/project/ynrmqjiqcvmcakondjbp/settings/api)
(Database → Connection string is the tab next to API on the same project's
Settings page).

Already-known `SUPABASE_URL` / `SUPABASE_ANON_KEY` values, to save you a
lookup:

```
# staging
SUPABASE_URL=https://respcqftujbbyvsbkibk.supabase.co
SUPABASE_ANON_KEY=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InJlc3BjcWZ0dWpiYnl2c2JraWJrIiwicm9sZSI6ImFub24iLCJpYXQiOjE3ODcwNjkwNzAsImV4cCI6MjEwMjY0NTA3MH0._2p6zahQF03VcfF7brWPVH4WWFK_x8l4K2kHzlDGSPM

# production
SUPABASE_URL=https://ynrmqjiqcvmcakondjbp.supabase.co
SUPABASE_ANON_KEY=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6Inlucm1xamlxY3ZtY2Frb25kamJwIiwicm9sZSI6ImFub24iLCJpYXQiOjE3ODcwNTMxODAsImV4cCI6MjEwMjYyOTE4MH0.rOYMoHqZ5lB3Wvqq3FtA4AOpCxxm3dMwckcZdsM5pLE
```

> ### An anon key is only public-safe when RLS is on
>
> The usual advice — anon keys are meant to be shipped to browsers — assumes
> Row Level Security is enabled and policied. **This schema has neither.**
> Alembic creates plain tables; nothing turns RLS on, and there are no
> policies. Supabase's stock default privileges then grant `anon` and
> `authenticated` full `SELECT, INSERT, UPDATE, DELETE, TRUNCATE` on every
> table it creates.
>
> With RLS off and those grants in place, the anon key is not a public
> identifier — it is an unauthenticated read/write credential for the entire
> database, reachable over PostgREST by anyone who can read this file. Both
> keys above are committed to a public repository.
>
> **What closes it**, and what has been applied to both projects:
>
> ```sql
> REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;
> ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM anon, authenticated;
> ```
>
> The second statement is the load-bearing half: without it the next
> migration that adds a table hands `anon` full access to it again. Alembic
> connects as `postgres`, and that is the role the default-privilege revoke
> is recorded against, so new tables it creates are covered. Verify with:
>
> ```sql
> SELECT pg_get_userbyid(defaclrole), defaclacl FROM pg_default_acl d
> JOIN pg_namespace n ON n.oid = d.defaclnamespace
> WHERE n.nspname = 'public' AND d.defaclobjtype = 'r';
> ```
>
> The `postgres` row must not list `anon` or `authenticated`. (A
> `supabase_admin` row still grants them — that is Supabase's own default for
> tables *it* creates, and application migrations do not run as that role.)
>
> This is safe for this application because nothing in it talks to
> PostgREST: the backend reaches Postgres through SQLAlchemy, and uses
> Supabase only for GoTrue auth and Storage. Revoking these grants breaks
> nothing here. **It would break a project that uses `supabase-js` against
> the database** — enable RLS with policies instead, in that case.
>
> Rotating both keys in the Supabase dashboard remains worthwhile regardless:
> removing them from this file does not remove them from git history.

## First deploy

Once section 4's environments/secrets/variables are in place:

```bash
git push origin develop   # or: Actions tab → deploy → Run workflow → staging
```

Watch it in the **Actions** tab. `smoke-test` (the last job) hitting
`https://staging.lemelyig.com/api/health` through the real domain is the
signal the whole chain is wired correctly — DNS, the Worker's proxy, and
the backend behind it, not just each piece in isolation
(`docs/deployment.md`'s own "verified, not inferred" standard). Once
staging looks right, merge `develop` → `main` to exercise the production
path (approval click included).

Both environments have since been deployed this way. Three things the first
runs turned up, none of which are obvious from the config:

- **`--execution-environment=gen2` is load-bearing, not a preference.** On
  gen1 the container died 55s into startup with `Uncaught signal: 7`
  (SIGBUS, from gVisor's sentry) before uvicorn ever bound. On gen2 the same
  image reports healthy in under 7s. `deploy.yml` carries the full reasoning
  — including that memory was *not* the cause, despite an early commit
  saying so.
- **The Custom Domain step fails on a hostname that already has a DNS
  record** — see §3. Clear the record first.
- **A `docker push` can return a bare 502 from Artifact Registry** and fail
  the job mid-upload with no revision created. That one is genuinely
  transient; re-running the failed jobs is the fix, and the `Why the rollout
  failed` step in `deploy-backend` will say `latest revision: <none
  created>`, which is how you tell it apart from a container that started
  and then died.

## Access gate and staging purge

Before launch only verified `@lemelyig.com` accounts get in, in staging and production. The gate is
`LEMELY_ACCESS__ALLOWED_EMAIL_DOMAINS` (`[access] allowed_email_domains` in `lemely.toml`), a
comma-separated list that `deploy.yml` sets to `lemelyig.com` for both environments.

What it does, server side:

- **Signup, login, refresh, parent OTP and invite/seat account creation** answer `403` with
  `{"detail": {"code": "access_restricted", "reason": "domain"}}` for any other address, and create
  nothing (no GoTrue user, no `users` row, no token, no mail).
- **Every authenticated route** answers the same `403` to a signed-in caller whose stored email is
  not on the list, or (`"reason": "unverified"`) is on it but was never verified
  (`users.email_verified_at`). That cuts off sessions that are already open, on the next request.
  Only `POST /api/auth/verify-email/code` and `.../resend` skip the verified check, so an
  `@lemelyig.com` account can still prove its inbox; they still require an allowed domain.
- **Public and unaffected:** the landing, `/api/waitlist*`, `/api/contact`, `/api/health`,
  `/api/internal/*` and static assets. `GET /api/access/config` returns `{"restricted": bool}`
  (never the domains) so the SPA can show the "coming soon" screen.
- Matching is exact and case-insensitive: `x@sub.lemelyig.com`, `x@lemelyig.com.evil.com`,
  `x@lemelyig.co`, quoted-local-part tricks and non-ASCII lookalikes are all refused.
- The gate only refuses accounts; the purge below is what removes them.

**Opening access at launch:** set the variable to an empty value (change the one line in
`deploy.yml`, or `LEMELY_ACCESS__ALLOWED_EMAIL_DOMAINS=` on the Cloud Run service) and redeploy. An
empty list means open: no check runs anywhere, and `/api/access/config` reports
`{"restricted": false}`.

Supabase Auth is only used by the backend (the browser never talks to it), so the gate covers
every path. As defense in depth the owner may still turn off "Allow new users to sign up" in the
Supabase dashboard (Authentication > Sign In / Providers) for both projects: the backend creates
users with the service-role key, which that switch does not block.

### Purging non-allow-listed accounts (staging and production)

`lemely admin purge-users` deletes every account outside the allow-list with its data **and its
files**. The owner has decided this applies to production too: before launch, accounts, data and
files of users without an `@lemelyig.com` email are not kept. It is a dry run unless `--execute`
is given.

**Order for production. Do not reorder.**

1. **Release deploy.** It brings the database to Alembic head. The purge needs the current schema and
   refuses to run on any other.
2. **Database backup** (Supabase dashboard, Database > Backups, or a `pg_dump`), confirmed before
   continuing. Object deletes are permanent unless the buckets have versioning or soft delete
   turned on (check this; the bootstrap script does not set it).
3. **Dry run** (below). It prints a count summary first (accounts kept, unverified allow-listed
   accounts that are kept, accounts to delete, dependent rows, storage objects per bucket), then
   a warning if the storage configuration is unsafe, the **kept accounts whose data is affected**
   (for example a kept student's class or booking owned by a purged teacher or tutor), rows per
   table, and the full list of accounts (id, email, role, created_at). Nothing is deleted.
4. **Owner confirms** the list, including the affected kept accounts. Unverified `@lemelyig.com`
   accounts are kept. **Check the privileged section first:** the summary lists any
   `platform_admin` or `school_admin` account in the delete list under a `!!!` banner. The rule is
   unchanged (only verified `@lemelyig.com` accounts survive), so an admin on another address,
   including the owner's own personal address, would lose console access. Move that admin to an
   `@lemelyig.com` address and verify it before executing.
5. **Execute**: the same command with `--execute`.

#### Recommended: run it as a one-off Cloud Run job

The job runs the backend image as the service's own runtime service account with the service's
own environment, so the database URL, Supabase service-role key, `gcs` backend and the three
bucket names are exactly what production uses, and nothing is saved on a laptop. The runtime
service account holds `roles/storage.objectAdmin` (delete and list objects) on the uploads and
avatars buckets, and on the evidence bucket also `roles/storage.legacyBucketReader`
(`scripts/gcp-bootstrap.sh`). The purge needs nothing more: it never reads bucket metadata
except on the evidence bucket, where the app's own privacy check does. The person running the
commands needs `roles/run.developer`, `roles/iam.serviceAccountUser` on the runtime service
account, and `roles/logging.viewer`.

```bash
PROJECT=<gcp-project-id>; ENV=staging            # or: ENV=production
REGION=us-central1; SERVICE=lemely-backend-$ENV
SA=lemely-backend-$ENV@$PROJECT.iam.gserviceaccount.com
IMAGE=$(gcloud run services describe $SERVICE --project $PROJECT --region $REGION \
  --format='value(spec.template.spec.containers[0].image)')
# The service's env vars, joined with a delimiter that cannot occur in a URL or key. They pass
# through this shell's memory only; nothing is written to disk.
ENVVARS=$(gcloud run services describe $SERVICE --project $PROJECT --region $REGION --format=json \
  | jq -r '.spec.template.spec.containers[0].env
      | if any(.[]; has("valueFrom")) then error("a Secret Manager reference needs --set-secrets") else . end
      | map("\(.name)=\(.value)") | join("##")')
[ -n "$ENVVARS" ] || { echo "env copy failed; do not continue" >&2; return 1 2>/dev/null || exit 1; }

# Dry run (staging):
gcloud run jobs deploy lemely-purge-$ENV --project $PROJECT --region $REGION \
  --image "$IMAGE" --service-account "$SA" --set-env-vars "^##^$ENVVARS" \
  --command python --max-retries 0 --task-timeout 3600 --memory 1Gi \
  --args=-m,lemely.app.cli,admin,purge-users,--keep-domain,lemelyig.com
# Dry run (production): the same, with the extra flag
#   --args=-m,lemely.app.cli,admin,purge-users,--keep-domain,lemelyig.com,--i-know-this-is-production
gcloud run jobs execute lemely-purge-$ENV --project $PROJECT --region $REGION --wait
gcloud logging read "resource.type=cloud_run_job AND resource.labels.job_name=lemely-purge-$ENV" \
  --project $PROJECT --freshness=1h --order=asc --format='value(textPayload)'

# Execute (staging), after the owner has confirmed the dry-run output:
gcloud run jobs update lemely-purge-$ENV --project $PROJECT --region $REGION \
  --args=-m,lemely.app.cli,admin,purge-users,--keep-domain,lemelyig.com,--execute
# Execute (production):
#   --args=-m,lemely.app.cli,admin,purge-users,--keep-domain,lemelyig.com,--execute,--i-know-this-is-production
gcloud run jobs execute lemely-purge-$ENV --project $PROJECT --region $REGION --wait
# read the logs as above; then remove the job
gcloud run jobs delete lemely-purge-$ENV --project $PROJECT --region $REGION --quiet
```

`--max-retries 0` matters: a failed run is read and re-run by a person, not retried blindly. The
env-var copy fails loudly if any variable is a Secret Manager reference (`valueFrom`); the deploy
workflow sets all of them as plain values today. If that ever changes, map those with
`--set-secrets` and drop them from the copy.

#### Fallback: run it locally

Only if the job route is unavailable. Export every one of these (use the target environment's
values; never reuse staging's for production) and authenticate with
`gcloud auth application-default login` as a principal that holds
`roles/storage.objectAdmin` on the three buckets (and `roles/storage.legacyBucketReader` on the
evidence one):

```bash
export LEMELY_DATABASE__URL='postgresql+psycopg://...'   # session pooler URL of the target
export LEMELY_SUPABASE__URL='https://<ref>.supabase.co'
export LEMELY_SUPABASE__SERVICE_ROLE_KEY='...'
export LEMELY_STORAGE__BACKEND=gcs
export LEMELY_STORAGE__GCS_PROJECT=<gcp-project-id>
export LEMELY_STORAGE__GCS_PROJECT_NUMBER=<gcp-project-number>
export LEMELY_STORAGE__BUCKET=<project>-uploads-<env>
export LEMELY_STORAGE__AVATAR_BUCKET=<project>-avatars-<env>
export LEMELY_STORAGE__TUTOR_EVIDENCE_BUCKET=<project>-tutor-evidence-<env>
lemely admin purge-users --keep-domain lemelyig.com [--i-know-this-is-production]
```

#### What the tool does and refuses

- **Execute order: database, then objects, then Auth.** It first collects the object keys the
  doomed rows name (uploaded scans and an upload's sibling `mark_scheme.pdf`, teacher papers and
  their schemes, avatars, tutor evidence) and lists each purged user's key prefix
  (`uploads/{id}/`, `teacher/{id}/`, `{id}/` in the avatar bucket, `tutor-evidence/{profile}/`)
  for objects no row references; a key that a surviving row also references is kept. Bucket
  reachability is proven before anything changes.
- It then deletes the rows in **one transaction** (children first, composite foreign keys
  included; the keys are read from the database, so a new table is covered). A foreign key that
  is `NO ACTION` is deleted or cleared explicitly even when a `CASCADE` path also reaches the
  row, because PostgreSQL checks it per deleted row. **If the database step fails it rolls back,
  and no storage object and no Auth user has been touched**: a failure can never leave rows
  pointing at deleted files. If the failure comes from the commit itself the server may still
  have committed; the message then says so and asks for a dry run to see what remains.
- Only after the commit it deletes the objects (a missing object counts as done), then the
  matching Supabase Auth users (an already-deleted user counts as done). Every failure is
  listed and the exit code is 1 if any step failed. **If an object fails, the Auth step is
  skipped** (the output says `Supabase Auth users deleted: skipped (...)`, and the JSON has
  `authSkipped` and `authSkippedReason`), which keeps the purged accounts listed as Auth orphans:
  a re-run has no rows left, so it sweeps `uploads/{id}/`, `teacher/{id}/` and `{id}/` of those
  orphans and finishes the job. Re-running also removes Auth users that have no `users` row and
  are not on the allow-list (with `--include-unverified-allowlisted` also keep-domain ones
  without a row).
- **A failed key outside those folders is never retried.** Every production writer follows the
  per-user layout (`uploads/{user}/{paper}/...` in `student.py`, `teacher/{user}/{paper}/...` in
  `teacher.py`, `{user}/{uuid}.{ext}` avatars in `me.py`), so those keys are found again. Tutor
  evidence (`tutor-evidence/{profile}/...`, keyed by the deleted profile) and any hand-seeded or
  legacy key are not. On any storage failure the command prints a `Delete these by hand` list of
  exactly those failed keys (JSON: `objectsFailedByHand`); delete them in the bucket yourself.
- **Orphans are listed.** Auth users with no `users` row (left by an earlier run, or mid-signup)
  are printed with their id, email and the folders that will be swept, in a dry run and with
  `--execute`, in text and in the JSON (`orphans`). Read that list before executing.
- **If the Supabase Auth listing fails, `--execute` stops before any change** (rows and files
  gone but Auth sessions live is the worse state). A dry run warns and continues.
- A verified allow-listed account is never deleted. `--include-unverified-allowlisted` also
  deletes the unverified ones. Run the purge in a quiet window: with that flag, a colleague signing
  up mid-run (their Auth user exists a moment before their row) would be deleted too.
- **Schema check:** it refuses unless the database is at Alembic head, naming the revision it
  found and the one it expects.
- **Environment check, two flags.** A target positively identified as production is refused unless
  `--i-know-this-is-production` is given. A target the tool cannot recognise as local, staging or
  production (a mistyped URL looks like this) is refused unless `--target-is-unrecognised` is
  given; the production flag never covers it, so typing it for production cannot also get past a
  wrong URL.
- **Storage check:** outside a local database `--execute` refuses unless the backend is `gcs`, all
  three bucket names are set explicitly and each names the detected environment (`staging` or
  `production`), and every bucket answers with the configured credentials. "Answers" means a
  one-object listing (`storage.objects.list`), never a bucket-metadata read, so no extra IAM is
  needed. The dry run runs the same probe and prints any failure as a warning, so it proves what
  `--execute` needs. A default `local` backend would delete nothing and still report
  success, which is why this is enforced.
- **uuid columns with no foreign key** are listed in `NON_FK_UUID_COLUMNS` with their disposition
  (`lemely/db/user_purge.py`), and a test fails if a migration adds one that is not. Today:
  `friendships.pair_low/pair_high` are derived copies of the cascading requester and addressee, so
  the friendship goes with the user; `tutoring_admin_access` ids are an append-only admin read log
  kept by design (tutoring SPEC SC-23; it holds ids of profiles, bookings, evidence and reports,
  no account data, and `admin_user_id` is cleared); `ai_detection_removal_audit_log.source_id` is a
  `review_queue` row id written once by migration 0037.
- **Waitlist applicants are never touched**; they are not users. The tool stops with an error if
  a future migration ever links that table to `users`.
- **Gate cost:** while access is restricted every authenticated request does one extra `users`
  read (and a route that also needs a verified email reads the same row twice). It goes away when
  access opens; if it matters, the gate can later hand its row to the dependencies that follow.
- **Gate side effect:** while access is restricted the API never returns verification dev links
  or codes, and a deployed service with a restricted gate and no `LEMELY_EMAIL__API_KEY` refuses
  to start (set the key in both environments before this deploys).

## Edge secret and scheduled jobs

Two pieces of `deploy.yml` automate infrastructure that used to be manual.

### The edge secret

The Cloudflare Worker adds `X-Lemely-Edge-Secret` to every request it proxies, and routes that use
the edge guard (`lemely/web/edge.py`; today the public waitlist routes) refuse a request without
it. Only then is `CF-Connecting-IP` trusted as the caller's address for rate limiting. This closes
the gap above where the `*.run.app` URL bypasses the Worker.

- GitHub secret `EDGE_ORIGIN_SECRET` (per environment) feeds both halves: the **`edge-secret`**
  job runs `wrangler secret put ORIGIN_SECRET`, and `deploy-backend` passes
  `LEMELY_EDGE__ORIGIN_SECRET`. The `edge-secret` job runs **before** `deploy-backend` and
  `deploy-frontend` (both `needs` it), so the Worker is already sending the secret when a backend
  that checks it takes traffic. An empty secret skips the push and the backend treats empty as
  "no check", so deploying before the secret exists changes nothing. In CI `wrangler secret put`
  creates a draft Worker if none exists yet; the first `wrangler deploy` replaces it, keeping the
  secret.
- **Enabling it for the first time (two deploys).** The Worker that is live when you first set
  the secret is still the old code, which does not send the header, so a backend that enforces the
  secret would refuse every waitlist call until the new Worker is out. Deploy this code once with
  `EDGE_ORIGIN_SECRET` unset (the new Worker ships, the backend checks nothing; an empty secret
  means unset, and the waitlist routes serve normally), then add `EDGE_ORIGIN_SECRET` and deploy
  again.
- **Rotating the edge secret without refusing requests.** The backend accepts the current secret
  and an optional previous one (`EDGE_ORIGIN_SECRET_PREVIOUS` -> `LEMELY_EDGE__ORIGIN_SECRET_PREVIOUS`;
  blank means unset). Because the Worker is updated before the backend rolls out, a one-step swap
  would briefly refuse waitlist calls. Use three deploys:
  1. Keep `EDGE_ORIGIN_SECRET` as it is and set `EDGE_ORIGIN_SECRET_PREVIOUS` to the **new** value.
     The backend now accepts both; the Worker still sends the old one.
  2. Set `EDGE_ORIGIN_SECRET` to the **new** value and `EDGE_ORIGIN_SECRET_PREVIOUS` to the **old**
     one. The Worker switches to the new value first, and every backend revision accepts both.
  3. Clear `EDGE_ORIGIN_SECRET_PREVIOUS`.

  If the waitlist form can be refused for the whole backend build and rollout (several minutes),
  set `EDGE_ORIGIN_SECRET` to the new value in one deploy and skip the rest.

### Cloud Scheduler jobs

`.github/scheduler-jobs.json` is the desired state, and `scripts/scheduler_reconcile.py` brings
Cloud Scheduler (`us-central1`) in line with it after the serving-revision and health checks in
`deploy-backend`, before the independent bucket checks. It holds the daily waitlist digest
(`0 7 * * *` UTC, `POST /api/internal/waitlist/digest`), the sweeper trigger `sweep`
(`* * * * *` UTC, `POST /api/internal/jobs/sweep`, secret `SWEEP_JOBS_SECRET`), which runs one
billing and notification sweep pass because Cloud Run scales the in-process loop to nothing
(`docs/deployment.md` §5.2 has the decision, the response and the manual
`gcloud scheduler jobs create http` commands), the OIDC task jobs below, and the staging-only
admin automations tick (every minute, `POST /api/internal/automations/tick`).

- **Host.** Every job calls the canonical backend URL (`status.url` of the Cloud Run service,
  resolved and checked by the "Resolve the canonical backend URL" step). The script refuses an
  empty, non-https or revision-tag (`---`) host, so a job never targets a tag. The
  sweep-driver check resolves the same URL before the deploy.
- **Environments.** An entry may list `"environments"` (default both). In an environment it does
  not list, the job is not desired, so a managed copy there is deleted. `automations-tick` lists
  only `["staging"]`, and `deploy.yml` renders `LEMELY_AUTOMATION__SECRET` blank in production, so
  the route answers 404 there even if called by hand.
- **Alert emails.** A failed alert email is retried under the same Resend idempotency key, which
  Resend keeps for 24 hours: a batch retried after that (the tick paused a day) may arrive twice.

- Jobs are named `lemely-<environment>-<id>`. Missing jobs are created, existing ones are
  rewritten (schedule, URI and the `X-Cron-Secret` header, so a rotated secret propagates), and
  jobs that are no longer in the file are deleted, which is how renames and removals take effect.
- **Ownership.** Cloud Scheduler jobs have no labels, so every job it creates carries
  `managed-by=lemely-deploy` in its description. Deletion only ever touches jobs whose name starts
  with `lemely-<environment>-` **and** whose description has that marker. Anything else in the
  project is left alone. If a desired name is already taken by a job without the marker, the step
  fails and changes nothing.
- A job whose secret is empty is skipped with a `::warning::` and is not deleted, unless the entry
  has `"required": true` (the sweep): then an empty secret is an **error** and fails the step, and
  the `Preflight the sweep secret` step (`scheduler_reconcile.py --preflight`, in the `migrate`
  job before Alembic runs) has already failed the deploy before any migration, build, frontend
  deploy or traffic switch when
  `SWEEP_JOBS_SECRET` is missing, shorter than 32 characters, has whitespace or non-ASCII
  characters, or is equal to `SWEEP_JOBS_SECRET_PREVIOUS`. The same preflight (given
  `--environment`) also refuses a set staging `AUTOMATION_SECRET` with characters that are not
  header-safe; blank counts as unset. Secrets are never printed.
- **One failed job does not block the others.** A job whose plan or gcloud call fails is listed
  (secrets masked) while the remaining creates and updates still run. Any failure skips every
  delete, so a renamed job keeps its old copy, and the step still exits nonzero.
- **Per-job delivery policy.** An entry may set `maxRetryAttempts`, `minBackoff`, `maxBackoff` and
  `attemptDeadline`; they are applied on create and on update. The defaults are the digest's
  policy (3 retries, 6m, 30m, no deadline flag). An update resets whatever the file no longer
  sets: with no retries it clears the backoff (`--clear-min-backoff`, `--clear-max-backoff`), it
  always clears a retry duration set by hand (`--clear-max-retry-duration`), and with no
  `attemptDeadline` it sends Scheduler's default, `--attempt-deadline=180s`, because gcloud
  has no flag that clears a deadline. Removing a field from the file therefore takes effect on the
  next deploy. The sweep sets `maxRetryAttempts: 0` (the next minute's call is the retry, and a
  retried pass would overlap the next one) and `attemptDeadline: "90s"`, at least 30 s above the
  60 s pass budget (a test holds this) and below Cloud Run's 300 s request timeout. Read access to a Scheduler job is read access to its `X-Cron-Secret`, so restrict who
  can read these jobs (`docs/deployment.md` §5.2).
- **Sweep driver.** Before the revision is created, `scheduler_reconcile.py --sweep-driver`
  decides `LEMELY_NOTIFICATIONS__SWEEPER_ENABLED` for it: `false` only when the environment's
  sweep job exists, is enabled, carries the marker and targets this environment's sweep route,
  otherwise `true`, so the first deploy that creates the job keeps the in-process loop. If the
  reconcile then fails while the loop is off, the deploy fails with `billing sweep driver absent`
  and the command that turns the loop back on (`docs/deployment.md` §5.2).
- Each job names a GitHub secret in the file; it must also be mapped into that step's `env`
  (a test checks this). Adding a job is: add the entry, add the secret line if it is new, deploy.
- A pending claim on the digest (the backend claims each UTC day before sending) answers 503
  `digest_pending` instead of pretending it was sent; it becomes takeable after five minutes. The
  digest keeps the default policy, `--max-retry-attempts=3 --min-backoff=6m --max-backoff=30m`
  (`RETRY_FLAGS` in the script), so a failed or pending run is retried, and the first retry lands
  after that five-minute lease.

**One-time setup per environment project** (once per GCP project; `PROJECT_ID` and `SA_EMAIL` are
`GCP_PROJECT_ID` and `GCP_SERVICE_ACCOUNT`):

```
gcloud services enable cloudscheduler.googleapis.com --project=PROJECT_ID

gcloud iam roles create lemelyDeploySchedulerManager --project=PROJECT_ID \
  --title="Lemely deploy: manage Cloud Scheduler jobs" --stage=GA \
  --permissions=cloudscheduler.jobs.create,cloudscheduler.jobs.update,cloudscheduler.jobs.delete,cloudscheduler.jobs.get,cloudscheduler.jobs.list,cloudscheduler.jobs.run,cloudscheduler.locations.get

gcloud projects add-iam-policy-binding PROJECT_ID \
  --member="serviceAccount:SA_EMAIL" \
  --role="projects/PROJECT_ID/roles/lemelyDeploySchedulerManager" --condition=None
```

`roles/cloudscheduler.admin` also works but is broader. The `waitlist-digest` job carries no OIDC or
OAuth token, only the secret header. The jobs marked `"oidc": true` in `scheduler-jobs.json`
(`flashcard-generation`, `sweep-heal`) call the backend's own `run.app` URL with a Google ID token
signed as the runtime account (`--oidc-origin`, `--oidc-service-account`, from `deploy.yml`), so
creating them needs `iam.serviceAccounts.actAs` on that account for the deploy account.
`scripts/gcp-bootstrap.sh` grants that project-wide (`roles/iam.serviceAccountUser`, the same grant
that lets the deploy run revisions as that account), so no new binding should be needed. That is
read from the script; the live IAM policy has not been checked. With either flag unset the reconcile
skips those jobs with a warning and leaves them as they are.

The role was created without `cloudscheduler.jobs.run` before the sweep seed used it. Add it once:
`gcloud iam roles update lemelyDeploySchedulerManager --project=PROJECT_ID --add-permissions=cloudscheduler.jobs.run`.

**Identity before traffic.** A backend that verifies the token answers 403 to a secret-only job, and
the backend before it checks only the secret and ignores the token. So the deploy runs
`scheduler_reconcile.py --identity-only` before the new revision can take traffic: it gives each
existing `oidc` job its URI and identity and touches nothing else (no create, no delete, not the
secret header). If the rollout fails later, the job works against whichever revision serves. The full
reconcile still runs last. Rolling back to the older revision needs no Scheduler change.

To trigger the digest by hand once a deploy has created the job:
`gcloud scheduler jobs run lemely-<environment>-waitlist-digest --project=PROJECT_ID --location=us-central1`.
If Cloudflare's bot protection challenges Cloud Scheduler's requests (403 HTML in the job log), add a
WAF skip rule for `/api/internal/*`.

### Cloud Tasks worker

A second Cloud Run service, `lemely-worker-<environment>`, runs the same image with
`LEMELY_TASKS__SERVE_WORKER_ROUTES=true`, which mounts `/api/internal/tasks/*`. Cloud Tasks calls it
(queue `lemely-<environment>-worker`, reconciled from `.github/tasks-queues.json` by
`scripts/tasks_queue_reconcile.py`) with an OIDC token plus the `X-Cron-Secret` header. The worker
is IAM-only (`--no-allow-unauthenticated`), runs one request per instance (`--concurrency=1`,
`--timeout=1800`, the Cloud Tasks maximum), scales to zero, and never sweeps notifications.

Every step of the worker block is gated on the environment variable `TASKS_BACKEND == 'cloud'` (set per environment, not per repository). Unset, there is
no queue and no worker, `LEMELY_TASKS__BACKEND=inline`, and flashcard generation is still
driven by the `flashcard-generation` Cloud Scheduler job calling `/api/internal/flashcards/generate`
(the API does not enqueue or thread a deck under `inline`). One thing does change with it unset: that
route now also needs a Google ID token, so the job moves to the backend's own URL and carries one
(see "Identity before traffic" above). That job and route are kept after the
switch to `cloud` as a safety net, since a deck's row-lock claim fences double work; retire them in
a follow-up once both environments run `cloud`. The steps, in `deploy-backend`
order: reconcile the queue, deploy the worker, grant `roles/run.invoker` on it to the backend
runtime account and the deploy account, resolve the worker URL, smoke its `/ping` (identity token +
secret, both masked), then deploy the backend with `LEMELY_TASKS__WORKER_URL`. `MARKING_VIA_TASKS`
gates marking and only takes effect when `TASKS_BACKEND` is `cloud`: with it unset, `cloud` moves
flashcards and the sweep but quiz marking still runs on a thread in the API process, so marking
can be cut back without turning the backend off.

`STUDENT_MARKING_VIA_TASKS` is the same switch for student paper marking alone (the backend
setting `LEMELY_TASKS__STUDENT_MARKING_VIA_TASKS`). It is separate from `MARKING_VIA_TASKS`, so
either can be turned off without the other, and it is **off when the variable is unset** or
`TASKS_BACKEND` is not `cloud`. It is set on the backend only: the worker carries no flag and runs
whatever it is delivered, so papers already queued still finish after a rollback. With the
backend inline the service refuses to start if the flag is on. When the variable is `true`, the
deploy adds one step between the worker ping and the backend deploy,
"Smoke the student marking worker route": it POSTs an empty JSON body to
`/api/internal/tasks/student-marking` with the identity token and the secret and expects **422**
(route mounted and guarded, nothing run). A 404
fails the deploy before the backend that would enqueue to it is deployed, so the variable cannot
be turned on ahead of a worker revision that serves the route. Turn it on in staging first, fold
it into the marking soak, and set it for production only on the owner's approval. To roll back,
set the variable to `false` and redeploy (`workflow_dispatch`): new papers go back to the
in-process stream, and nothing in the database changes.

The worker serves only `/ping` and `/quiz-marking`. The public backend serves only `/ping`,
`/flashcards/generate` and `/sweep` (never marking). Cloud Run IAM checks nothing on the public
backend, so the app does: every route there needs the `X-Cron-Secret` header **and** a signed Google
ID token whose audience is `LEMELY_TASKS__BACKEND_URL`, whose issuer is Google and whose verified
email is `LEMELY_TASKS__INVOKER_SERVICE_ACCOUNT`. The secret rides in every task's headers, so anyone
who can list project tasks can read it; it is never enough alone. Unset `backend_url` or invoker
account hides those routes (404). Callers: Cloud Tasks (its `oidcToken`), the two `oidc` Cloud
Scheduler jobs. The deploy never calls these routes itself: its seed step asks Cloud Scheduler to run
`sweep-heal`. Refusals are logged as `cron_oidc_refused` with the reason (never the token); a key
server that cannot be reached answers 503, so the caller retries.
`LEMELY_TASKS__BACKEND_URL` is set on every deploy, `inline` included, because the legacy
`/api/internal/flashcards/generate` route verifies the same token (and `FLASHCARD_WORKER_SECRET`).

Lost marking is recovered, not left `submitted`: both queues retry up to 5 times (a retry after
the database claim is a no-op), submit retries the enqueue once in-request, a claim older than 45
minutes belongs to a dead run and can be taken again, and each sweep (when `MARKING_VIA_TASKS` is
set) re-enqueues submissions still unclaimed 10 minutes after submit or holding a dead claim,
under a per-tick suffixed task name.

Recovery is bounded, because every run is paid for:

- A run that recorded a `marking_error` (it failed cleanly) is never retried automatically.
- A claim can be taken over only within 2 hours of submit (`RECOVERY_WINDOW`). Worst case: **3 paid
  runs per job**, the first plus takeovers after 45 and 90 minutes, plus one in-flight paid call
  for each run taken over.
- Past 2 hours the sweep records "Marking did not finish in time. No marks were saved." as the
  submission's `marking_error`. The quiz stays `submitted`, the teacher sees the message, and nothing
  re-marks it. This includes submissions from before the claim column: turning the flag on never
  marks an old backlog.
- A person restarts one from the admin console: Platform → Marking lists submitted quizzes whose
  marking failed or was lost, and each row's Retry marking button (platform admins, staging and
  production) queues one paid run after a confirmation. It is refused while a run is live (a claim
  under 45 minutes old with no error), for a marked quiz and for one not yet submitted. The route
  (`POST /api/admin/quiz-submissions/{id}/retry-marking`) takes the restart claim and writes an
  `admin_audit_log` row (action `quiz_marking.retry`, target `quiz_submission`; refusals too) in one
  transaction, then queues the run on the usual marking path (Cloud Tasks with `MARKING_VIA_TASKS`,
  else a thread). The task carries the claim, and the worker swaps it for its own in one
  compare-and-set, so a task delivered twice marks once. If the database fails that hand-off, the
  worker answers 503 so Cloud Tasks delivers again (no paid call has run; the compare-and-set lets
  one delivery win). Any other failure still answers 200.
- One confirmed retry is at most one paid run. A retry's claim is never recovered automatically: if
  its run dies without recording why, the claim lapses after 45 minutes and the quiz is listed for a
  person again, but neither the sweep nor a plain delivery takes it over. The claim carries its
  owner: `quiz_submissions.marking_retry_audit_id` (migration 0067) names the retry's audit row.
  Every claim write sets it (a retry to its own row, recovery and the script to NULL), the hand-off
  keeps it, and an unconfirmed retry's release puts back the previous claim together with its owner.
  So a release never hands a retry's claim to recovery, and claims taken after a release are
  ordinary and recover as usual. No foreign key: purging an admin deletes their audit rows, and the
  dangling id keeps the claim waiting for a person. The list shows a retry as marking until its
  claim lapses or the run finishes.
- When queueing is not confirmed (Cloud Tasks may have created the task and then failed to answer),
  the route puts the row back as the retry found it (claim and error) and answers 503 ("check this
  list again in a minute"). A task that exists anyway finds no claim to take over and runs nothing,
  and ordinary recovery carries on as before the press. If that task already took the claim, the run
  is left alone and audited `unconfirmed`. Both the list and the sweep read the partial index
  `ix_quiz_submissions_submitted` (0066). Retry audit rows outlive a user purge: they are the admin
  trail and hold no account data.
- The fallback when the console is unavailable is `python scripts/retry_quiz_marking.py
  <submission-id>` (same rules, marks in the calling process, writes no audit row).
- A database error while checking the claim stops the run: no marks, nothing written. The claim lapses and the
  next takeover follows the rules above. Inline marking has no sweep, so there the stop is recorded
  as a `marking_error` instead.

Set `MARKING_VIA_TASKS=true` for the first time at least 2 hours after a revision with this code has
held all traffic: marking threads of an older revision hold no claim, so a recent submission could
otherwise be marked twice.

Turning `MARKING_VIA_TASKS` off again sends new submissions back to a thread and stops the sweep's
requeue and its ending of lost jobs (both run only while it is set). A submission still unmarked at
that moment gets no automatic recovery, so let the worker queue empty first; anything left is
restarted from the admin console's Marking page (or `scripts/retry_quiz_marking.py`).

Rolling the worker back to a revision from before the retry button while retry tasks are queued
drops those retries: the old route ignores the task's `claim`, finds the claim held, and skips.
Nothing is marked twice (the old revision may recover the quiz itself once the claim lapses, inside
the 2-hour window), but the confirmed retry does not run as such. Stop producers first (no retries
from the console during the rollback) and let the queue drain. After rolling forward again, check
Platform → Marking: a dropped retry shows there once its claim lapses (45 minutes).

Migration 0067 adds one nullable column (no rewrite, `lock_timeout` 5s). `deploy.yml` runs
`migrate` before the backend and worker roll out, and the old revision never names the column, so it
keeps serving on the migrated table; the new code needs the column. To roll back past it, roll the
code back first (with the steps above), then `alembic downgrade 0066_quiz_submitted_index`: dropping
the column forgets which lapsed claims are retries', so the old revision may recover them.

The claim is also a fencing token: `quiz_submissions.marking_claimed_at` (migration 0062, no new
column), set by one compare-and-set UPDATE. A Cloud Run request timeout does not stop a handler, so
a run can outlive its claim and a newer delivery take the job. Every run therefore checks it still
holds its token before each paid model call and writes its result (and any `marking_error`) only
`WHERE marking_claimed_at = <token>`, in the same transaction as the attempt. A superseded run
stops, writes nothing and answers `superseded`. Two deliveries of one live job give one marking run (the second answers `skipped`).

Flashcard decks do not use the worker. They have their own queue, `lemely-<environment>-flashcards`
(same reconcile file), whose tasks go to the backend service at
`https://lemely-backend-<environment>-<project number>.us-central1.run.app`
(`LEMELY_TASKS__BACKEND_URL`), so a deck never waits behind a marking run. The backend mounts the
same secret-guarded routes with `LEMELY_TASKS__SERVE_TASK_ROUTES=true`, which, unlike the worker
flag, keeps its notification sweeper on, except when `TASKS_BACKEND` is `cloud`: then the in-process
loop is off and the sweep is a self-rescheduling task. `POST /api/internal/tasks/sweep` runs one
pass and books the next two quarter hours as `sweep-<UTC yyyymmddThhmm>` on the flashcards queue (so a
double seed or delivery is a no-op, and one dropped delivery or failed booking cannot end the
chain). The `seed-sweep` job ("Seed the notification sweep task") heals a broken chain on each deploy
by running the `sweep-heal` Scheduler job now (`gcloud scheduler jobs run`). It needs
`cloudscheduler.jobs.run` and no permission to impersonate the runtime account. If that permission is
missing it warns and exits 0, since the job runs by itself within the hour; any other error fails
the job. The run is asynchronous, so the sweep's own result is in the job's log. About 2,976
wake-ups a month, expected to cost up to about $1/month past the free tier.

The sweep chain also has a healer: the `sweep-heal` Cloud Scheduler job (hourly, only reconciled
when `TASKS_BACKEND=cloud`) POSTs `/sweep`, which re-books the next ticks by name, so a broken chain
heals within the hour instead of at the next deploy. Optional extra alerting (an owner account,
Cloud Monitoring; not created by CI):

- A log-based metric on `jsonPayload.event="sweep_reschedule_failed"` (backend service), with an
  alert on any occurrence.
- An absence alert on sweep runs, for
  example a log-based counter on requests to `POST /api/internal/tasks/sweep` that fires when it has
  no data for 1 hour.

One-time setup per environment (an owner account; the deploy account cannot grant project IAM):

```bash
PROJECT_ID=...            # the GCP project
ENV=staging               # then production
DEPLOYER=$(gh variable get GCP_SERVICE_ACCOUNT)   # deploy SA email
RUNTIME=lemely-backend-$ENV@$PROJECT_ID.iam.gserviceaccount.com

gcloud services enable cloudtasks.googleapis.com --project=$PROJECT_ID

# Deploy SA may create and update queues (narrow custom role, like the Scheduler role above)
gcloud iam roles create lemelyDeployTasksManager --project=$PROJECT_ID \
  --title="Lemely deploy: manage Cloud Tasks queues" --stage=GA \
  --permissions=cloudtasks.queues.create,cloudtasks.queues.update,cloudtasks.queues.get,cloudtasks.queues.list,cloudtasks.locations.get
gcloud projects add-iam-policy-binding $PROJECT_ID --member="serviceAccount:$DEPLOYER" \
  --role="projects/$PROJECT_ID/roles/lemelyDeployTasksManager" --condition=None

# Backend runtime SA may create tasks, and may mint the OIDC token as itself
gcloud projects add-iam-policy-binding $PROJECT_ID --member="serviceAccount:$RUNTIME" \
  --role=roles/cloudtasks.enqueuer --condition=None
gcloud iam service-accounts add-iam-policy-binding $RUNTIME --project=$PROJECT_ID \
  --member="serviceAccount:$RUNTIME" --role=roles/iam.serviceAccountUser

# Deploy SA: nothing on $RUNTIME. It already has actAs project-wide (scripts/gcp-bootstrap.sh), and
# the sweep seed mints no token. Check the live policy before relying on this.
```

If Cloud Tasks answers its deliveries with 401, grant the Cloud Tasks service agent
(`service-<project-number>@gcp-sa-cloudtasks.iam.gserviceaccount.com`)
`roles/iam.serviceAccountTokenCreator` on `$RUNTIME`; projects created before the service-agent role
covered OIDC need it. The same applies to Cloud Scheduler: if the `oidc` jobs log
`UNAUTHENTICATED`, grant the Cloud Scheduler service agent
(`service-<project-number>@gcp-sa-cloudscheduler.iam.gserviceaccount.com`)
`roles/iam.serviceAccountTokenCreator` on `$RUNTIME`.

GitHub, per environment: secret `TASKS_SECRET` (`openssl rand -hex 32`, pasted into the UI, never
echoed); variable `TASKS_BACKEND` left unset until the above is done, then `cloud`; variable
`MARKING_VIA_TASKS` set to `true` only once marking is moved onto the queue (and, separately,
`STUDENT_MARKING_VIA_TASKS` for student papers, unset until that move is soaked). Variable
`MARK_SCHEME_FALLBACK_ENABLED` (per environment) stays unset until the fin4 mark-scheme fallback is to be tried there, then `true`; unset turns it off again on the next deploy. It does not depend on `TASKS_BACKEND` or `MARKING_VIA_TASKS`. The deploy account
needs `roles/run.admin` (it has it), which covers the `run.invoker` bindings the workflow makes. With
`TASKS_BACKEND=cloud` the backend refuses to start if the project, worker URL, invoker account or
secret is missing.

Going back from `cloud` to `inline` leaves the `sweep-heal` job in place (the reconcile skips it, it
never deletes a skipped job), so it logs an hourly 404. Pause it by hand:
`gcloud scheduler jobs pause lemely-<environment>-sweep-heal --location=us-central1`.

Going back to `cloud` does not resume it: the reconcile updates a job but never changes its state,
and no deploy step resumes one. After that deploy, resume it by hand:
`gcloud scheduler jobs resume lemely-<environment>-sweep-heal --location=us-central1`.

Before going live: the worker uses the same database URL as the backend with up to 3 more
instances, so check the pool size times (backend + worker max instances) against Supabase's
connection limit.

### IndexNow after a production frontend change

The `indexnow` job tells IndexNow (Bing, Yandex and others) which public URLs to recrawl.

- **Production only.** `if: needs.resolve-env.outputs.environment == 'production'`; staging never
  runs it, so staging URLs are never submitted. It `needs` `deploy-frontend` and `smoke-test`, so it
  runs only after a good deploy and never masks a failed one.
- **Only when the frontend changed.** `scripts/indexnow_submit.py` diffs HEAD against the commit of
  the last *submitted* production deploy. That commit is recorded as an artifact named
  `frontend-submitted-<sha>` (kept 90 days), uploaded only after IndexNow accepted a submission,
  and found through the Actions artifacts API (`actions: read`). This beats `github.event.before`
  (a skipped or failed earlier deploy cannot hide a change) and a Worker tag (no Cloudflare
  read access needed). If there is no marker, it expired, or git cannot diff the commit, the script
  submits. The frontend path list (`FRONTEND_INCLUDE` / `FRONTEND_EXCLUDE`, excluding `web/tests`,
  `web/e2e`, `web/dev-previews`) lives only in that script.
- **The submission.** The script checks `https://lemelyig.com/<key>.txt` serves the key, then POSTs
  `{host, key, keyLocation, urlList}` (URLs from `web/public/sitemap.xml`) to
  `https://api.indexnow.org/indexnow`. 200 and 202 are success; 400, 403, 422 and 429 log a
  `::warning::`. The key is public (`web/public/<key>.txt`), so no secret is involved.
- **Never fails the deploy.** The job is `continue-on-error` and the script always exits 0. Try it
  with `python scripts/indexnow_submit.py --dry-run [--force]`.

## The test workflow (`ci.yml`): shards and coverage

`ci.yml` is separate from `deploy.yml`. **Pull requests run the full suite, with
coverage, on 3.14 only** (11 shards + one `checks` job, which runs `pre-commit` and
the `web` gates, = 12 jobs that start together, then `coverage`; under the
public-repo limit of 20 concurrent jobs, which every other branch's runs also
count against, so fewer jobs start sooner). 3.12 and 3.13 run the
full suite on pushes to `develop` and `main`, nightly (`schedule`) and on
`workflow_dispatch`; those runs use 33 shard jobs. The suite (about 28k tests) took 80 to 135 minutes as one
serial `pytest` run, so the `test` job splits it:

- **11 shards per Python** (`matrix.python-version` 3.12, 3.13, 3.14;
  `matrix.shard` 1 to 11). Each job has its own `postgres:17` service and runs
  `pytest` under xdist (`-n`) for its slice only.
- **How a test lands in a shard.** The job sets `LEMELY_TEST_SHARD=<i>/<n>`,
  with `n` 11. `tests/conftest.py`
  (`pytest_collection_modifyitems`) assigns files to shards by a greedy
  longest-first split of the per-file run times in `tests/shard_durations.json`
  (a file missing from it weighs the mean; with no file every file weighs the
  same). Regenerate it from the `junit-<python>-<shard>` artifacts every test
  job uploads: `gh run download <id> -p 'junit-3.14-*' -D /tmp/junit && python
  scripts/ci_shard_durations.py /tmp/junit`. Every test **file** is in
  exactly one shard, a file's module and class fixtures are never split
  across jobs, and the slices together run every test once. The shard
  count is written in `ci.yml` twice: the `shard` list (with its `include`
  entries) and the `n` in `LEMELY_TEST_SHARD`; change both together. A
  malformed value (`0/4`, `9/8`, `abc`, `1/4/2`) makes pytest
  exit 4 with a usage error rather than run everything or nothing. Unset (every
  local run) keeps the whole suite. xdist workers each create their own
  throwaway database (`lemely_test_<random>`), so workers and shards never
  share test data.
- **Static gates run once per Python**, in shard 1 only: ruff (lint and
  format), mypy, pyright, import-linter and the review-rate gate.
- **Workers.** 3.12 and 3.13 use `-n auto`. The 3.14 legs use `-n 3`
  (`XDIST_WORKERS` in the job env): they also run coverage, and with four
  workers plus coverage on a 4 vCPU runner, three of the four 3.14 shards once
  lost their runner mid-run ("runner has received a shutdown signal", "lost
  communication"), when each shard held a quarter of the suite. Shards are
  now a twelfth of it. If a shard loses its runner again, lower `XDIST_WORKERS`
  for 3.14 to 2.
- **Shard 1 starts behind.** It also runs the static gates (about 3.5 minutes),
  so `_SHARD_ONE_HEAD_START` in `tests/conftest.py` gives it that much less
  test time. Run times are balanced by `tests/shard_durations.json`, so one file
  that is slow for no good reason lands a whole shard on its own: a
  function-scoped fixture that built the whole app for each of the 1,637
  tests in `tests/test_authz_matrix_complete.py` was 44 of the suite's 242
  summed minutes, and now builds it once per module (12 s).
- **Poppler** (`pdftotext`, used by the fin4 mark-scheme input tests) is used
  as is if already on the runner; otherwise it installs without `apt-get
  update` first, then falls back to up to 3 attempts that each run it, because a fresh
  runner image once failed with "Unable to locate package poppler-utils".

### Coverage and the 70% floor

Coverage is measured on **3.14 only**. A single shard covers only its slice,
so no shard enforces the floor:

1. Each of the 11 3.14 shards runs
   `pytest -o addopts="-ra -q --strict-markers" --cov=lemely --cov-report=`
   with `COVERAGE_FILE=.coverage.shard-<i>`. It writes that data file and
   uploads it as artifact `coverage-shard-<i>` (kept 1 day). `-o addopts=...`
   is needed because pytest-cov appends report options: `--cov-report=` alone
   leaves `--cov-report=term-missing` and `--cov-fail-under=70` from
   `pyproject.toml`'s `addopts` in force, so each shard would build a
   misleading partial table and fail on the floor. The replacement is the
   `addopts` from `pyproject.toml` minus its three `--cov` options; keep them
   in step. The other Pythons run `--no-cov`.
2. The `coverage` job (`needs: test`, so it starts only when all the shard
   jobs have finished) downloads the twelve data files, runs
   `coverage combine .coverage.shard-*` and then
   `coverage report --skip-covered --show-missing --fail-under=70`. This is the
   only place the 70% floor is enforced in CI. A shard that fails or never
   finishes (for example a lost runner) leaves the `coverage` job skipped, so
   a red or skipped `coverage` check means the floor was **not** checked.
3. `coverage` is pinned to one version, `COVERAGE_VERSION` at the top of
   `ci.yml`, installed by both the shards and the `coverage` job so the data
   files always combine. It matches `uv.lock`; bump them together. Combining
   assumes the shards and the `coverage` job check the repository out at the
   same absolute path, which holds on GitHub-hosted runners.

`scripts/check.sh` (no `--fast`) still runs the whole suite serially with
coverage and the floor, and `--fast` runs it under xdist with coverage off.
Neither sets `LEMELY_TEST_SHARD`.

**Wall clock.** The 11 shard jobs run in parallel, each about 9 minutes of pytest
(3 workers) plus about 2 minutes of setup. Regenerate `tests/shard_durations.json`
from a recent run's junit artifacts when the shards drift apart. The target is under 15 minutes from the first job starting to the
last finishing, against the serial 82/116/134 minutes (3.12/3.13/3.14) it
replaced. Time spent queued for a runner is not part of that: the repository's
runner pool is shared with every other branch's CI. The `coverage` job adds
about a minute after the last shard.

## Known gaps this setup doesn't close

Carried over from `docs/deployment.md` §5, still true here — not
regressions this pipeline introduced, just not solved by it:

- **The Cloud Run backend is reachable directly**, not only through the
  Worker (`--allow-unauthenticated` is what lets the Worker's plain
  `fetch()` reach it at all). The backend's own per-route auth
  (401/403 — see `docs/deployment.md` §5.5) still applies either way, so
  this isn't an authorization bypass, just a loss of Cloudflare's edge
  protections (rate limiting, WAF) for anyone who finds the `*.run.app`
  URL. Tightening this means either Cloud Run domain mapping + a load
  balancer (not free-tier) or a shared-secret header the Worker adds and
  a small FastAPI middleware checks — worth doing before this is handling
  real user traffic, deliberately left out here to avoid an app-code change
  beyond what a CI/CD setup needs.
- **A budget alert is not a cap.** The web process enforces no Gemini spend
  ceiling of its own (`docs/deployment.md` §5.1/§5.4; spec DS3) — the Google
  Cloud billing budget §1 above provisions is the only guard on that spend,
  and it fires an alert at 50/90/100%, not a stop. Spend can pass it before
  anyone acts. The CLI and Gradio are unaffected and still enforce their own
  `$8.00` on-disk ledger.
- **Queued is per instance.** The teacher grading pool is one worker per
  Cloud Run instance (`docs/deployment.md` §5.1). With `--max-instances=3` a
  paper can queue on one instance while another sits idle. Every instance
  answers a paper's status from the same Postgres row, so this is a
  scheduling gap, not a correctness one — and it has not been observed
  either way, because this branch has not been deployed.
- Everything else in `docs/deployment.md` §5 (`/api/teacher/overview`'s N+1)
  is unchanged by this pipeline — it deploys the app as-is, it doesn't fix it.
  The in-process sweeper loop sleeps at `--min-instances=0`; Cloud Scheduler wakes
  the service itself for the waitlist digest and, every minute, for the sweep
  (`POST /api/internal/jobs/sweep`, see "Cloud Scheduler jobs" above and
  `docs/deployment.md` §5.2).
