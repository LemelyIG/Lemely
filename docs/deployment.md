# Deploying Lemely

Two deployments are described here:

1. **[Local packaged run](#1-local-packaged-run)** — the one-command Docker Compose
   stack that exists today and is verified working (`make up`).
2. **[Cloud deploy recipe](#3-cloud-deploy-supabase-cloud--a-container-host)** — Supabase
   Cloud plus a container host, written from the real configuration surface of the
   code rather than from a deploy that happened. Every step is derived from a file
   in this repo and cites it, so you can check the claim rather than trust it.

   **[`docs/ci-cd.md`](ci-cd.md) is the automated, opinionated version of this
   recipe** — GitHub Actions, Cloud Run, and Cloudflare specifically, with staging
   and production environments wired up. The two Supabase Cloud projects it uses
   are provisioned for real (not hypothetical); the pipeline itself has not been
   run end-to-end yet, pending the credentials `docs/ci-cd.md` asks for. Read this
   section for the *why* behind the remaining constraints (gated migrations, the
   JWT secret trap); read `docs/ci-cd.md` for the concrete, automated *how*.

MISSION §3 fixes the definition of done as *"one-command local run via Docker Compose
… plus written deployment docs for a future free-tier cloud deploy. No live hosting."*
Section 1 is the first half; sections 3–6 are the second.

Read [§5 What will bite you](#5-what-will-bite-you-in-a-real-deploy) before deploying
anywhere real. It is the part of this document with the highest value per line: §5.1
tracks what state is safe across instances and what still isn't, and the container
entrypoint runs migrations on every start regardless of instance count.

---

## 1. Local packaged run

### Prerequisites

| Requirement | Why | Check |
|---|---|---|
| Docker + Compose v2 | Runs Supabase-local, the backend, and nginx | `docker compose version` |
| Supabase CLI on `PATH` | `scripts/up.sh` starts the stack; it is *not* managed by `docker-compose.yml` | `supabase --version` |
| ~4 GB free RAM | Supabase-local alone is ~10 containers | `free -h` |

`scripts/up.sh` prepends `$HOME/.local/bin` to `PATH` itself, which is where the
Supabase CLI lives in this environment; it fails with an explicit install pointer if
the CLI is still not found (`scripts/up.sh:14-18`).

### The command

```bash
make up          # -> ./scripts/up.sh
```

That does three things, in order (`scripts/up.sh`):

1. `supabase start` if the stack is not already running (idempotent — an
   already-running stack is detected and left alone).
2. `docker compose up --build -d` for the `backend` and `web` services.
3. Polls both containers' healthchecks for up to 120 s, so when the command returns
   successfully the product is actually *usable*, not merely *started*. This matters:
   `docker compose up -d` returns as soon as containers exist, and a caller who
   `curl`s immediately after it races the app's own startup.

When it finishes:

| URL | What |
|---|---|
| <http://localhost:8080> | **The product.** nginx serving the built SPA, proxying `/api` to the backend |
| <http://localhost:8000/api/health> | Backend directly — debugging and health only; the SPA never uses this port |
| <http://localhost:54323> | Supabase Studio (published by `supabase start`, untouched by this repo) |

Tear down with `make down` (`docker compose down` — leaves Supabase running, since
this repo does not own it) and `make db-down` (`supabase stop`) for the rest.

### What was verified (P6.4)

Not inferred from the config — executed against a running `make up` stack:

- `/api/health` returns 200 both directly and through the nginx proxy.
- The SPA `index.html` is served.
- `alembic upgrade head` runs in the entrypoint, reaching Supabase's Postgres over
  the shared Docker network (schema at `0018`; 1610 seeded users read from *inside*
  the container).
- The full auth chain works behind the proxy: **401** with no token, **200** with a
  real minted student token, **403** with a teacher token on a student route — which
  also proves nginx forwards the `Authorization` header.
- The hardcoded local JWT secret was compared against the *running*
  `supabase_auth_Lemely`'s `GOTRUE_JWT_SECRET` rather than assumed to match.

### Two design points not to undo

**The backend joins Supabase's own network as `external`.**
`docker-compose.yml` declares `supabase_network_Lemely` with `external: true` and
addresses `supabase_db_Lemely:5432` / `supabase_kong_Lemely:8000` **by container
name**. The host-published ports (54322 Postgres, 54321 API) do not exist inside a
container's network namespace. Declaring the network instead of joining it would
silently stand up an empty network the backend cannot reach Postgres through;
`external: true` instead fails loudly when Supabase-local is down, which is correct.

**No CORS middleware is installed, deliberately.**
nginx proxies `/api` to the backend on the same origin the SPA was loaded from, so
the browser issues no cross-origin request and there is nothing for CORS to permit.
`grep -rn CORSMiddleware lemely/` is empty and **that is the intended state, not an
omission to fix.** See [§4](#4-when-you-actually-do-need-cors) for the one case that
changes this.

---

## 2. Configuration

All settings live in `lemely/runtime/config.py` as a nested pydantic-settings model.

**Precedence** (highest first): environment variable → `lemely.toml` → default.
The env prefix is `LEMELY_` and the nested delimiter is `__`
(`config.py:262-263`), so `SupabaseSettings.jwt_secret` is
`LEMELY_SUPABASE__JWT_SECRET`. `GEMINI_API_KEY` and `ANTHROPIC_API_KEY` are the
un-prefixed exceptions (each also accepts a `LEMELY_`-prefixed spelling).

Every settings group declares `extra="forbid"`, so a **typo'd key in `lemely.toml`
is a startup error, not a silently ignored line.** Env vars that do not match a
field are ignored by pydantic-settings, so a typo'd *env var* is silent — check
`lemely doctor` after setting them.

### The variables a deployment actually sets

| Variable | Default | Set it when |
|---|---|---|
| `LEMELY_DATABASE__URL` | `postgresql+psycopg://postgres:postgres@127.0.0.1:54322/postgres` | **Always in a container.** The default points at a host-published port that does not exist inside one. |
| `LEMELY_SUPABASE__URL` | `http://127.0.0.1:54321` | **Always in a container.** Same reason. |
| `LEMELY_SUPABASE__JWT_SECRET` | the well-known local-dev secret | **Always outside local dev.** See the warning below. |
| `LEMELY_SUPABASE__ANON_KEY` | `None` | Any real Supabase project. |
| `LEMELY_SUPABASE__SERVICE_ROLE_KEY` | `None` | Any real Supabase project (server-side admin: user creation, Storage). |
| `GEMINI_API_KEY` | `None` | Required only when a task tag resolves to a `gemini-` model (`lemely doctor` fails when one does and no key is set). Every default task tag except `mark_scheme` is a `claude-` model since sub-project C; `gemini.mark_scheme_model` stays `gemini-2.5-flash` (Haiku's parse failed parity with the deterministic parser), so a Claude deployment still needs this key for the schemes the deterministic parser rejects. The web gates for scan-metadata detection, the self-review judge, quiz generation and `/api/health` `apiKeyConfigured` read the key of the provider their task tag's model needs (`llm_key_configured`). Absent is a *documented* state — `/api/health` reports `apiKeyConfigured: false` rather than crashing (`lemely/web/routers/meta.py:17-19`). |
| `ANTHROPIC_API_KEY` | `None` | Required: every task tag except `mark_scheme` defaults to a `claude-` model since sub-project C (`BUILD/accuracy-runs/claude-c-2026-10-26-live3/FLIP.md`): `claude-haiku-5-5` for `gemini.model` and every per-task model but `mark_scheme_model`, the binder's `read_model` and the adjudication model, and `claude-sonnet-5-5` for the binder's `retry_model`; there is no default escalation model. A tag moved back to a `gemini-` model by config is the only way a deployment can leave it out. Every `claude-` call goes through `lemely/io/providers/anthropic_adapter.py` behind the same cache, retry and spend ledger as Gemini. Absent, a call to a `claude-` model fails with `ExternalServiceError` (not retried). `lemely doctor` fails and the web process logs an error at startup when any configured `claude-` model lacks a key: both check one table (`lemely/io/model_table.py`), which covers every `model_for` tag (`correction`, `correction_borderline`, `escalation`, `extraction`, `generation`, `mark_scheme`, `scan_metadata`, `study_plan`), `gemini.cascade_strong_model` when the cascade is on, and the binding step's models. Secret, env-only like `GEMINI_API_KEY` — never put it in `lemely.toml`. Student work goes only through the synchronous Messages API; the Message Batches API is not used (data-protection decision). A file call on a `claude-` model raises `ValueError`; page images are supported. **Claude Files API (page images).** With `gemini.claude_files_api` on (the default), page images for `claude-` calls are uploaded to Anthropic's Files API once per job, with a one-hour expiry, and deleted when the job ends. Files API storage is not covered by zero data retention, and any API key of the workspace can read an uploaded file, so the Anthropic key must belong to a dedicated Lemely workspace. Claude code execution (any task tag, by user decision 2026-10-20) is likewise not covered by zero data retention. Turn the flag off to send pages inline instead (limited to 30 MB of base64 per request). |
| `LEMELY_WEB_HOST` / `LEMELY_WEB_PORT` | `0.0.0.0` / `8000` **in the image** | Already correct in the Dockerfile. The *application* default is `127.0.0.1`, right for a bare-metal dev run and unreachable from outside a container — the image overrides it (`Dockerfile:51-52`). |
| `LEMELY_PUSH__VAPID_PUBLIC_KEY` / `__VAPID_PRIVATE_KEY` / `__VAPID_SUBJECT` | `None` | To enable web push. All three absent is a **supported** state (D5.9 §4): the transport reports itself unavailable and the notification inbox keeps working. Generate with `lemely push-keygen`; `deploy.yml` reads the public key from the `VAPID_PUBLIC_KEY` repository variable and the private key from the `VAPID_PRIVATE_KEY` secret. Rotating the pair invalidates every stored subscription — see `docs/push-notifications.md`. |
| `LEMELY_NOTIFICATIONS__SWEEPER_ENABLED` | `true` | Set `false` to run an API instance that never sweeps (a second replica behind a load balancer, or a one-off maintenance container). The test suite sets it. See §5.2 for the Cloud Run caveat; `__SWEEP_POLL_SECONDS` (60), `__STREAK_WARNING_HOUR` (19) and `__STUDY_PLAN_REMINDER_HOUR` (8) are its companions. |
| `LEMELY_EMAIL__APP_BASE_URL` | `https://lemelyig.com` | The origin emailed verification/reset links are built on. Links are minted as frontend routes (`/verify-email/<token>`), so without an origin a mail client resolves them to `http:///…` — unreachable. `deploy.yml` sets it per environment (`staging.lemelyig.com` vs `lemelyig.com`). Rejected at startup unless it has both a scheme and a host. |
| `LEMELY_EMAIL__API_KEY` | `None` | To actually send verification / password-reset mail (Resend). Absent is a **supported** state: `lemely.web.deps` wires the offline mock, which logs the link and code and lets the auth routes return them, so sign-up works with no mail service. Setting it flips both halves — mail sends *and* the routes stop returning the live credentials. Optional companions: `__FROM_ADDRESS` (`noreply@lemelyig.com`), `__FROM_NAME` (`Lemely`), `__REPLY_TO`, `__CONTACT_ADDRESS` (`contact@lemelyig.com`, the inbox that receives landing-page FAQ questions from `POST /api/contact`). On the deployed pipeline this is not set by hand: it is the `RESEND_API_KEY` Actions environment secret, which `deploy.yml` passes through as this variable. See `docs/email-delivery.md` for the Cloudflare DNS records and `docs/ci-cd.md` for the secret. |
| `LEMELY_ENVIRONMENT` | `None` | `staging` or `production`; `deploy.yml` sets it. The admin console writes reference data only when this is `staging` and, on Cloud Run, the service is `lemely-backend-staging`. Unset, production or a mismatch is read only; a misspelt value is treated as unset (read only, one `environment_unknown` warning) and never stops the service. For local editing, set `staging`. The gate trusts this label only: staging's `LEMELY_DATABASE__URL` must never point at the production database (the owner's responsibility). Releases are the reverse: production applies them only when this is `production` **and** the service is `lemely-backend-production`; an unset `K_SERVICE` (a laptop pointed at production) is refused (§3.7). |
| `LEMELY_STORAGE__BACKEND` | `local` | Set `gcs` for any deploy that isn't local dev/Compose/CI — see [§5.1](#51-the-single-replica-constraint-is-lifted). `local` writes under `paths.output_dir/storage` on the container's own disk. There is no Supabase Storage backend; that code was deleted (DS7). |
| `LEMELY_STORAGE__BUCKET` | `lemely-uploads` | **Always on a real deploy.** The bucket (`gcs`) or directory name (`local`) for scans and mark schemes. `deploy.yml` sets it per environment to `<project-id>-uploads-<env>`; GCS bucket names are one global namespace, so the default is a placeholder no project owns. **The bucket must already exist** — no application code path creates it; `scripts/gcp-bootstrap.sh` does. Empty is rejected at startup. |
| `LEMELY_STORAGE__AVATAR_BUCKET` | `lemely-avatars` | Same rules, for profile pictures — a separate bucket because avatars are meant to persist and the uploads bucket carries a 90-day delete rule. `deploy.yml` sets `<project-id>-avatars-<env>`. |
| `LEMELY_STORAGE__TUTOR_EVIDENCE_BUCKET` | `lemely-tutor-evidence` | **Always on a real deploy that lets tutors upload documents.** A separate private bucket for tutor qualification documents (personal data, opened only by a platform admin through a `LEMELY_STORAGE__TUTOR_EVIDENCE_SIGNED_URL_TTL_SECONDS` (default `300`) link). Same rules as the other buckets: it must already exist, and the default is a placeholder no project owns. `deploy.yml` sets it per environment to `<project-id>-tutor-evidence-<env>` (override: the `GCS_TUTOR_EVIDENCE_BUCKET` environment variable) and `scripts/gcp-bootstrap.sh` creates that bucket private, but only when an operator runs the script. Unlike the other two, the `gcs` backend refuses the default name outright and checks that the bucket is private and owned by `LEMELY_STORAGE__GCS_PROJECT_NUMBER` before its first use; see §5.10. |
| `LEMELY_STORAGE__CORPUS_BUCKET` | `lemely-corpus` | **Always on a `gcs` deploy that uses admin corpus files.** The private bucket for verified exam files. `deploy.yml` sets `<project-id>-corpus-<env>` (override: production `GCS_CORPUS_BUCKET`; staging the repository variable `GCS_STAGING_CORPUS_BUCKET`, see §3.7). One-year unlocked retention, and the runtime account can create and read but not delete or overwrite. Checked like the evidence bucket before first use: the default name, a public bucket or another project's bucket is refused. Must differ from every other bucket. |
| `LEMELY_STORAGE__CORPUS_UPLOADS_BUCKET` | `lemely-corpus-uploads` | Same rules, for uploads nobody has verified yet; objects are deleted after two days. `deploy.yml` sets `<project-id>-corpus-uploads-<env>` (override: `GCS_CORPUS_UPLOADS_BUCKET`). |
| `LEMELY_STORAGE__GCS_PROJECT_NUMBER` | `None` | **Always on a `gcs` deploy that lets tutors upload documents.** This project's number (not its id): the `gcs` backend uses the evidence bucket only if this project owns it, and refuses it while this is unset (uploads and avatars are unaffected). `deploy.yml` derives it from the `GCP_WORKLOAD_IDENTITY_PROVIDER` variable (`projects/<number>/...`); by hand, `gcloud projects describe <project-id> --format='value(projectNumber)'`. Ignored by the `local` backend. See §5.10. |
| `LEMELY_TUTORING__EMAIL_DAILY_CAP` | `35` | At most this many tutoring emails are sent in any 24 hours. With the parents' cap below it is 70 of the free Resend tier's 100 a day, which sign-up and reset mail and the contact form share, so 30 are a reserve for them (not a guarantee). Rows beyond it are recorded as skipped and not retried. See §5.10 and `docs/email-delivery.md`. |
| `LEMELY_TUTORING__PARENT_INSTANT_EMAIL_DAILY_CAP` | `35` | The same bound for the parents' instant emails (new marked paper, teacher message, something to look at), counted separately from the tutoring cap above. |
| `LEMELY_STORAGE__SIGNED_URL_TTL_SECONDS` | `3600` | How long an avatar URL stays readable. Ignored by the `local` backend, which returns the bytes inline and so has nothing to expire. |
| `LEMELY_STORAGE__GCS_PROJECT` | `None` | Only if Application Default Credentials cannot infer a project on their own (rare — a workload identity usually carries one). |
| `LEMELY_GEMINI__TOTAL_USD_CEILING` | `8.0` | **CLI/Gradio only** — to change the hard spend cap those surfaces enforce (MISSION §8). The web process enforces no cap; see [§5.4](#54-performance-and-cost). |
| `LEMELY_GRADING__STALE_RUN_AFTER_SECONDS` | `900` | To change how long a teacher paper stuck in `processing` must go silent before the next regrade may reclaim it (its instance died mid-run). |
| `LEMELY_LOGGING__FORMAT` | `auto` | Set `json` for a log aggregator. |

> **The JWT secret is the one that will burn you.**
> `docker-compose.yml:62` hardcodes
> `super-secret-jwt-token-with-at-least-32-characters-long`. That is the
> **published, well-known default** every local Supabase project uses — it is in
> Supabase's public documentation. It is correct for a laptop and catastrophic
> anywhere reachable: anyone can mint a valid token for any user and any role,
> because the backend validates HS256 tokens against exactly this shared secret
> (`config.py:171`). **A cloud deploy MUST set `LEMELY_SUPABASE__JWT_SECRET` to the
> project's real secret** (Supabase dashboard → Settings → API → JWT Secret).
> When Cloud Run sets `K_SERVICE`, the backend refuses to start if the JWT secret
> is the published default, empty, or shorter than 32 bytes.

---

## 3. Cloud deploy: Supabase Cloud + a container host

**Never executed.** Written from the configuration surface. Expect to debug.

### 3.1 Shape

```
   browser
     |  HTTPS, one origin
     v
[ container host ]  nginx (web image)  --/api-->  uvicorn (backend image)
                                                       |
                                                       v
                                          [ Supabase Cloud project ]
                                          Postgres · GoTrue · Storage
```

Keeping nginx in front of the backend is what makes the whole CORS question
disappear in the cloud too. Deploy **both** images, or serve the SPA from a static
host and accept the [CORS work in §4](#4-when-you-actually-do-need-cors).

### 3.2 Supabase Cloud

1. Create a project. Note the region — put the container host in the same one, since
   every request pays the round trip.
2. From **Settings → API** collect: Project URL, `anon` key, `service_role` key, and
   the **JWT Secret**.
3. From **Settings → Database** collect the connection string. Use the **connection
   pooler** (port 6543), not the direct connection (5432), on any host that scales
   or recycles containers — Supabase's direct connection limit is small and a
   restarting container leaks connections faster than it reclaims them.
4. Rewrite the driver prefix: Supabase gives you `postgresql://…`; this app needs
   **`postgresql+psycopg://…`** (SQLAlchemy 2 + psycopg 3, as in the default at
   `config.py:148`). A plain `postgresql://` URL will pick the wrong DBAPI.
5. Create the two object-storage buckets — one for scans and mark schemes,
   one for profile pictures. **No application code path creates either**, and
   uploads or avatar sets fail against a missing bucket.

   Which kind depends on `LEMELY_STORAGE__BACKEND` (§2). `local` needs no
   bucket at all, writing under `paths.output_dir/storage`. `gcs` needs two
   real Google Cloud Storage buckets the runtime identity can write, which
   `scripts/gcp-bootstrap.sh` creates for both environments in one run — along
   with the runtime service accounts, the 90-day lifecycle rule on uploads, the
   `serviceAccountTokenCreator` grant that avatar signed URLs need, and
   (optionally) the billing budget:

   ```bash
   PROJECT_ID=<gcp-project-id> BILLING_ACCOUNT_ID=<id> BUDGET_USD=25 \
     ./scripts/gcp-bootstrap.sh
   ```

   The same run creates the private tutor evidence bucket (§5.10) and the two
   corpus buckets (`<project-id>-corpus-<env>`, `<project-id>-corpus-uploads-<env>`).
   Re-run it on a project bootstrapped before they existed: `deploy.yml` fails its
   bucket checks (which run after the Cloud Scheduler reconcile) until all of them
   exist, are private and belong to this project; `lemely doctor` shows the corpus
   pair on its advisory `corpus_storage` line. The script never shortens, removes or
   locks the corpus retention policy, and stops at a corpus bucket that another
   project owns, whose locked policy is too short, or on which the runtime account
   holds a role that can delete or overwrite (it names the binding to remove). It
   also reads the project's IAM policy and stops, naming the removal command, when
   a runtime account holds a project role that can delete objects: owner, editor,
   storage admin/objectAdmin/objectUser, or any other role (custom ones included)
   whose permissions contain `storage.objects.delete` or cannot be read. Only direct
   grants are visible to it: grants through groups, folders or the organization are
   the owner's to check. An uploads bucket must have no retention policy (it would
   block discard and the two-day lifecycle rule): the script stops at one, printing
   the `--clear-retention-period` command for an unlocked policy and asking for
   another bucket when the policy is locked. It never removes the policy itself.
   `deploy.yml` refuses a corpus bucket named like the scans, avatar or evidence
   bucket before it reads any bucket.

   Browser upload resume is unproven until tried in staging: start a large upload
   at `https://admin.lemelyig.com`, cut the network, and confirm the page reads the
   `Range` header of the `308` status reply and continues from that offset. In GCS
   CORS, `responseHeader` is both the preflight's `Access-Control-Allow-Headers` and
   the reply's `Access-Control-Expose-Headers` (cross-origin, "Components of a CORS
   configuration"), so the uploads bucket's CORS file lists `Content-Type` and
   `Content-Range` (sent by the PUT; a resumed or status-check PUT sends
   `Content-Range`) and `Range` (not CORS-safelisted; the `308` "contains a Range
   header", performing-resumable-uploads). GCS also says the JSON API does not
   evaluate the bucket CORS configuration, so if the header stays hidden, restart the
   upload from zero rather than guess the offset.

   What finalize's check does and does not prove (`lemely/io/corpus_verify.py`).
   Corpus files are PDF, PNG, JPEG, CSV or MP3; ZIP files are not accepted. Creating
   an upload declared `application/zip` answers 422 `invalid` with reason
   `zip_not_accepted` before any storage call, and finalize refuses bytes that are a
   ZIP whatever type was declared (a ZIP signature at the start, or a real end record
   whose central directory sits right before it in the last 64 KiB, as when an
   archive is appended to another file). A bulk ZIP is unpacked in the admin's
   browser and each file uploaded on its own. PDFs with embedded files or attachments (including C2PA content
   credentials), JavaScript, launch, form-submit or import actions, XFA or rich
   media are refused (`pdf_embedded`, `pdf_active`); links (`/URI`) are allowed,
   since official papers carry them. The file's raw bytes are searched as well as
   the objects MuPDF loads (mapped, never read whole; every pattern bounded, so
   time and memory stay linear), names matched in any `#xx` spelling and object
   streams inflated up to four times the file's size. Past that, or for an object
   stream whose `/Length`, `/Filter` or `/DecodeParms` is indirect, repeated or a
   filter it does not undo, a PDF is refused as `pdf_too_complex`. A stream whose
   `/Length` does not land on its `endstream` is searched up to that `endstream`:
   its first 64 KiB for any refused name, the rest for names inside a dictionary. This may refuse an unusual official paper, which
   then has to be re-saved without them.

   Admin limits (`lemely/reference_admin/limits.py`, `uploads.py`): one publish takes
   1 to 2,000 drafts; an import is at most 8 MiB / 5,000 rows; a corpus file is at
   most 100 MiB (a PDF 1–500 pages). A finalize has a 110 s budget, under
   Cloudflare's 125 s proxy timeout: each blocking step gets what is left of it, and
   one that overruns is abandoned and the attempt reopened (safe, because the copy
   into the corpus bucket is create-only and the record step is fenced), so the
   admin retries rather than seeing a proxy error.

   There is no longer a Supabase Storage backend; that code was deleted (DS7).
6. Apply the schema — see [§3.4](#34-migrations-are-a-separate-gated-step), and do
   **not** simply let the container do it.

### 3.3 The container host

The images are ordinary and portable — no host-specific assumptions. What a host
must provide:

| Requirement | Why |
|---|---|
| Builds a `Dockerfile`, or accepts a pushed image | Both images are plain multi-stage Dockerfiles |
| Injects env vars / secrets | Everything in §2 |
| Listens on the port the app binds | Backend `8000`, web `80`; both configurable |
| Any instance count | Used to be pinned to exactly one — see [§5.1](#51-the-single-replica-constraint-is-lifted) for what changed and what the deploy still sets today. |
| ~512 MB RAM per container | PyMuPDF + SQLAlchemy; not measured under load |

Free tiers change often enough that naming one here would be wrong within months.
Check current terms yourself. The two properties that actually matter for *this*
app, whichever host you pick:

- **Scale-to-zero is fine; scale-to-many now is too.** A cold start still costs a
  request's latency, but a second replica no longer breaks correction progress or
  parent login — see [§5.1](#51-the-single-replica-constraint-is-lifted) for what
  moved off process memory and the one thing (a cache) that didn't.
- **A host that sleeps idle containers will drop in-flight correction jobs**, since
  they live in process memory. Not a data-loss bug — the attempt is already
  committed — but a student watching the progress stream sees it stall.

The Cloud Tasks worker is a second Cloud Run service (`lemely-worker-<env>`, same image) that
runs queued background work. It is IAM-only: Cloud Tasks and the deploy smoke test call it with an
identity token, and the Cloudflare Worker never does. Its request timeout is 1800 s, the Cloud Tasks
maximum, with one request per instance. It exists only when `TASKS_BACKEND=cloud`; see
`docs/ci-cd.md` ("Cloud Tasks worker").

Deploy order: backend first (it must be healthy for the web image's healthcheck
model to make sense), then web with `proxy_pass` pointed at the backend's internal
address. `web/nginx.conf:20` hardcodes `http://backend:8000/api/` — the Compose
service name. **On a host without Compose DNS this is the one line you must
change**, to whatever internal hostname the host gives the backend service.

### 3.4 Migrations are a separate, gated step

`docker-entrypoint.sh:11` runs `alembic upgrade head` on **every container start**.

That is right for a one-command local bring-up and **wrong for production**, where
schema change must be a deliberate, reviewed, separately-triggered step. In
production it means an image rollout is also, silently, a schema migration — with
no review gate, and with N containers potentially racing the same upgrade on a
multi-replica host.

For a real deploy, do one of:

- **Preferred:** run `alembic upgrade head` as an explicit release/job step against
  the production database, then start containers with `LEMELY_RUN_MIGRATIONS=0` so
  the entrypoint skips its own migration line (`docker-entrypoint.sh`). This is
  exactly what `docs/ci-cd.md`'s pipeline does: a dedicated `migrate` job runs
  first, and the Cloud Run deploy step sets `LEMELY_RUN_MIGRATIONS=0`.
- Or run migrations from an operator machine before rolling the image, and accept
  the entrypoint's re-run as a no-op (it is idempotent at head).

Alembic's own config reads the same `LEMELY_DATABASE__URL`, so an operator run needs
only that variable set.

### 3.5 Grade thresholds must be ingested separately — migrations do not seed them

`alembic upgrade head` creates `component_thresholds` and `option_thresholds`
(`0025_thresholds`, `0026_component_max_mark_positive`) but inserts **zero rows into
either**. Unlike `0024_reference_catalogue`'s subjects/papers/topics, CAIE grade
thresholds are not embedded as migration literals — they come from a live ingest
(`scripts/ingest_thresholds.py`) that fetches ciegt.pooruli.com's transcription and
verifies every row against the official Cambridge PDF before storing it (D2/D8 of
the design spec). A migration can't do that: it would either embed unverified
numbers as literals or make schema replay depend on a live network call, both wrong.

**This means `alembic upgrade head` alone leaves grading unusable.**
`GradeBoundaryStore` (`lemely/io/grade_boundaries.py`) raises
`EmptyGradeBoundaryStoreError` rather than grade against invented boundaries when
`component_thresholds` has zero verified rows — a deliberate regression fix: an
earlier version of this store silently fell back to a hardcoded, wrong global
default (e.g. it would award a Core paper, capped at C, a fabricated A). The refusal
is correct, but it is also loud: every grading request 500s until ingest has run.

Run once per environment, after migrations and before any grading traffic:

```bash
python scripts/ingest_thresholds.py
```

Or from CI, use Actions → **Load reference data** → Run workflow, select the
staging or production environment, and enable **Load grade boundaries**. The
workflow can also load the committed mark-scheme corpus; see `corpus/README.md`
for coverage and limitations. Production uses the configured environment gate.
The workflow asserts that at least one verified threshold exists: the script
itself can exit 0 when every document was unreadable, so the exit code alone is
not evidence the environment can grade. The existing deploy workflow also offers
threshold ingestion as a dispatch option.

Once the first console release to production has succeeded, the production
option is removed from **Load reference data** (a separate change the owner
merges after the checks in §3.7); the staging option stays. From then on,
production reference data changes only through console releases and rollbacks.
Rows an earlier production run loaded show up in the first release that touches
them as `adopted` when they equal staging and as `drift` when they differ; drift
blocks that release until it is reviewed and accepted.

The same workflow loads the reviewed exam dates in `exam-dates/`; a merge to
`develop` that changes them loads staging automatically. See
`docs/exam-date-ingestion.md`.

It targets the three subjects this build supports (`--subjects 0580 0606 0625` is
the default) and reads `LEMELY_DATABASE__URL` the same way Alembic does. It makes
real HTTP requests to ciegt.pooruli.com and pastpapers.papacambridge.com (one
syllabus request plus one PDF per session, paced 2s apart — see the script's own
docstring), so run it from a machine with outbound internet access to the database,
not from inside a network-isolated container. It is safe to re-run: every write is
an `ON CONFLICT DO UPDATE` keyed on the row's identity, so a second run updates in
place rather than duplicating.

> **Any database ingested by a build older than this release must re-run this
> once.** Earlier builds marked a row `verified` after checking only its
> threshold *values* against the PDF — the row's `max_mark` came from ciegt's
> transcription and was never verified, while the row cites the Cambridge PDF as
> its source. Because every grade is a percentage of `max_mark`, a wrong
> denominator moves every boundary on that paper. The fix lives in
> `scripts/ingest_thresholds.py::verify_row`, **not** in a migration, so
> `alembic_version` cannot tell you whether a given database is affected —
> `alembic upgrade head` does not repair the stored rows. Count the exposure with
> `SELECT count(*) FROM component_thresholds WHERE verified;`: every one of those
> rows was verified under the old rule until the ingest is re-run. Re-running
> `scripts/ingest_thresholds.py` re-verifies and updates every row in place.

**Verify it worked** with `GET /api/health` — `gradeBoundariesLoaded: true` means at
least one verified row exists. `false` has two causes, and the backend log
distinguishes them: a line reading `health: could not read grade boundaries from
the database` means the **database could not be read**, not that ingest is missing;
without it, ingest either has not run or failed partway (check the run's own
printed report: `components=… verified=… options=… `). That line is written on
**every** failing poll, so it is present in any recent log window, not only at the
moment the outage began.

> Scope: the boundary store is cached for the life of the process, so this flag
> reports the state at **first load**. A database that becomes unreachable *after*
> boundaries have loaded leaves `gradeBoundariesLoaded: true` — this is a deploy-time
> readiness signal, not a live database monitor.

This is not wired into `docs/ci-cd.md`'s `deploy.yml` pipeline (deliberately left
alone here — see that doc's own notes on this gap). Until it is, treat this as a
manual one-time step per environment, same as creating the Storage bucket in §3.2.

---

### 3.6 Admin console

`admin.lemelyig.com` serves one console with separate staging and production
sign-ins. Each tab starts on staging unless it already holds an environment
choice. A production banner identifies the live environment.

1. Confirm that staging and production use different `SUPABASE_JWT_SECRET`
   values. Each must be at least 32 bytes and differ from the published local
   Supabase secret. Cloud Run refuses to start with a missing or unsafe value.
2. In Cloudflare Zero Trust, create a self-hosted Access application for
   `admin.lemelyig.com` with an empty path. Use an eight-hour session and
   HttpOnly cookies. Allow the named admins and require MFA where supported.
   Keep broad allow and bypass policies off this application.
3. Set the GitHub Actions repository variables `CLOUDFLARE_ACCESS_TEAM_DOMAIN`
   (the team hostname without `https://`) and `ADMIN_ACCESS_AUD` (the Access
   application's audience tag). Check that `admin.lemelyig.com` has no DNS
   record. Cloudflare creates the record when Wrangler adds the custom domain.
4. Give the existing `CLOUDFLARE_API_TOKEN` permission to create the Worker and
   its route, plus account-level **Access: Apps and Policies Read**. Verify the
   deploy identity can describe both Cloud Run services.
5. Set the repository variable `ADMIN_CONSOLE_ENABLED=true`, then run a
   deployment of either environment (a manual run always deploys the console;
   pushes deploy it only when admin files change). In a private window, check that the console prompts
   for Cloudflare Access sign-in. After signing in, check that each environment
   accepts its own Lemely admin account. Reload the page if Access expires.

For the first account in each environment, use the **Grant platform admin**
workflow:

1. Wait until the deploy that carries the grant's sign-in checks serves 100% of
   traffic in that environment, and at least 5 minutes have passed since then.
   An older revision still serving could let a session opened with the old
   password through.
2. Sign up a dedicated student or teacher account and verify its email. Leave
   the phone field empty and do not add a second factor or another sign-in
   method: the grant refuses an account with any way in other than email. Do
   not finish onboarding or use the account; any data it owns makes the grant
   refuse.
3. Run the workflow with `dry_run` on. The run log reports the account's user
   ID. Staging and production accounts have different IDs, so do a dry run in
   each environment.
4. Run it again with `dry_run` off and that ID in `expected_user_id`. A
   production grant runs from `main` and waits for `production-gate` approval.
   The approver should check the run summary: environment, mode and masked
   address.
5. The grant resets notification preferences and replaces the password. The
   account owner then uses **Forgot password** to set a new one before signing
   in to the console. Do not reset
   the password while a grant is running. If a reset link was used in the last
   15 minutes, the grant refuses: wait 15 minutes and run it again. Each reset
   restarts that wait.

A grant to the wrong account is serious. The existing `/api/admin` routes trust
the role in the access token until it expires, up to an hour after sign-in.
The re-authentication and elevated routes read the stored role on every
request, so they stop at once. Changing the role in the database therefore does
not end admin access straight away; signing out every session does.

To take the role back, run the same workflow with `mode` set to `revoke`. This
is the first step after a wrong grant. It follows the same rules as a grant:
dry run first, `expected_user_id` on the real run, production only from `main`
and only after `production-gate` approval, and a run summary for the approver.
Set `revoke_to_role` to `student` or `teacher`. The role the account had before
the grant is not stored, so the workflow refuses to guess.

The revoke sets that role, signs out every session (refresh tokens included),
cancels any unused reset or verification links and removes push subscriptions.
Every request checks that its session is still live, so tokens from those
sessions stop working straight away. Only a token minted without a session,
which normal sign-in never issues, would last until it expires. The password is
not changed. The workflow will not revoke the last platform admin in an
environment unless `allow_last_admin` is on; grant another account first.

### 3.7 Reference releases: staging to production

Reference data is edited and published in staging only. Production changes only
through a **release** (a copy of chosen datasets from staging) or a rollback.
The console's Releases screen drives it, signed in to both environments; the
admin's browser carries the data between them, so neither backend calls the
other and there is no standing access between environments.

**The flow** (`lemely/reference_admin/release_*.py`, routes under
`/api/admin/reference/release`):

1. **Bundle (staging).** `POST /bundles` exports the chosen datasets in one
   REPEATABLE READ snapshot and stores them as chunks of at most 4 MiB with a
   manifest (per dataset: schema version, row count, rows hash, chunk hashes,
   and counts of rows left out: teacher rows, rows without a unique key, keys
   with only a pending draft). The bundle lives 24 h.
2. **Transfer (production).** `POST /transfers` with the manifest re-checks it
   (schema versions must equal production's; an empty dataset is refused) and
   the browser copies each chunk across (`PUT .../chunks/...`, hash checked).
   A lost answer is safe: the same admin opening the same manifest gets the same
   open transfer, and `GET /transfers/{id}` lists what is still missing. Once
   the last chunk is in, the same call lists the corpus files the release needs.
3. **Files.** For each corpus file production lacks, the browser asks staging
   for a 900 s copy link and hands it to production, which downloads the file
   itself, checks size and hash, and holds it in its own uploads bucket. Nothing
   enters production's corpus bucket yet.
4. **Preview (production).** A three-way comparison of staging's rows, the live
   production rows and the last release that wrote each row: `added`,
   `changed`, `removed`, `adopted`, `unchanged`, `drift` (production differs
   and no release wrote that value) and `kept` (teacher rows, never touched).
   Removals and drift block the release until the admin ticks them; the preview
   also shows checks and the number of enrolled students in affected subjects.
   It returns `previewSha256`, which binds everything the admin read.
5. **Commit (production, elevated).** Promotes held files into the corpus
   bucket (answering 202 `promoting` until none remain; the console resends),
   then applies every dataset in one transaction under the exclusive reference
   lock, numbered `R-NNNN`. If anything differs from the preview it is 409
   `preview_stale` and nothing changes. A retried commit returns the same
   release.
6. **Rollback.** Preview first (`POST /changesets/{id}/rollback/preview`), then
   roll back (elevated in production). A row changed since blocks the rollback;
   the admin may explicitly undo only the unblocked rows (`keepBlocked`), and
   the blocked ones are recorded on the rollback. Restoring is rolling back the
   rollback. Corpus files are never deleted, so a restore always finds them.

**Elevation.** Commit and production rollback need the `X-Lemely-Elevated`
token from re-authentication (password again, valid 10 minutes, same user and
session). Without it they answer 403 `elevation_required` after the environment
check. The console adds a 3 s read lock and a 10 s cancel window before sending.

**Copy links.** Only staging signs them: a V4 GET link over its corpus bucket,
signed by its runtime account through IAM `signBlob` (the
`serviceAccountTokenCreator` self-grant from §3.2). Production accepts a link
only for `storage.googleapis.com/<LEMELY_STORAGE__RELEASE_SOURCE_BUCKET>/sha256/…`
and follows no redirects. `deploy.yml` names staging's corpus bucket once, in its
`resolve-env` job (`GCS_STAGING_CORPUS_BUCKET`, a repository variable, else
`<project-id>-corpus-staging`); staging deploys that name as its corpus bucket and
production as this variable, so the two cannot drift. Production cannot read
staging's environment variables, so an environment-level `GCS_CORPUS_BUCKET` on
staging stops the staging deploy: move its value to `GCS_STAGING_CORPUS_BUCKET`.
The `local` storage backend
cannot sign links, so files cannot be released between local stacks.

**Limits** (`lemely/reference_admin/limits.py`): chunk 4 MiB; bundle 48 MiB,
50,000 rows and 64 chunks; at most 20,000 changed rows and 500 files per
release; JSON bodies 1 MiB; transfers expire after 24 h. Each release request
has a 110 s budget, under Cloudflare's 125 s proxy timeout: file promotion takes
at most 45 s of it, the commit transaction at most 90 s (cut by PostgreSQL's
`transaction_timeout`, so PostgreSQL 17 is required), and lock waits 5 s. A
request with too little left refuses before taking any lock.

**Busy.** A busy database (lock wait, statement, transaction or idle timeout,
deadlock, serialization failure) answers `busy_retry`: **503 in production, 409
in staging**. Both mean "try again"; the console retries by code. One
exception: staging a release file answers 409 `busy_retry` in production too
when another request holds that file; the console retries it the same way.

**Owner steps for the first release** (once per project):

1. Deploy staging, then production. Check that production's service has
   `LEMELY_STORAGE__RELEASE_SOURCE_BUCKET` set and that its corpus and
   corpus-uploads buckets exist. Check that both databases run PostgreSQL 17
   or later (`SHOW server_version_num;` gives 170000 or more); on older
   versions every release, rollback and restore fails.
2. In staging, upload and publish one PDF with its row; release that file and
   row; open it in production; roll the release back and restore it. Then merge
   the change that removes production from **Load reference data** (§3.5).
3. Release Catalogue, Grade boundaries and Mark schemes, reviewing any drift left
   by earlier **Load reference data** runs before accepting it.

## 4. When you actually do need CORS

Only if the browser loads the SPA from a **different origin** than it calls the API
on — a static host for the SPA, split subdomains, or a mobile WebView. Then, and
only then:

- Add `CORSMiddleware` in `lemely/web/app.py` with a **config-driven explicit
  allowlist**. Never `allow_origins=["*"]`.
- Set **`allow_credentials=False`**. This app authenticates with a bearer token in
  the `Authorization` header, never a cookie, so credentialed CORS is never needed —
  and `allow_credentials=True` combined with a permissive origin is the classic
  account-takeover shape.
- Remember the SSE path: `text/event-stream` responses need the same treatment, and
  any intermediate proxy needs `proxy_buffering off` (`web/nginx.conf:30`) or live
  progress arrives in one lump at the end.

This is a code change in `lemely/web/app.py`, not a compose-file change.

---

## 5. What will bite you in a real deploy

Honest constraints. Each is a real property of the code today, not a hypothetical.

### 5.1 The single-replica constraint is lifted

`.github/workflows/deploy.yml` now sets `--max-instances=3`. That number is a
cost ceiling, not a correctness one: nothing below depends on the instance
count, and three is simply enough to absorb a spike while a runaway cannot fan
out to a hundred containers. `--min-instances=0` is unchanged, so idle time
still costs nothing and the first request after idle still pays a cold start.

The multi-instance behaviour described here has not yet been observed against
a real deployment — this branch has never been deployed. The verification
checklist in the design spec's §8 exists to exercise it on staging, and until
someone runs it, everything below is what the code is built to do rather than
what has been seen to happen.

This section used to name two pieces of process-local state and pin the backend to one
instance because of them. Both are gone, and so are several more this document never
named — the design spec for this work
(`docs/superpowers/specs/2026-09-03-gcs-uploads-and-cloud-run-scale-out-design.md` §1.3)
found a longer list by reading the code. The table below is that same state inventory,
with a "now" column added:

| State | Where | Then | Now |
|---|---|---|---|
| Teacher paper store | `routers/teacher.py::_PaperStore` | In-process dict — a paper was visible only on the instance that received it, and lost on restart. | A `teacher_papers` Postgres row (migration `0024`). Every state change the grading worker makes is written to the row, so any instance's `GET /papers/{id}` sees it — including one that never ran the job. |
| Grading pool + lock | `routers/teacher.py::_grading_pool` | Pinned to one worker per instance because the event bus had no per-run scoping — a regrade landing on another instance could start a second run of the same paper. | Still one worker per instance, for a different reason: run state now lives on the row, not the pool, so raising the worker count is a one-line change later (DS13). A `processing` row silent past `LEMELY_GRADING__STALE_RUN_AFTER_SECONDS` (default 900s) is reclaimable by the next regrade — its instance died mid-run. |
| Job registry | `lemely/web/jobs.py` | An in-process `dict` behind a lock. Zero route callers — nothing ever read it. | **Deleted.** It backed nothing: `POST /student/correct` has always streamed over the event bus on the one HTTP connection the correction runs on, with no separate reconnect to lose. |
| OTP challenge store | `lemely/auth/otp.py::OtpStore` | In-memory — issued on one replica, verified on another, verification fails. | Postgres-backed (`DbOtpStore`, migration `0025`) — a code minted on one instance verifies on any other, keyed by channel. Parent sign-up and email verification both key off `channel=email`, which is the live path since `BUILD/DECISIONS.md` D-2026-09-08; the phone channel still shares this table but backs a kept-but-unused seam that no route reaches. |
| Auth cooldown store | `lemely/auth/cooldown.py::CooldownStore` | In-memory — the only abuse defence on public auth routes weakened by a factor of N instances. | Postgres-backed (`DbCooldownStore`, migration `0026`). |
| Event bus | `lemely/runtime/events.py::bus` | Unscoped — two concurrent SSE streams on the same instance received each other's frames, and the first stream to finish ended both. This, not instance count, is why the grading pool above was pinned to one worker. | Per-run channels via a context variable. Still an in-process bus, not a cross-instance one — irrelevant to `/student/correct` (one HTTP connection, start to finish, never reconnected) and the reason the grading pool stays one worker per instance above. |
| Scheme corpus | `output_dir/schemes` | A directory scan, per instance. | The existing `papers`/`mark_schemes` Postgres tables; the PDF itself lives in the storage bucket next to the scan. |
| Spend ledger | `output_dir/gemini_spend.json` via `CostLedger` | The $8 cap reset on every cold start; with N instances it would have become N independent caps. | Retired in the web process — see [§5.4](#54-performance-and-cost). The CLI and Gradio are unchanged and still enforce it. |
| Gemini response cache | `cache_dir/gemini` | Per instance. A cache, not a correctness issue. | **Unchanged — the only state left on this list.** More instances mean a lower hit rate, nothing else. |

Two trades were accepted deliberately here, not overlooked:

- **A budget alert is not a cap.** The web process enforces no USD ceiling on Gemini spend; a
  Google Cloud billing budget on the project (provisioned by `scripts/gcp-bootstrap.sh`, alerts at
  50/90/100%) is the only guard, and spend can pass it before anyone acts. See §5.4.
- **Queued is per instance.** The grading pool is one worker per instance. With three instances,
  at most three teacher runs proceed at once, and a paper can queue on one instance while another
  sits idle. Not a correctness bug — every instance answers a paper's status from the same row —
  just a scheduling one, accepted at this scale.

The nginx/web image never had this constraint and scales freely regardless.

### 5.2 The notification sweeper runs inside the API process, and Cloud Run can scale it to nothing

`create_app` starts one asyncio task (`lemely/web/app.py`, `_lifespan`) that every
`[notifications] sweep_poll_seconds` (60) runs five jobs from
`lemely/web/scheduled_notifications.py`: it publishes announcements whose `publish_at`
has passed, sends `streak_warning` at `streak_warning_hour` (19:00) and
`study_plan_reminder` at `study_plan_reminder_hour` (08:00) (each in the recipient's
**own** time zone, `users.timezone`), and purges expired student and console papers
(`purge_expired_papers`, `purge_expired_teacher_papers`) past their retention window.
There is no separate worker to deploy, and no cron to add. Two replicas are safe — the
announcement claim is `FOR UPDATE SKIP LOCKED` and every notification is deduped by
the unique index on `notifications` — but §5.1 still limits you to one for other
reasons.

**Timely delivery needs `--min-instances=1`, and `deploy.yml` sets `--min-instances=0`.**
At zero instances the container is not running and no sweep happens; the first request
after scale-up sweeps immediately and delivers late. For an announcement that is
correct-but-late. For a 19:00 streak warning it may mean **no warning at all that day**:
the per-zone memo and the dedupe key are both scoped to the user's civil date, so a
warning that was never sent on the 5th is not sent on the 6th under the 5th's key.
Raise `--min-instances` to 1 in `deploy.yml` when the notifications matter more than the
idle cost; until then this section is the honest statement of what the platform gives.

The same scale-to-zero gap applies to purge: at `--min-instances=0` a paper past its
retention cutoff is not deleted from storage until the next sweep runs, however long
the service sits idle. Unlike the streak warning, this is never a *skip* — the purge
query is idempotent and its cutoff is inclusive, so a paper that missed one sweep is
still purged by the next one, just later than the 30-day figure the data-handling page
states. The admin pipeline health screen's `purgeBacklog` metric (`lemely/db/admin_repo.py`,
`pipeline_health`) surfaces exactly this lag — the count of attempts and console papers
still present more than a day past their purge cutoff — so raise `--min-instances` if
that number runs persistently above zero.

At-risk rule 3 (≥14 days inactive) is still **not** delivered by anything: the alert
fires on correction, and a student who just uploaded is by definition active.

### 5.3 `make seed` seeds demo credentials — never run it against production

**Resolved in P6.10** (this section previously recorded that `seed_reference_data`
and `seed_demo_accounts` were stubs with a bare `pass`, so `make seed` inserted zero
rows and created zero accounts while logging a cheerful `db.seed.done`).

`make seed` now inserts the three supported subjects and creates one account per
role, with **fixed, published credentials** — `<role>@demo.lemely.local` /
`Demo-Lemely-1!`, including the parent, created through the same email signup
path as the other demo roles and linked directly to the demo student — no
invite is minted or redeemed for it. The full table is in
[`README.md`](../README.md).

That is the deployment-relevant part: **these are documented credentials, so seeding
a real deployment hands anyone who has read this repository a `platform_admin`
login.** `make seed` is a local-development and demo convenience. A production
bring-up runs `alembic upgrade head` and nothing else; create real accounts through
the normal signup/invite path.

`scripts/seed_e2e.py` remains the path that populates a database with realistic
marked papers, classes and analytics. Its accounts carry a **per-run random
`run_tag`**, so its emails and passwords differ on every run — fine for tests, and
the reason it cannot be the thing a document names.

One containerisation note: `ensure_supabase_env` (`lemely/runtime/supabase_env.py`)
resolves the stack keys by shelling out to `supabase status`, which does not exist in
a deployed container. Set `LEMELY_SUPABASE__SERVICE_ROLE_KEY` and
`LEMELY_SUPABASE__ANON_KEY` explicitly there — an already-exported value always wins,
so the helper is a no-op when they are set.

### 5.4 Performance and cost

- **`/api/teacher/overview` is 10–40× slower than everything else measured** — p50
  396 ms / p95 458 ms against 8–150 ms elsewhere (`reports/phase-6/load-sanity.md`,
  seeded data, concurrency 10). The shape of an N+1 across a teacher's classes and
  students. Not a failing test; it is the first place to look if the teacher console
  feels slow.
- **Load sanity reports numbers and no verdict**, deliberately. No latency threshold
  is specified anywhere in this build, and grading against an invented one would be
  manufactured precision.
- **The web process enforces no cap on Gemini spend (DS3).** A Google Cloud billing
  budget on the project — created by `scripts/gcp-bootstrap.sh` when
  `BILLING_ACCOUNT_ID` and `BUDGET_USD` are set, with alerts at 50/90/100% — is the
  only guard, and it is an alert, not a stop: spend can pass it before anyone acts.
  The CLI and Gradio are unchanged and still enforce the on-disk `$8.00` ledger.

### 5.5 Profile pictures go missing quietly when a signed URL cannot be signed

`GET /api/me/profile` answers `avatarUrl: null` both when no picture is set
and when object storage could not sign a URL for the one that is
(`_avatar_url_for` in `lemely/web/routers/me.py` never fails a profile read).
The UI cannot tell the two apart, so a signing failure looks exactly like "I
never uploaded a picture" — the upload returns 200, and the avatar is the
initials monogram everywhere, forever.

Nothing surfaces it except the log line. Check for it first:

```bash
gcloud logging read \
  'resource.type="cloud_run_revision"
   AND resource.labels.service_name="lemely-backend-<env>"
   AND jsonPayload.event="avatar_signed_url_failed"' \
  --project=<gcp-project-id> --limit=5 --freshness=7d
```

Signing on Cloud Run goes through the IAM `signBlob` API, because a
workload-identity credential has no local signer. That needs **two** separate
things, and only the first is an IAM grant:

* `roles/iam.serviceAccountTokenCreator` on the runtime service account, for
  itself — `scripts/gcp-bootstrap.sh` grants it.
* An access token scoped for `cloud-platform`. `storage.Client.SCOPE` is the
  three `devstorage.*` scopes only, so the credential the storage client holds
  refreshes to a storage-only token that `signBlob` refuses with
  `ACCESS_TOKEN_SCOPE_INSUFFICIENT` — a 403 no IAM policy change can fix.
  `GcsStorageBackend._signing_token` mints a second, correctly scoped
  credential for the signature; the storage client's own token is never reused.

### 5.6 Security posture as shipped

Good already: the backend image runs **non-root** (`Dockerfile:45,67`), carries no
compiler toolchain and no dev/test dependencies, and all 121 route operations are
authz-guarded with a generated matrix test that fails on drift (P6.3). Secrets are
`SecretStr` and are never hardcoded in the compose file — only the local-dev JWT
secret is, and §2 says why that must be overridden.

Still needed for anything public-facing, none of it built here: TLS termination
(nginx listens on plain `:80`), a rate limiter on the auth endpoints, and log
shipping. `LEMELY_LOGGING__FORMAT=json` is the one lever that already exists.

### 5.7 Rollback

**Rolling back past the paper-deletion release (migration `0039_paper_soft_delete`)
needs a forward fix, not a Cloud Run revision rollback.** Pre-0039 code cannot read
the two new enum values a revision rollback leaves in place: a teacher who has
received a `review_withdrawn` notice gets a `LookupError` (500) opening their inbox,
and every place that used to apply the soft-delete loader criterion stops applying
it, so deleted papers — including any already purged from storage — reappear in
history, averages and parent views. A schema-only `alembic downgrade` doesn't avoid
this either: dropping `deleted_at` makes deleted papers visible again on its own,
regardless of which code is running.

If a Cloud Run revision rollback is genuinely unavoidable, run these two statements
against the database **before** rolling back, and expect deleted papers to stay
visible until the roll-forward:

```sql
DELETE FROM notifications WHERE type = 'review_withdrawn';
UPDATE review_queue SET status = 'dismissed' WHERE status = 'withdrawn';
```

The safe path is always a forward fix on top of `0039`, not a rollback under it.

**Rolling back past the tutoring marketplace (migrations `0044_tutoring_enums_ext` to
`0051_tutor_evidence_uploads`) has the same shape.** Pre-0044 code cannot read the eight
tutoring notification types (`booking_request`, `booking_update`, `booking_note`,
`tutor_access`, `tutor_review`, `tutor_listing`, `parent_link`, `tutoring_report`), so
anyone holding one gets a `LookupError` (500) opening their inbox. If a Cloud Run
revision rollback across that release is unavoidable, run this **before** rolling back:

```sql
DELETE FROM notifications WHERE type IN ('booking_request','booking_update','booking_note','tutor_access',
  'tutor_review','tutor_listing','parent_link','tutoring_report');
```

Tutoring profiles, bookings and grants are then invisible, not lost, until the
roll-forward. A schema downgrade past `0044` also drops the eight tutoring
notification toggles from `notification_preferences`. On the roll-forward they come
back as `true` for everyone, so users who had opted out of one of those notices start
receiving it again. Downgrading past `0049` destroys the tutor access audit log:
snapshot `tutor_access_audit` first. As with `0039`, the safe path is a forward fix.

**Rolling back past reference releases (`0065_reference_release`) is refused once
anything was released.** The downgrade stops while any changeset records a
release or rows a rollback kept: those rows are the record of what a release
changed in production and the only way to roll it back. Fix forward; to undo a release itself, roll
it back in the console (§3.7), not the schema.

### 5.8 Answer binding: the settings, what changes on first start, the way back

Marking a scanned script now ties each answer to its question by the question
labels the model sees, then checks that tie before anything is marked
(`lemely/io/binding`, `lemely/core/binding_gate.py`). A paper whose answers cannot
be trusted to sit on the right questions is **held**: not marked, not stored, no XP,
no "your paper is marked" notification, and the upload ends `failed` with a fixed
sentence. A question whose answer could not be tied to it at all is stored as an
unmarked zero, flagged for the teacher.

**Settings** (`[binding]` in `lemely.toml`, or the environment):

| Variable | Default | Meaning |
|---|---|---|
| `LEMELY_BINDING__BINDER` | `label` | `label`: the model lists labels and writing, and the code binds them to the mark scheme. `legacy`: the model hands out question ids itself, as before this change. |
| `LEMELY_BINDING__GATE` | `enforce` | `enforce`: a paper that fails the checks is held. `observe`: the checks run and are logged, nothing is held and the check after marking does not run. `off`: no checks. |
| `LEMELY_BINDING__READ_MODEL` | `gemini-3.8-flash` | The label binder's model. Only this model returned a usable list when it was measured; the extraction default is a cheaper model that did not. |
| `LEMELY_BINDING__SECOND_READ` | `true` | Read the script a second time (task tag `binding_second_read`) so two reads can be compared and a bad first read replaced. Doubles the binding step's cost. |
| `LEMELY_BINDING__RETRY_MODEL` | `gemini-3.8-flash` | The model of the legacy binder's one retry. |

**What changes on first start.** Nothing needs migrating, and the defaults are the new
behaviour: every scanned paper except one that is all multiple choice (next
paragraph) goes through the label binder, with two reads of the script on
`gemini-3.8-flash`, and every marker cache entry is cold once (the marker prompt
changed). The cost and time that were measured: one pilot
paper (a 19-page theory script) ran the whole sequence (extraction with both reads,
the checks, marking) in 572 s for $0.197, and used 157,824 tokens
(`.superpowers/sdd/task-13-report.md`). That is one paper; there is no distribution
behind it. The paper shapes read live so far are **one theory paper**: other
subjects, multiple-choice papers and handwriting styles have not been read with the
label binder against a real scan, so watch the hold rate (below) after the first
real traffic.

**A paper that is all multiple choice keeps the legacy binder.** When every marked
question of the mark scheme is multiple choice, the paper is read by the legacy
binder under the configured gate (one read, and one retry on
`LEMELY_BINDING__RETRY_MODEL` if the checks fail), whatever `LEMELY_BINDING__BINDER`
says. The reason is that the label binder is unmeasured on that shape: it has been
read live on one theory paper and on no multiple-choice scan, so the shape keeps the
behaviour it had before. Such a paper's `binding_gate_result` line carries
`binder="legacy"` and `binder_by_paper_shape=true` (the field is `false` when
`legacy` is what was configured). The rule is in code
(`lemely/io/binding/orchestrate.py`, `binder_for`), not a setting; what lifts it is a
live read of a multiple-choice scan by the label binder that passes, followed by a
code change.

**The way back is configuration, not a revision rollback.** Set
`LEMELY_BINDING__BINDER=legacy` and `LEMELY_BINDING__GATE=off` and restart: extraction
is then what it was before this change. The gate cannot be off under the label
binder (startup refuses `binder="label"` with `gate` other than `enforce`, because
its coverage and lost-item checks are what stops lost writing being published as a
blank), so switch both together. `gate="observe"` with `binder="legacy"` keeps the
checks running and logged without holding anything, which is the way to watch the
gate before trusting it. Rolling the Cloud Run revision back is not needed to
undo this: the console's stored reports (`teacher_papers.report_json`) are kept in
the pre-change shape, so older code still loads them, but that is a safety net, not
the plan.

**Two log lines to watch.**

- `binding_gate_result`: one per scanned paper. Carries the binder, the gate mode,
  the failed check ids (`G1` to `G9`), whether the second read replaced the first
  (`retried`), the items the reader's reply lost (`drops`) and the unaligned leaf
  count and reasons.
- `binding_held`: one per held paper, from the student upload job (`upload_id`) and
  the teacher console job (`paper_id`). Carries the verdict, the `stage`
  (`before_marking` or `after_marking`), the failed check ids and the reasons.

A rising share of `binding_held` among scanned papers means scans are arriving with
pages missing or out of order (the usual cause, and the sentence the student sees
says so), or that the reader is failing on a paper shape it has not been measured
on. Group by `failed_checks` first: a single check dominating points at one cause.
If the rate stays high on ordinary scans, switch to the legacy binder by
configuration while it is investigated. A held paper has no queue yet (that is plan
1B): the student uploads again, the teacher re-runs or uploads again. A held paper,
whether it was held before marking or after, is read afresh on a re-run: its reads
are removed from the response cache when it is held, so the same reads cannot bring
the same hold back (the marker's cached replies are kept).

### 5.9 Roll back to Gemini (config only)

Since sub-project C every task tag defaults to `claude-haiku-5-5`. To run the pre-flip
Gemini configuration with no code change and no Anthropic key, put this in `lemely.toml`
(or set the same keys as `LEMELY_GEMINI__*` / `LEMELY_BINDING__*` variables). TOML cannot
write `None`, so `adjudication_model = ""` is how adjudication is turned off (and
escalation is back on, as it was). `lemely doctor` then passes without `ANTHROPIC_API_KEY`
and needs `GEMINI_API_KEY`. `tests/test_claude_default_flip.py` loads this exact block.

```toml
[gemini]
model = "gemini-2.5-flash"
mark_scheme_model = "gemini-2.5-flash"
extraction_model = "gemini-3.5-flash-lite"
correction_model = "gemini-3.1-flash-lite"
generation_model = "gemini-3.5-flash-lite"
scan_metadata_model = "gemini-3.5-flash-lite"
escalation_model = "gemini-3.8-flash"
escalation_confidence_threshold = 0.80
correction_shared_prefix = false
claude_cache_for = {}
claude_effort_for = {}
review_confidence_threshold_for = {}
adjudication_model = ""
adjudication_max_leaves = 3
adjudication_confidence_threshold = 0.80
adjudication_drawing_leaves = false
adjudication_drawing_max_leaves = 3
adjudication_reread_disagreed = false
correction_retry_median = false

[binding]
read_model = "gemini-3.8-flash"
retry_model = "gemini-3.8-flash"
```

`correction_retry_keep_higher = true` now also needs `correction_retry_median = false`
(median is on by default); a config with only the first fails at startup.

---

### 5.10 Tutoring marketplace: what a deploy needs

The feature ships as migrations `0044` to `0051` and adds no new service. What it
asks of a deploy, in the order you will meet it:

**Run the bootstrap script before the first deploy: it creates the evidence
bucket.** Tutors upload qualification documents and evidence of teaching (not identity documents) to a private bucket named
by `LEMELY_STORAGE__TUTOR_EVIDENCE_BUCKET`. `.github/workflows/deploy.yml` sets it
per environment to `<project-id>-tutor-evidence-<env>`, the same rule as the other
two buckets (override with the `GCS_TUTOR_EVIDENCE_BUCKET` environment variable).
`scripts/gcp-bootstrap.sh` creates the staging and the production bucket with
uniform bucket-level access and public access prevention, enforces both settings
again on every run (so a bucket made by hand earlier is brought into line), grants
the runtime service account `roles/storage.objectAdmin` and
`roles/storage.legacyBucketReader` on that bucket only, grants the deploy account
(`lemely-deployer`) `roles/storage.legacyBucketReader` on that bucket only (for
the deploy-time check below), and leaves the 90-day delete rule on uploads only.
Nothing runs the script for you: an operator runs it once per project, and again
after this change on a project bootstrapped before it. If creating the bucket
fails because the name is taken, another project owns it and the script stops
there. Do not deploy: create a private bucket under another name by hand in this
project (the same settings and the three grants above), set
`GCS_TUTOR_EVIDENCE_BUCKET` for that environment to its name, and expect the
script to keep stopping at that step, because it does not read the override.

**Confirm the project number before the first production deploy.** The backend
uses the evidence bucket only if this project owns it, so it needs this project's
number in `LEMELY_STORAGE__GCS_PROJECT_NUMBER`. `deploy.yml` reads the number out
of the `GCP_WORKLOAD_IDENTITY_PROVIDER` variable
(`projects/<number>/locations/global/workloadIdentityPools/...`), which the
bootstrap prints, and stops before the rollout if the variable has another shape. The script also prints the
project's number at the end: the variable must start with
`projects/<that number>/`. No new variable is needed.

The default name `lemely-tutor-evidence` is a bucket name anyone can create in
GCS's global namespace, so a deploy that used it would send tutors' documents to
that bucket's owner. The `gcs` backend therefore refuses it when it is built
(`ConfigError`), and before its first use of the evidence bucket reads the
bucket's settings and refuses it unless public access prevention is `enforced`,
uniform bucket-level access is on, and the bucket's owning project number is
`LEMELY_STORAGE__GCS_PROJECT_NUMBER`. The owner check matters because the other
two settings are the owner's to set: a stranger who registered the
per-environment name first could enforce both and grant our runtime account
access. With the number unset the bucket is refused without a read. The read
needs `storage.buckets.get`, which is why the script grants `legacyBucketReader`.
A refusal makes document uploads answer 503 ("storage unavailable") and the
admin's document links come back empty; scans and avatars are unaffected. A
failed check is not remembered, so fixing the bucket or the setting takes effect
on the next request. The `local` backend keeps the default, where it is only a
directory name, and ignores the number. The signed links use the same signing
path as avatars, which the script already enables with
`roles/iam.serviceAccountTokenCreator` on the runtime account.

**Two places show a bad evidence bucket before a tutor does.** A step near the end of
`deploy.yml`'s `deploy-backend` job reads the bucket as the deploy account and
fails the deploy unless it is private and owned by the number the service was
given, so a deploy whose bootstrap was not re-run is red, not green with uploads
answering 503. `lemely doctor` reports the same decision on its
`tutor_evidence_storage` line (advisory, like `storage_backend`): with `local`,
that the evidence directory is writable; with `gcs`, the placeholder name or an
unset number offline, and otherwise the backend's own privacy-and-owner check
(`--no-network` skips that read).

**Email is in mock mode until a key is set.** Without `[email] api_key`
(`RESEND_API_KEY` in the pipeline), queued tutoring emails are recorded as
`skipped` with reason `mock_provider`, startup logs a warning, and the admin
approval queue (X-04) shows "Email delivery: mock". A deploy can look healthy while
no booking email goes out. At most `[tutoring] email_daily_cap` (35) are sent a
day, and parents' instant emails have their own `[tutoring] parent_instant_email_daily_cap` (35); a skipped or failed email is not retried; delivery is one more job on the in-process
sweeper (§5.2), so at `--min-instances=0` queued emails wait for the next
instance. See `docs/email-delivery.md`.

**Search indexing needs a staging check after the first deploy with the worker
change (decision-log row 17; checklist not yet run).** Tutor cards are indexable by
default and the edge worker decides per card; the directory page is never indexed.
After deploying `web/worker/robots.ts` and the `run_worker_first` change in
`web/wrangler.jsonc` to staging, with one seeded tutor who is indexable and one who
opted out, run:

```bash
curl -sI https://staging.lemelyig.com/tutors                       # expect X-Robots-Tag: noindex, follow
curl -sI https://staging.lemelyig.com/tutors/<indexable-tutor-id>  # expect no X-Robots-Tag; content-type: text/html
curl -sI https://staging.lemelyig.com/tutors/<opted-out-tutor-id>  # expect X-Robots-Tag: noindex, nofollow
curl -sI https://staging.lemelyig.com/tutors/not-a-uuid            # expect X-Robots-Tag: noindex, nofollow
curl -s  https://staging.lemelyig.com/robots.txt                   # expect no Disallow line for /tutors, and "Allow: /api/public/tutors/" above "Disallow: /api/"
```

If the indexable card carries a `noindex` header, the worker lookup is failing and
the card is failing closed; check the API's `GET /api/public/tutors/<id>` first, and that `web/public/robots.txt` still allows `/api/public/tutors/` ahead of `Disallow: /api/` (a crawler that cannot fetch that lookup sees every card error). A
`web/public/_headers` rule for `/tutors` would mark every card `noindex` and is
deliberately absent. The self-hosted nginx deploy (`web/nginx.conf`) cannot look
tutors up, so it marks every `/tutors` page `noindex, nofollow`. There is no
sitemap. An opt-out reaches the edge within 60 seconds, but a search engine drops
a card only when it next visits it, which can take weeks.

**Rate limiting the public directory is an ops step, not application code.** The
application has no per-IP limit on `/api/public/*` (its limiter is process-local).
The worker caches `GET /api/public/tutors*` and `/api/public/tutoring-areas` for 60
seconds, which spares the database but does not slow a scraper. Add a Cloudflare
WAF rate-limiting rule on `/api/public/*`. Whether the Cloudflare plan in use offers
rate-limiting rules has not been checked (`docs/tutoring/SPEC.md` section h); if it
does not, the 60-second cache is the only protection. The threshold is not decided.

**Retention: there is none.** No job deletes tutoring records. The tutor access
audit log (`tutor_access_audit`), the platform-admin read log
(`tutoring_admin_access`), `parent_link_events` and `email_outbox` grow without
bound; `tutor_evidence_uploads` (the append-only log of upload attempts, no personal
data) is never pruned either; tutor profiles are closed, never deleted; blocks and reports are kept; and
an account that owns a tutor profile or is part of a booking cannot be deleted
until an offboarding procedure exists. A retention period for these tables is
undecided (ADR-T02). Evidence files stay in the bucket; a schema downgrade does
not delete storage objects.

Rollback across the release is in §5.7.

## 6. Deployment checklist

Copy this. Every line maps to something above. It's written for the generic
"nginx + any container host" shape — if you're using the automated GitHub
Actions pipeline (`docs/ci-cd.md`, Cloud Run + Cloudflare Workers), most of
this is handled by the workflow itself; use `docs/ci-cd.md`'s own credentials
checklist instead, which maps to this one but names exact secrets and skips
the nginx-specific lines (there is no nginx in that path — Cloudflare Workers
replaces it).

```
[ ] Supabase Cloud project created; region matches the container host
[ ] LEMELY_DATABASE__URL set, pooler port 6543, prefix postgresql+psycopg://
[ ] LEMELY_SUPABASE__URL set to the project URL
[ ] LEMELY_SUPABASE__JWT_SECRET set to the REAL secret  <-- nothing warns you
[ ] LEMELY_SUPABASE__ANON_KEY + __SERVICE_ROLE_KEY set
[ ] ANTHROPIC_API_KEY set (every task tag defaults to a claude- model); a spend limit exists on the
    Anthropic workspace, and the key belongs to a dedicated workspace (Files API storage and code
    execution are not ZDR-eligible)
[ ] GEMINI_API_KEY set (mark_scheme parsing stays on a gemini- model by default)
[ ] LEMELY_STORAGE__BACKEND=gcs -- the "local" default writes to per-container
    disk, invisible across instances (§5.1)
[ ] A spend guard exists on the Gemini project (a billing budget or equivalent) --
    the web process itself enforces no USD cap (§5.4)
[ ] RESEND_API_KEY set (or accept the mock provider and no mail sent)
[ ] Tutoring: gcp-bootstrap.sh run since the evidence bucket owner check was
    added, so <project-id>-tutor-evidence-<env> exists, private, readable by the
    deploy account, before the first deploy (deploy.yml sets
    LEMELY_STORAGE__TUTOR_EVIDENCE_BUCKET to it, §5.10)
[ ] Tutoring: LEMELY_STORAGE__GCS_PROJECT_NUMBER is this project's number
    (deploy.yml: GCP_WORKLOAD_IDENTITY_PROVIDER starts with projects/<number>/,
    the number gcp-bootstrap.sh prints; §5.10)
[ ] Tutoring: the staging curl -sI checklist in §5.10 run after the first worker deploy
[ ] Tutoring: a Cloudflare WAF rate-limit rule on /api/public/* (or accept the 60 s cache only)
[ ] scripts/gcp-bootstrap.sh run once (creates the five buckets per
    environment, grants objectAdmin on uploads, avatars, tutor evidence and
    corpus uploads but only objectCreator + objectViewer on the corpus bucket
    (one-year retention, no delete or overwrite), grants serviceAccountTokenCreator
    for signed URLs, applies the 90-day rule to uploads and the two-day rule to
    corpus uploads, sets the corpus-uploads CORS in staging only, and creates the
    billing budget)
[ ] LEMELY_STORAGE__CORPUS_BUCKET + __CORPUS_UPLOADS_BUCKET match the buckets that
    exist (deploy.yml sets <project-id>-corpus-<env> and <project-id>-corpus-uploads-<env>)
[ ] LEMELY_STORAGE__BUCKET + __AVATAR_BUCKET + __TUTOR_EVIDENCE_BUCKET match the
    buckets that exist (deploy.yml sets <project-id>-{uploads,avatars,tutor-evidence}-<env>
    by default)
[ ] alembic upgrade head run as an explicit step, NOT via the entrypoint
[ ] python scripts/ingest_thresholds.py run once against this database (§3.5) --
    migrations create component_thresholds/option_thresholds empty; grading
    stays refused (GradeBoundaryStore raises) until this has run
[ ] Upgrading an EXISTING database, not creating one: ingest_thresholds.py
    re-run so every verified row's max_mark is checked against the PDF (§3.5)
[ ] Backend pinned to max 1 instance
[ ] Volume mounted at /app/.lemely-cache so the $8 spend ledger survives
[ ] web/nginx.conf proxy_pass repointed if the host has no Compose DNS
[ ] TLS terminated in front of nginx
[ ] Verified: 401 no token / 200 valid token / 403 wrong role on a real route
[ ] Verified: GET /api/health reports gradeBoundariesLoaded: true
```

That last line is the cheapest end-to-end proof that the deploy is wired correctly —
it exercises DNS, the proxy, `Authorization` forwarding, JWT validation against the
right secret, and RBAC in a single pass. It is exactly what was run against the local
stack in P6.4.
