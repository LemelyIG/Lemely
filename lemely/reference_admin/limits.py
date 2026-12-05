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
