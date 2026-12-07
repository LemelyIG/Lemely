"""Size and count limits of the reference admin console (plan "Limits")."""

from __future__ import annotations

MIB = 1024 * 1024

IMPORT_MAX_BYTES = 8 * MIB
IMPORT_MAX_ROWS = 5_000
DRAFT_BODY_MAX_BYTES = 8 * MIB
PUBLISH_BODY_MAX_BYTES = 8 * MIB
PUBLISH_MAX_DRAFTS = 2_000
PAGE_SIZE_MAX = 200

CORPUS_FILE_MAX_BYTES = 100 * MIB
PDF_MIN_PAGES = 1
PDF_MAX_PAGES = 500

UPLOAD_ATTEMPT_SECONDS = 24 * 60 * 60
SIGNED_READ_SECONDS = 300

# Releases (phase 3, "Limits"). The chunk limit is also a CHECK on ``release_chunks.body``.
CHUNK_MAX_BYTES = 4 * MIB
BUNDLE_MAX_BYTES = 48 * MIB
BUNDLE_MAX_ROWS = 50_000
#: Chunks a manifest may list, all datasets together. Two neighbouring chunks of
#: one dataset hold more than CHUNK_MAX_BYTES together, so a bundle staging builds
#: has fewer than 2 * 48 / 4 + 2 per dataset (34 for five datasets).
BUNDLE_MAX_CHUNKS = 64
RELEASE_MAX_CHANGED_ROWS = 20_000
RELEASE_MAX_FILES = 500
TRANSFER_SECONDS = 24 * 60 * 60
COPY_LINK_SECONDS = 900
#: A release route's JSON body (a manifest of at most BUNDLE_MAX_CHUNKS chunks is a few KiB).
RELEASE_BODY_MAX_BYTES = 1 * MIB
RELEASE_LOCK_TIMEOUT_SECONDS = 5
#: A commit call promotes staged files for at most this long, then answers 202.
RELEASE_PROMOTE_SECONDS = 45
#: A commit's transaction rolls back (busy_retry) once it has run this long.
RELEASE_COMMIT_SECONDS = 90
#: Every release request answers within this (Cloudflare cuts a proxied request at 125 s).
RELEASE_REQUEST_SECONDS = 110
#: Kept at the end of a release request to answer once its work stops.
RELEASE_ANSWER_MARGIN_SECONDS = 5
#: A commit starts its transaction only with at least this much of the request left.
RELEASE_MIN_COMMIT_SECONDS = 10
#: After a rollback preview ends, that admin waits this long before the next one
#: (each preview holds the exclusive reference lock for a full simulated rollback).
ROLLBACK_PREVIEW_COOLDOWN_SECONDS = 5

# Automations (phase 4, "Limits"). A tick starts no step after 45 s and a step
# takes at most 30 s, so a tick ends inside Cloud Scheduler's 180 s deadline (A4).
TICK_START_SECONDS = 45
STEP_SECONDS = 30
LEASE_SECONDS = 120
#: Claims of one cursor; the claim after the last one fails the run (A7).
STEP_ATTEMPTS = 3
#: A step the busy PDF sandbox turned away is retried after this wait, attempt given back.
SANDBOX_BUSY_RETRY_SECONDS = 60
#: Busy tries in a row of one step after which the run is marked for review (about 1 h).
SANDBOX_BUSY_TICKS = 60
RUN_MAX_DRAFTS = 2_000
FETCH_PDF_MAX_BYTES = 10 * MIB
FETCH_HTML_MAX_BYTES = 2 * MIB
FETCH_JSON_MAX_BYTES = 10 * MIB
FINDINGS_PER_RULE = 500
RUN_LOG_MAX_LINES = 500
#: A closed run (its status, counts and cursor) is kept two years for the audit log.
RUN_KEEP_DAYS = 730
#: A closed run's log lines (``automation_run_steps``) are dropped after this.
RUN_STEPS_KEEP_DAYS = 90
#: Old runs one tick deletes, and old runs whose log lines one tick drops.
RUN_PRUNE_BATCH = 100
ALERT_EMAILS_PER_DAY = 6
#: A failed run's job waits this * 2^failures in a row, never longer than its interval.
BACKOFF_BASE_MINUTES = 15
