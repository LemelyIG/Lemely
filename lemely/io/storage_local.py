"""Filesystem :class:`~lemely.io.storage.StorageBackend` for dev and compose (DS7).

Objects live under ``<root>/<bucket>/<object_path>``. This is the default
backend (``StorageSettings.backend == "local"``) so a fresh clone, ``make up``
and the hermetic test-suite need no cloud credentials. Production selects
:class:`~lemely.io.storage_gcs.GcsStorageBackend` instead.

The one rule that matters here is the same one the routers already apply to
client filenames: a key must never resolve outside the root. Keys are built
from server-generated UUIDs and ``safe_upload_name`` output, so an escape is
a bug — it raises rather than being silently rewritten.
"""

from __future__ import annotations

import base64
import hashlib
import os
import tempfile
from datetime import UTC, datetime
from typing import TYPE_CHECKING, BinaryIO

import google_crc32c

from lemely.io.storage import (
    CORPUS_LIST_PAGE,
    CORPUS_SIGNED_READ_SECONDS,
    CorpusArea,
    CorpusObjectTooLargeError,
    ListedObject,
    ObjectPage,
    ObjectStat,
    StorageObjectNotFoundError,
    StorageObjectTooLargeError,
    corpus_buckets_refusal,
    corpus_disposition,
    require_object_key,
)
from lemely.runtime.errors import ExternalServiceError

if TYPE_CHECKING:
    from pathlib import Path


