"""Object storage seam.

:class:`StorageBackend` is the Protocol the Google Cloud Storage backend
(:mod:`lemely.io.storage_gcs`), the local filesystem backend
(:mod:`lemely.io.storage_local`) and the test fake implement.

The deployed backend is Google Cloud Storage. The public "How Lemely handles
your data" page says so in as many words, and
``web/tests/unit/dataHandling.test.ts`` asserts that this module and that
copy still agree — so if this seam is ever pointed somewhere else, fix
``web/src/portals/marketing/dataHandling.ts`` in the same change rather than
relaxing the test. Where a user's scan is kept is a disclosure, not an
implementation detail.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, BinaryIO, Final, Literal, Protocol

from lemely.runtime.errors import LemelyError

if TYPE_CHECKING:
    from datetime import datetime

    from lemely.runtime.config import Settings, StorageSettings


class StorageObjectNotFoundError(KeyError):
    """Raised by :meth:`StorageBackend.download` for a missing object.

    Distinct from :class:`~lemely.runtime.errors.ExternalServiceError` so
    callers can distinguish "no such object" (an expected, handled case — e.g.
    an optional sibling mark-scheme upload) from a genuine backend failure.
    Every :class:`StorageBackend` implementation raises this same type,
    matching the shared-fake precedent set for GoTrue.
    """


class StorageObjectTooLargeError(ValueError):
    """Raised by :meth:`StorageBackend.download` for an object past the caller's ``max_bytes``.

    The backend stops reading one byte past the cap, so the caller never holds
    more than ``max_bytes + 1`` bytes of an object it will refuse anyway.
    """


class StorageBackend(Protocol):
    """Upload, download, delete and signed-URL operations against object storage."""

    def upload(
        self,
        bucket: str,
        object_path: str,
        data: bytes,
        content_type: str | None,
    ) -> None:
        """Write ``data`` to ``object_path`` in ``bucket``."""
        ...

    def download(self, bucket: str, object_path: str, *, max_bytes: int | None = None) -> bytes:
        """Return the bytes stored at ``object_path`` in ``bucket``.

        With ``max_bytes``, at most ``max_bytes + 1`` bytes are read, and an
        object longer than ``max_bytes`` raises :class:`StorageObjectTooLargeError`.
        """
        ...

    def delete(self, bucket: str, object_path: str) -> None:
        """Remove ``object_path`` from ``bucket``. A missing object is not an error."""
        ...

    def create_signed_url(
        self,
        bucket: str,
        object_path: str,
        expires_in: int,
        *,
        disposition: str | None = None,
        content_type: str | None = None,
    ) -> str:
        """Return a URL that reads ``object_path`` for ``expires_in`` seconds.

        Exists for two consumers whose bytes must be reachable without the
        caller's session, for a limited time: profile pictures (the browser
        fetches the image directly) and tutor evidence files, which a platform
        admin downloads through a 300 s link (SPEC §b.2 A2, THREAT-MODEL SC-22).
        Every other consumer downloads through the backend instead, which is
        why this is the only read that produces a URL rather than bytes.

        ``disposition`` is a ``Content-Disposition`` value the response must
        carry (``attachment; filename=...`` for evidence, so a browser saves the
        file rather than rendering it). ``None`` leaves the response as the
        object is stored, which is what avatars need. ``content_type`` is the
        ``Content-Type`` the response must carry whatever the object's stored
        metadata says (SC-22: an evidence file's type from its database row,
        which was sniffed from its bytes); ``None`` leaves the stored type.

        Raises :class:`~lemely.runtime.errors.ExternalServiceError` when the
        configured credentials cannot sign. Callers that merely *display* an
        avatar treat any failure as "no avatar" rather than an error — see
        ``lemely.web.routers.me._avatar_url_for`` — because a profile read
        must not fail just because object storage is unreachable.
        """
        ...


#: Which of the two corpus buckets an object is in. ``uploads`` holds what a browser
#: sent and nobody has verified; ``corpus`` holds verified files, for good.
CorpusArea = Literal["uploads", "corpus"]

#: How long a corpus download link works. Short: it is minted per open, for an admin.
CORPUS_SIGNED_READ_SECONDS: Final = 300

#: How long a staging copy link works (releases R10): one file, fetched by production now.
CORPUS_COPY_SECONDS: Final = 900

_OBJECT_KEY: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*")
_MAX_OBJECT_KEY: Final = 512


class CorpusObjectTooLargeError(LemelyError):
    """A corpus object is larger than the caller allows. Retrying cannot help."""


@dataclass(frozen=True)
class ObjectStat:
    """What identifies one stored version of an object. ``crc32c`` is base64, as GCS sends it."""

    generation: int
    size: int
    crc32c: str


#: Most objects one :meth:`CorpusStore.list_objects` page holds.
CORPUS_LIST_PAGE: Final = 500


@dataclass(frozen=True)
class ListedObject:
    """One corpus object as a listing names it."""

    path: str
    size: int
    created: datetime


@dataclass(frozen=True)
class ObjectPage:
    """One listing page; ``next_token`` is ``None`` on the last."""

    objects: tuple[ListedObject, ...]
    next_token: str | None


class CorpusStore(Protocol):
    """Exam files: a browser uploads, the server verifies, and a verified file is immutable.

    Separate from :class:`StorageBackend` because the rules differ. There are two
    buckets. ``start_upload`` and ``discard`` touch only the uploads bucket,
    ``signed_read`` only the corpus bucket, and ``promote`` copies from the first
    to the second; ``list_objects`` only reads the corpus bucket. Nothing deletes
    from or overwrites in the corpus bucket, and this protocol has no operation
    that could.

    Every method raises ``ValueError`` for an unsafe object key,
    :class:`~lemely.runtime.errors.ExternalServiceError` when storage is
    unavailable or a bucket is refused, and :class:`StorageObjectNotFoundError`
    when the named generation is not there (unless it says otherwise).
    """

    def start_upload(self, path: str, *, size: int, content_type: str, origin: str | None) -> str:
        """Return a URL the browser at ``origin`` can create ``path`` through, once.

        The URL is a credential: never log or store it. ``size`` is only what the
        caller declared; check it with :meth:`stat` afterwards.
        """
        ...

    def stat(self, path: str, *, area: CorpusArea = "uploads") -> ObjectStat | None:
        """Return the live object's identity, or ``None`` when there is none."""
        ...

    def download_to(
        self,
        path: str,
        dest: BinaryIO,
        *,
        generation: int,
        max_bytes: int,
        area: CorpusArea = "uploads",
    ) -> str:
        """Stream exactly ``generation`` into ``dest`` and return its SHA-256 (hex).

        Raises :class:`CorpusObjectTooLargeError` before writing past ``max_bytes``.
        """
        ...

    def promote(
        self, src: str, dest: str, *, generation: int, timeout: float | None = None
    ) -> bool:
        """Copy upload ``src`` at ``generation`` to corpus ``dest``; never overwrites.

        ``False`` means ``dest`` already exists and is untouched: the caller must
        compare it. A lost response followed by a retry also reads as ``False``.
        ``timeout`` (seconds) bounds the whole copy, retries included; past it,
        :class:`~lemely.runtime.errors.ExternalServiceError`.
        """
        ...

    def discard(self, path: str, *, generation: int) -> None:
        """Delete that generation of an *upload*. One already gone is not an error."""
        ...

    def signed_read(self, path: str, *, filename: str, content_type: str) -> str:
        """Return a link that downloads corpus object ``path`` as an attachment for 300 s."""
        ...

    def signed_copy(self, path: str) -> str:
        """Return a 900 s GET link to corpus object ``path``, for production to copy.

        Signed only by a staging store (``ExternalServiceError`` elsewhere), over the
        corpus bucket alone, with no response overrides: production's guard
        (:func:`lemely.io.corpus_copy.check_copy_url`) accepts nothing else. The link is
        a credential: never log or store it.
        """
        ...

    def put_new(self, path: str, source: BinaryIO, *, size: int, content_type: str) -> ObjectStat:
        """Create *upload* ``path`` from ``size`` bytes of ``source``; never overwrites.

        An existing ``path`` raises ``ExternalServiceError`` and is left as it was; so
        does a retry whose first attempt landed, so the caller compares by
        :meth:`stat`. More than ``size`` bytes raises :class:`CorpusObjectTooLargeError`.
        """
        ...

    def list_objects(self, page_token: str | None = None) -> ObjectPage:
        """Read one page of at most :data:`CORPUS_LIST_PAGE` *corpus* objects, in name order.

        Pass the previous page's ``next_token`` for the next page.
        """
        ...


