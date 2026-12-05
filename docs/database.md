# Database & local Supabase stack

Lemely's data layer is **PostgreSQL**, run locally via the **Supabase** stack
(Docker) and, in production, via any managed Postgres **17 or later** (staging,
production, the local stack and CI all run 17; reference releases and rollbacks
use `transaction_timeout`, which 16 lacks). The relational schema is
owned by **SQLAlchemy 2 + Alembic** (in `lemely/db/`). Supabase additionally
provides **Auth (GoTrue)** and **Storage**; those own the `auth` and `storage`
schemas respectively, while everything in `public` is defined by our models.

## Prerequisites

- Docker (daemon running)
- Supabase CLI (`supabase --version`) — install: <https://supabase.com/docs/guides/cli>
- Python deps: `make dev` (installs the `db` extra: SQLAlchemy, Alembic, psycopg, PyJWT)

## One-time / everyday commands

| Command | What it does |
| --- | --- |
| `make db-up` | `supabase start` (boots Postgres/Auth/Storage/Studio), then `alembic upgrade head` |
| `make db-status` | Show local stack URLs + keys (`supabase status`) |
| `make db-migrate` | Apply pending Alembic migrations to the running DB |
| `make db-revision m="msg"` | Autogenerate a migration from model changes |
| `make db-downgrade` | Roll back one migration |
| `make db-reset` | Wipe Postgres, re-apply migrations, re-seed demo data |
| `make seed` | Seed reference data + demo accounts (idempotent) |
| `make db-down` | `supabase stop` |

First `supabase start` downloads several container images (a few hundred MB) and
can take a few minutes. Subsequent starts are fast.

## Local endpoints (defaults)

| Service | URL / port |
| --- | --- |
| API gateway (Kong) | `http://127.0.0.1:54321` |
| Postgres | `127.0.0.1:54322` (user `postgres`, password `postgres`, db `postgres`) |
| Studio (DB UI) | `http://127.0.0.1:54323` |
| Inbucket/Mailpit (local email) | `http://127.0.0.1:54324` |

Run `make db-status` to print the current anon key, service-role key, and JWT
secret. These local-dev values are **well-known and non-secret**; production
values must be supplied via environment variables (never committed).

## Configuration

Settings live under `[database]` and `[supabase]` in `lemely.toml` (see
`lemely.toml.example`) or via env vars:

- `LEMELY_DATABASE__URL` — full SQLAlchemy URL (default targets local Supabase).
- `LEMELY_SUPABASE__URL` / `LEMELY_SUPABASE__JWT_SECRET` /
  `LEMELY_SUPABASE__ANON_KEY` / `LEMELY_SUPABASE__SERVICE_ROLE_KEY`.

Precedence is the same everywhere: env > `.env` > `lemely.toml` > defaults.

## Migrations

- Models: `lemely/db/models/` — every model module is registered in
  `import_all_models()` so Alembic autogenerate and `create_all` never miss one.
- Config: `alembic.ini` + `lemely/db/migrations/env.py`. The DB URL is taken
  from `Settings` (not `alembic.ini`), so migrations honour the same precedence
  as the app.
- Constraint/index names follow a fixed naming convention (`lemely/db/base.py`)
  so later migrations can reference them by name — this underpins the
  **additive-only** migration guarantee for Phases 2–5.

Workflow: change a model → `make db-revision m="describe change"` → review the
generated file in `lemely/db/migrations/versions/` → `make db-migrate`.

### Extensions

`btree_gist` is the first Postgres extension that Alembic creates. Migration
`0044_tutoring_enums_ext` runs `CREATE EXTENSION IF NOT EXISTS btree_gist`
because the tutoring tables use GiST exclusion constraints that mix equality on
a UUID with a range (no double booking of a tutor, no overlapping availability).
No earlier revision creates an extension. The downgrade never drops it, because
it may have existed before `0044`. The role that runs `alembic upgrade` must be
allowed to create it. The extension is created in the default schema, so the
Supabase advisor is expected to flag `extension_in_public`; that warning is
accepted (`docs/tutoring/SPEC.md` section h, O-14).

### Tenancy for tutoring

Tutoring adds no tenant. The tutoring tables have no `school_id`, and a tutor
profile belongs to a user, not to a school (`docs/tutoring/adr/ADR-T03-tenancy.md`).
Existing school scoping is unchanged. A tutor reaches a student's data only
through a student-issued grant (`tutor_data_grants`), never through a class
roster, and the two gates are never combined. `school_admin` sees nothing of
tutoring. The eight revisions are `0044` to `0051`; the `0049` downgrade destroys
the tutor access audit log (see `docs/deployment.md` section 5.7).
`0051_tutor_evidence_uploads` adds `tutor_evidence_uploads`, an append-only log of
evidence upload attempts (profile and time only) that the 20-per-24-hours upload
quota counts; deleting a file does not remove its attempt.

### Reference releases

`0068_reference_release` adds the release record (`docs/deployment.md` §3.7):
`release_transfers` (a staging bundle or a production transfer, with its
manifest), `release_chunks` (chunk bodies, at most 4 MiB each by CHECK) and
`release_files` (corpus files a production transfer copies). Chunks are deleted
when a transfer commits or expires; a committed transfer is kept as the
release's record. `reference_changesets` gains `release_no` (unique, set exactly
for `kind = 'release'`), `source` and `kept`; like the rest of that table they
are append-only. Purging an admin keeps their transfers and changesets and
clears `created_by`. The downgrade refuses once anything was released.

Releases and production rollbacks set `transaction_timeout`, `lock_timeout`
(5 s) and `idle_in_transaction_session_timeout` (60 s) with `SET LOCAL`, so a
pooler must keep a transaction on one connection (transaction pooling is fine;
statement pooling is not). A timeout surfaces as `busy_retry`: 503 in
production, 409 in staging.

## Why Alembic owns `public`, not Supabase migrations

Supabase's own migration mechanism (`supabase/migrations/*.sql`) is left unused
for `public` so the Python backend is the single source of truth for the schema
(typed models, autogenerate, one review surface). `supabase/seed.sql` is
therefore intentionally empty — it would run before Alembic during
`supabase db reset` and cannot reference app tables. App seeding is Python-side
(`make seed`).