class LocalFileStorageBackend:
    """Dict-of-files: one file per object under ``root``."""

    def __init__(self, root: Path) -> None:
        """Bind to ``root``; created lazily on first write."""
        self._root = root.resolve()

    def _path(self, bucket: str, object_path: str) -> Path:
        candidate = (self._root / bucket / object_path).resolve()
        if not candidate.is_relative_to(self._root / bucket):
            raise ValueError(f"Object key {object_path!r} escapes the storage root.")
        return candidate

    def upload(
        self,
        bucket: str,
        object_path: str,
        data: bytes,
        content_type: str | None,
    ) -> None:
        """Write ``data`` to ``<root>/<bucket>/<object_path>``; ``content_type`` is unused."""
        target = self._path(bucket, object_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def download(self, bucket: str, object_path: str, *, max_bytes: int | None = None) -> bytes:
        """Return the stored bytes, or raise :class:`StorageObjectNotFoundError`.

        With ``max_bytes``, reads at most ``max_bytes + 1`` bytes and raises
        :class:`StorageObjectTooLargeError` for a longer file.
        """
        target = self._path(bucket, object_path)
        try:
            with target.open("rb") as handle:
                data = handle.read() if max_bytes is None else handle.read(max_bytes + 1)
        except FileNotFoundError as exc:
            raise StorageObjectNotFoundError(f"No object at {bucket}/{object_path}") from exc
        if max_bytes is not None and len(data) > max_bytes:
            raise StorageObjectTooLargeError(
                f"Object {bucket}/{object_path} exceeds {max_bytes} bytes"
            )
        return data

    def create_signed_url(
        self,
        bucket: str,
        object_path: str,
        expires_in: int,
        *,
        disposition: str | None = None,
        content_type: str | None = None,
    ) -> str:
        """Return a ``data:`` URL carrying the object's bytes inline.

        A local directory has nothing to sign and no origin to serve from, so
        the honest options were to raise (dev and CI would then never render an
        avatar, and the feature would look broken everywhere but staging) or to
        hand the browser the bytes directly. This does the latter: a ``data:``
        URL renders in an ``<img>`` exactly like a signed one, with no extra
        route to maintain.

        ``expires_in`` is deliberately ignored — the URL *is* the content, so
        there is nothing to expire. That is acceptable only because this
        backend is dev, Compose and CI; the bytes never leave the machine that
        already has them on disk. The GCS backend is the one that signs.

        A ``data:`` URL has no headers, so ``disposition`` cannot travel as one.
        Its closest equivalent is the media type: with any ``disposition`` the
        URL is ``application/octet-stream``, which no browser renders inline, so
        an evidence file is downloaded here as it is from a signed GCS link.
        Without a disposition the media type is ``content_type`` when the caller
        gives one (the type the GCS backend signs in), else guessed from the key.

        The response is `settings.storage.avatar_max_bytes` at most, inflated
        about a third by base64, and it rides in the profile JSON — fine at
        dev scale, and another reason this backend is not a deployment target.
        """
        import base64
        import mimetypes

        data = self.download(bucket, object_path)
        if disposition is not None:
            media_type = "application/octet-stream"
        elif content_type is not None:
            media_type = content_type
        else:
            media_type = mimetypes.guess_type(object_path)[0] or "application/octet-stream"
        return f"data:{media_type};base64,{base64.b64encode(data).decode('ascii')}"

    def probe_bucket(self, bucket: str) -> None:
        """A local bucket is a directory that may not exist yet; there is nothing to prove."""

    def list_objects(self, bucket: str, prefix: str) -> list[str]:
        """Every object key in ``bucket`` that starts with ``prefix`` (the account purge)."""
        base = self._root / bucket
        if not base.is_dir():
            return []
        keys = (p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file())
        return sorted(k for k in keys if k.startswith(prefix))

    def delete(self, bucket: str, object_path: str) -> None:
        """Remove the file if present. Missing is not an error."""
        target = self._path(bucket, object_path)
        target.unlink(missing_ok=True)


_CHUNK = 64 * 1024


class LocalCorpusStore:
    """Filesystem :class:`~lemely.io.storage.CorpusStore` for dev, Compose and CI.

    One directory per bucket under ``root``. A file's generation is its
    modification time in nanoseconds; files are published whole and never
    rewritten, so it changes only when the object does.
    """

    def __init__(
        self,
        root: Path,
        *,
        corpus_bucket: str,
        uploads_bucket: str,
        other_buckets: tuple[str, ...] = (),
    ) -> None:
        """Bind to ``root``; nothing is created until the first write."""
        self._files = LocalFileStorageBackend(root)
        self._names: dict[CorpusArea, str] = {"corpus": corpus_bucket, "uploads": uploads_bucket}
        self._refusal = corpus_buckets_refusal(corpus_bucket, uploads_bucket, other_buckets)

    def _path(self, area: CorpusArea, path: str) -> Path:
        if self._refusal is not None:
            raise ExternalServiceError(self._refusal)
        return self._files._path(self._names[area], require_object_key(path))

    def _open(self, area: CorpusArea, path: str, generation: int) -> BinaryIO:
        """Open exactly ``generation``: checked on the open file, not on its name."""
        try:
            file = self._path(area, path).open("rb")
        except (FileNotFoundError, IsADirectoryError) as exc:
            raise StorageObjectNotFoundError(f"No object at {path}") from exc
        if os.fstat(file.fileno()).st_mtime_ns != generation:
            file.close()
            raise StorageObjectNotFoundError(f"No such generation of {path}")
        return file

    @staticmethod
    def _create(target: Path, source: BinaryIO, max_bytes: int | None) -> str | None:
        """Publish ``source`` at ``target`` whole, if nothing is there: its SHA-256, else ``None``.

        ``os.link`` fails when the name exists, so a partial or second write can never
        replace an object.
        """
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        written = 0
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".partial-") as partial:
            while chunk := source.read(_CHUNK):
                written += len(chunk)
                if max_bytes is not None and written > max_bytes:
                    raise CorpusObjectTooLargeError("The file is larger than allowed.")
                digest.update(chunk)
                partial.write(chunk)
            partial.flush()
            try:
                os.link(partial.name, target)
            except FileExistsError:
                return None
        return digest.hexdigest()

    def start_upload(self, path: str, *, size: int, content_type: str, origin: str | None) -> str:
        """Return the app's own upload route: a directory has no resumable sessions."""
        self._path("uploads", path)
        return f"/api/admin/reference/corpus_files/uploads/{path}/content"

    def write_upload(self, path: str, source: BinaryIO, *, max_bytes: int) -> None:
        """Create upload ``path`` from ``source``: what the browser's PUT does on GCS."""
        if self._create(self._path("uploads", path), source, max_bytes) is None:
            raise ExternalServiceError(f"Upload {path} already exists; keys must be unique.")

    def stat(self, path: str, *, area: CorpusArea = "uploads") -> ObjectStat | None:
        """Return the file's generation, size and CRC32C."""
        target = self._path(area, path)
        if not target.is_file():
            return None
        checksum = google_crc32c.Checksum()  # type: ignore[no-untyped-call]
        with target.open("rb") as file:
            info = os.fstat(file.fileno())
            while chunk := file.read(_CHUNK):
                checksum.update(chunk)  # type: ignore[no-untyped-call]
        raw = checksum.digest()  # type: ignore[no-untyped-call]
        crc32c = base64.b64encode(raw).decode("ascii")
        return ObjectStat(generation=info.st_mtime_ns, size=info.st_size, crc32c=crc32c)

    def download_to(
        self,
        path: str,
        dest: BinaryIO,
        *,
        generation: int,
        max_bytes: int,
        area: CorpusArea = "uploads",
    ) -> str:
        """Copy one generation into ``dest``, hashing and counting."""
        digest = hashlib.sha256()
        written = 0
        with self._open(area, path, generation) as file:
            while chunk := file.read(_CHUNK):
                written += len(chunk)
                if written > max_bytes:
                    raise CorpusObjectTooLargeError("The stored file is larger than allowed.")
                digest.update(chunk)
                dest.write(chunk)
        return digest.hexdigest()

    def promote(
        self, src: str, dest: str, *, generation: int, timeout: float | None = None
    ) -> bool:
        """Copy an upload into the corpus directory unless the name is taken.

        ``timeout`` is accepted and not needed: a local copy has no remote to wait on.
        """
        target = self._path("corpus", dest)
        with self._open("uploads", src, generation) as file:
            return self._create(target, file, None) is not None

    def discard(self, path: str, *, generation: int) -> None:
        """Remove that generation of an upload; anything else is left alone."""
        target = self._path("uploads", path)
        try:
            self._open("uploads", path, generation).close()
        except StorageObjectNotFoundError:
            return
        target.unlink(missing_ok=True)

    def signed_read(self, path: str, *, filename: str, content_type: str) -> str:
        """Return the bytes as an attachment ``data:`` URL (see the file backend)."""
        self._path("corpus", path)
        return self._files.create_signed_url(
            self._names["corpus"],
            path,
            CORPUS_SIGNED_READ_SECONDS,
            disposition=corpus_disposition(filename),
            content_type=content_type,
        )

    def signed_copy(self, path: str) -> str:
        """Refuse: a directory cannot sign a link production would accept."""
        self._path("corpus", path)
        raise ExternalServiceError("Copy links need the gcs backend.")

    def put_new(self, path: str, source: BinaryIO, *, size: int, content_type: str) -> ObjectStat:
        """Create upload ``path`` from at most ``size`` bytes; an existing one is kept."""
        target = self._path("uploads", path)
        if self._create(target, source, size) is None:
            raise ExternalServiceError(f"Upload {path} already exists; keys must be unique.")
        stat = self.stat(path)
        if stat is None or stat.size != size:
            target.unlink(missing_ok=True)
            raise CorpusObjectTooLargeError("The file is not the size declared.")
        return stat

    def list_objects(self, page_token: str | None = None) -> ObjectPage:
        """One page of the corpus directory; the token is the last name of the page before.

        A file's modification time stands in for its creation time: files are never rewritten.
        Unfinished writes (``.partial-*``) are not objects.
        """
        if self._refusal is not None:
            raise ExternalServiceError(self._refusal)
        base = self._files._path(self._names["corpus"], ".")
        names = sorted(
            key
            for p in (base.rglob("*") if base.is_dir() else ())
            if p.is_file()
            and not p.name.startswith(".")
            and (key := p.relative_to(base).as_posix()) > (page_token or "")
        )
        listed = []
        for key in names[:CORPUS_LIST_PAGE]:
            info = (base / key).stat()
            created = datetime.fromtimestamp(info.st_mtime_ns / 1e9, tz=UTC)
            listed.append(ListedObject(path=key, size=info.st_size, created=created))
        more = len(names) > CORPUS_LIST_PAGE
        return ObjectPage(objects=tuple(listed), next_token=listed[-1].path if more else None)


__all__ = ["LocalCorpusStore", "LocalFileStorageBackend"]