def require_object_key(path: str) -> str:
    """Return ``path`` if it is a plain relative key, else raise ``ValueError``.

    Segments of ASCII letters, digits, ``.``, ``_`` and ``-``, none starting with a
    dot, so no traversal, no absolute path, no separators a client could smuggle.
    """
    if len(path) > _MAX_OBJECT_KEY or _OBJECT_KEY.fullmatch(path) is None:
        raise ValueError(f"Unsafe corpus object key {path!r}.")
    return path


def corpus_buckets_refusal(
    corpus_bucket: str, uploads_bucket: str, other_buckets: tuple[str, ...]
) -> str | None:
    """Why these bucket names cannot be used together, else ``None``. Offline.

    The uploads bucket is emptied by a lifecycle rule and by ``discard``, so if it
    were also the corpus bucket, verified files would be deleted. The scans, avatar
    and evidence buckets have deleters of their own, so neither corpus bucket may be
    one of them. Compared trimmed and case-folded.
    """

    def fold(name: str) -> str:
        return name.strip().lower()

    corpus, uploads = fold(corpus_bucket), fold(uploads_bucket)
    if corpus != uploads and not {corpus, uploads} & {fold(n) for n in other_buckets}:
        return None
    return (
        "LEMELY_STORAGE__CORPUS_BUCKET and LEMELY_STORAGE__CORPUS_UPLOADS_BUCKET must name two "
        f"different buckets that nothing else uses (got {corpus_bucket!r} and {uploads_bucket!r})."
    )


def corpus_disposition(filename: str) -> str:
    """``Content-Disposition: attachment`` for a stored filename, safe in a header."""
    from lemely.io.evidence_files import attachment_disposition

    encodable = filename.encode("utf-8", "ignore").decode("utf-8")
    plain = "".join(c for c in encodable if c.isprintable() and c not in '/\\"')
    return attachment_disposition(plain.strip(" .") or "file")


def check_storage(settings: Settings, *, no_network: bool) -> tuple[bool, str]:
    """``lemely doctor``'s storage check: ``(passed, detail)``.

    ``local``: the root is writable. ``gcs``: application-default credentials
    resolve and — unless ``no_network`` — both buckets answer a metadata read.
    Both, because uploads and avatars live in separate buckets and a deploy
    that provisioned only one fails on whichever route touches the other.
    """
    if settings.storage.backend == "local":
        root = settings.paths.output_dir / "storage"
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return False, str(exc)
        return os.access(root, os.W_OK), str(root)
    try:
        import google.auth

        google.auth.default()
    except Exception as exc:  # any ADC failure surfaces as the detail
        return False, f"application-default credentials: {exc}"
    buckets = (settings.storage.bucket, settings.storage.avatar_bucket)
    if no_network:
        return True, f"gcs://{' + '.join(buckets)} (not probed: --no-network)"
    try:
        from google.cloud import storage

        client = storage.Client(project=settings.storage.gcs_project)
        for name in buckets:
            client.get_bucket(name)
    except Exception as exc:  # any bucket-probe failure surfaces as the detail
        return False, f"buckets {' + '.join(buckets)}: {exc}"
    return True, f"gcs://{' + '.join(buckets)}"


def check_tutor_evidence_storage(settings: Settings, *, no_network: bool) -> tuple[bool, str]:
    """``lemely doctor``'s tutor evidence check: ``(passed, detail)``.

    Separate from :func:`check_storage` because the evidence bucket is judged
    differently: ``local``: its directory under the storage root is writable.
    ``gcs``: the checks the backend runs before its first evidence operation
    (:mod:`lemely.io.storage_gcs`, SC-22). The placeholder name and an unset
    ``storage.gcs_project_number`` fail offline; unless ``no_network``, the
    bucket must then enforce public access prevention and uniform access and
    belong to that project. The result is the privacy-and-owner decision the
    upload route would get, not merely that the bucket answers, so a deploy
    whose bootstrap was never re-run shows here instead of as a 503 on upload.
    """
    bucket = settings.storage.tutor_evidence_bucket
    if settings.storage.backend == "local":
        directory = settings.paths.output_dir / "storage" / bucket
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return False, str(exc)
        return os.access(directory, os.W_OK), str(directory)

    from lemely.io.storage_gcs import GcsStorageBackend, placeholder_evidence_bucket_refusal

    placeholder = placeholder_evidence_bucket_refusal(bucket)
    if placeholder is not None:
        return False, placeholder
    number = settings.storage.gcs_project_number
    backend = GcsStorageBackend(
        project=settings.storage.gcs_project,
        tutor_evidence_bucket=bucket,
        project_number=number,
    )
    if number is None:
        return False, (
            f"gcs://{bucket}: LEMELY_STORAGE__GCS_PROJECT_NUMBER is not set, so every "
            "evidence upload is refused (the bucket cannot be shown to be this project's)"
        )
    if no_network:
        return True, f"gcs://{bucket} (privacy and owner not probed: --no-network)"
    try:
        backend.check_tutor_evidence_bucket()
    except Exception as exc:  # any probe failure (refusal, ADC, network) surfaces as the detail
        return False, f"gcs://{bucket}: {exc}"
    return True, f"gcs://{bucket} (private; owned by project {number})"


def corpus_other_buckets(config: StorageSettings) -> tuple[str, ...]:
    """The buckets neither corpus bucket may be: scans, avatars, tutor evidence."""
    return (config.bucket, config.avatar_bucket, config.tutor_evidence_bucket)


def build_corpus_store(settings: Settings) -> CorpusStore:
    """Construct the configured corpus backend without network access."""
    config = settings.storage
    other_buckets = corpus_other_buckets(config)
    if config.backend == "gcs":
        from lemely.io.storage_gcs import GcsCorpusStore

        return GcsCorpusStore(
            project=config.gcs_project,
            corpus_bucket=config.corpus_bucket,
            uploads_bucket=config.corpus_uploads_bucket,
            project_number=config.gcs_project_number,
            other_buckets=other_buckets,
            signs_copies=settings.environment == "staging",
        )
    from lemely.io.storage_local import LocalCorpusStore

    return LocalCorpusStore(
        settings.paths.output_dir / "storage",
        corpus_bucket=config.corpus_bucket,
        uploads_bucket=config.corpus_uploads_bucket,
        other_buckets=other_buckets,
    )


@lru_cache(maxsize=1)
def default_corpus_store() -> CorpusStore:
    """Return the corpus backend for callers outside the web layer."""
    from lemely.runtime.config import load_settings

    return build_corpus_store(load_settings())


def check_corpus_storage(settings: Settings, *, no_network: bool) -> tuple[bool, str]:
    """``lemely doctor``'s corpus check: ``(passed, detail)``, for both corpus buckets.

    ``local``: the two names are separate and their directories writable. ``gcs``: the
    checks the corpus store runs before its first operation on each bucket. Separate
    names, no placeholder and a project number are judged offline; unless
    ``no_network``, each bucket must then be private and belong to that project.
    """
    config = settings.storage
    corpus, uploads = config.corpus_bucket, config.corpus_uploads_bucket
    others = corpus_other_buckets(config)
    if config.backend == "local":
        refusal = corpus_buckets_refusal(corpus, uploads, others)
        if refusal is not None:
            return False, refusal
        directories = [settings.paths.output_dir / "storage" / name for name in (corpus, uploads)]
        try:
            for directory in directories:
                directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return False, str(exc)
        ok = all(os.access(directory, os.W_OK) for directory in directories)
        return ok, " + ".join(str(directory) for directory in directories)

    from lemely.io.storage_gcs import GcsCorpusStore

    store = GcsCorpusStore(
        project=config.gcs_project,
        corpus_bucket=corpus,
        uploads_bucket=uploads,
        project_number=config.gcs_project_number,
        other_buckets=others,
    )
    names = f"gcs://{corpus} + gcs://{uploads}"
    try:
        store.check_buckets(network=not no_network)
    except Exception as exc:  # any probe failure (refusal, ADC, network) surfaces as the detail
        return False, f"{names}: {exc}"
    if no_network:
        return True, f"{names} (privacy and owner not probed: --no-network)"
    return True, f"{names} (private; owned by project {config.gcs_project_number})"


__all__ = [
    "CORPUS_COPY_SECONDS",
    "CORPUS_SIGNED_READ_SECONDS",
    "CorpusArea",
    "CorpusObjectTooLargeError",
    "CorpusStore",
    "ObjectStat",
    "StorageBackend",
    "StorageObjectNotFoundError",
    "build_corpus_store",
    "check_corpus_storage",
    "check_storage",
    "check_tutor_evidence_storage",
    "corpus_buckets_refusal",
    "corpus_disposition",
    "corpus_other_buckets",
    "default_corpus_store",
    "require_object_key",
]
