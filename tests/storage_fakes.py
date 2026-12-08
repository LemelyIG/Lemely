"""Hermetic fake for StorageBackend tests (no network).

Shared by any test that needs a :class:`~lemely.io.storage.StorageBackend`
double, mirroring the role ``tests/auth_fakes.py`` plays for
:class:`~lemely.auth.gotrue.GoTrueBackend`.
"""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime
from typing import BinaryIO
from urllib.parse import quote

import google_crc32c

from lemely.io.storage import (
    CORPUS_COPY_SECONDS,
    CORPUS_LIST_PAGE,
    CORPUS_SIGNED_READ_SECONDS,
    CorpusArea,
    CorpusObjectTooLargeError,
    ListedObject,
    ObjectPage,
    ObjectStat,
    StorageObjectNotFoundError,
    StorageObjectTooLargeError,
    corpus_disposition,
    require_object_key,
)
from lemely.runtime.errors import ExternalServiceError

_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)


class FakeStorageBackend:
    """In-memory :class:`~lemely.io.storage.StorageBackend`: dict-backed store.

    ``upload`` is create-only, matching :class:`~lemely.io.storage_gcs.
    GcsStorageBackend`'s ``if_generation_match=0`` (spec §4.1: every key this
    codebase writes carries a server-generated UUID, so a write to an
    existing key is a bug, not a legitimate overwrite). An earlier version of
    this fake silently overwrote any key, which is why a real create-only
    violation in ``upload_scheme``'s re-upload path (task-8 review) reached
    production without a single test catching it — nothing in this suite
    could fail the way the real backend does. Callers that need to replace an
    object's bytes must ``delete`` the old key first, exactly as the real
    backend requires.
    """

    def __init__(self) -> None:
        self._objects: dict[tuple[str, str], bytes] = {}

    def upload(
        self,
        bucket: str,
        object_path: str,
        data: bytes,
        content_type: str | None,
    ) -> None:
        if (bucket, object_path) in self._objects:
            raise ExternalServiceError(
                f"Object {bucket}/{object_path} already exists; keys must be unique."
            )
        self._objects[(bucket, object_path)] = data

    def download(self, bucket: str, object_path: str, *, max_bytes: int | None = None) -> bytes:
        try:
            data = self._objects[(bucket, object_path)]
        except KeyError as exc:
            raise StorageObjectNotFoundError(f"No object at {bucket}/{object_path}") from exc
        if max_bytes is not None and len(data) > max_bytes:
            raise StorageObjectTooLargeError(
                f"Object {bucket}/{object_path} exceeds {max_bytes} bytes"
            )
        return data

    def delete(self, bucket: str, object_path: str) -> None:
        """Idempotent, matching the Protocol: a missing object is not an error.

        The merge with #220 briefly carried two definitions of this method with
        opposite contracts — its seam raised on a missing object, this one does
        not — and Python silently kept the second. This one matches the
        Protocol both real backends implement.
        """
        self._objects.pop((bucket, object_path), None)

    def create_signed_url(
        self,
        bucket: str,
        object_path: str,
        expires_in: int,
        *,
        disposition: str | None = None,
        content_type: str | None = None,
    ) -> str:
        """Return a deterministic stand-in URL.

        Deliberately does not check that the object exists: real GCS will sign
        a URL for a key that was never written (the 404 arrives when someone
        follows it), and a fake that raised here would let a test pass that
        production would fail. A ``disposition`` travels as a percent-encoded
        ``disposition`` query parameter (GCS signs it as
        ``response-content-disposition``), so a test can read back what a real
        URL would make the response carry; a ``content_type`` likewise travels
        as ``content_type`` (GCS: ``response-content-type``).
        """
        url = f"fake://{bucket}/{object_path}?expires_in={expires_in}"
        if disposition is not None:
            url += f"&disposition={quote(disposition, safe='')}"
        if content_type is not None:
            url += f"&content_type={quote(content_type, safe='')}"
        return url


class FakeCorpusStore:
    """In-memory :class:`~lemely.io.storage.CorpusStore` with GCS's create-only rules.

    ``replace_upload`` is what a test uses to swap an upload under its key, which a
    real client cannot do through a create-only session.
    """

    def __init__(self, *, corpus_bucket: str = "fake-corpus-staging") -> None:
        self.objects: dict[tuple[CorpusArea, str], tuple[int, bytes]] = {}
        self.sessions: list[dict[str, object]] = []
        self.corpus_bucket = corpus_bucket
        self.copy_links: list[str] = []
        #: Creation time per corpus path for :meth:`list_objects` (default: long ago).
        self.created: dict[str, datetime] = {}
        self.list_calls = 0
        self._generation = 1000

    def _put(self, area: CorpusArea, path: str, data: bytes) -> None:
        self._generation += 1
        self.objects[(area, path)] = (self._generation, data)

    def _get(self, area: CorpusArea, path: str, generation: int) -> bytes:
        found = self.objects.get((area, require_object_key(path)))
        if found is None or found[0] != generation:
            raise StorageObjectNotFoundError(f"No such generation of {path}")
        return found[1]

    def start_upload(self, path: str, *, size: int, content_type: str, origin: str | None) -> str:
        key = require_object_key(path)
        self.sessions.append(
            {"path": key, "size": size, "content_type": content_type, "origin": origin}
        )
        return f"https://storage.googleapis.com/upload/fake?upload_id={key}"

    def write_upload(self, path: str, source: BinaryIO, *, max_bytes: int) -> None:
        if ("uploads", require_object_key(path)) in self.objects:
            raise ExternalServiceError(f"Upload {path} already exists; keys must be unique.")
        data = source.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise CorpusObjectTooLargeError("The file is larger than allowed.")
        self._put("uploads", path, data)

    def replace_upload(self, path: str, data: bytes) -> None:
        self._put("uploads", require_object_key(path), data)

    def stat(self, path: str, *, area: CorpusArea = "uploads") -> ObjectStat | None:
        found = self.objects.get((area, require_object_key(path)))
        if found is None:
            return None
        digest = google_crc32c.value(found[1]).to_bytes(4, "big")
        return ObjectStat(
            generation=found[0], size=len(found[1]), crc32c=base64.b64encode(digest).decode("ascii")
        )

    def download_to(
        self,
        path: str,
        dest: BinaryIO,
        *,
        generation: int,
        max_bytes: int,
        area: CorpusArea = "uploads",
    ) -> str:
        data = self._get(area, path, generation)
        if len(data) > max_bytes:
            raise CorpusObjectTooLargeError("The stored file is larger than allowed.")
        dest.write(data)
        return hashlib.sha256(data).hexdigest()

    def promote(
        self, src: str, dest: str, *, generation: int, timeout: float | None = None
    ) -> bool:
        require_object_key(dest)
        data = self._get("uploads", src, generation)
        if ("corpus", dest) in self.objects:
            return False
        self._put("corpus", dest, data)
        return True

    def discard(self, path: str, *, generation: int) -> None:
        found = self.objects.get(("uploads", require_object_key(path)))
        if found is not None and found[0] == generation:
            del self.objects[("uploads", path)]

    def signed_read(self, path: str, *, filename: str, content_type: str) -> str:
        key = require_object_key(path)
        return (
            f"fake://corpus/{key}?expires_in={CORPUS_SIGNED_READ_SECONDS}"
            f"&disposition={quote(corpus_disposition(filename), safe='')}"
            f"&content_type={quote(content_type, safe='')}"
        )

    def signed_copy(self, path: str) -> str:
        """A link shaped exactly like a V4 one, so ``check_copy_url`` accepts it."""
        key = require_object_key(path)
        signature = hashlib.sha256(key.encode()).hexdigest() * 8
        credential = (
            "fake%40fake.iam.gserviceaccount.com%2F20261203%2Fauto%2Fstorage%2Fgoog4_request"
        )
        url = (
            f"https://storage.googleapis.com/{self.corpus_bucket}/{key}"
            f"?X-Goog-Algorithm=GOOG4-RSA-SHA256&X-Goog-Credential={credential}"
            f"&X-Goog-Date=20261203T000000Z&X-Goog-Expires={CORPUS_COPY_SECONDS}"
            f"&X-Goog-SignedHeaders=host&X-Goog-Signature={signature}"
        )
        self.copy_links.append(url)
        return url

    def put_new(self, path: str, source: BinaryIO, *, size: int, content_type: str) -> ObjectStat:
        key = require_object_key(path)
        if ("uploads", key) in self.objects:
            raise ExternalServiceError(f"Upload {path} already exists; keys must be unique.")
        data = source.read(size + 1)
        if len(data) != size:
            raise CorpusObjectTooLargeError("The file is not the size declared.")
        self._put("uploads", key, data)
        stat = self.stat(key)
        assert stat is not None
        return stat

    def list_objects(self, page_token: str | None = None) -> ObjectPage:
        """Name-ordered pages of :data:`CORPUS_LIST_PAGE`; ``created`` from :attr:`created`."""
        names = sorted(
            path for area, path in self.objects if area == "corpus" and path > (page_token or "")
        )
        page = names[:CORPUS_LIST_PAGE]
        listed = tuple(
            ListedObject(
                path=n,
                size=len(self.objects[("corpus", n)][1]),
                created=self.created.get(n, _EPOCH),
            )
            for n in page
        )
        more = len(names) > CORPUS_LIST_PAGE
        self.list_calls += 1
        return ObjectPage(objects=listed, next_token=page[-1] if more else None)


__all__ = ["FakeCorpusStore", "FakeStorageBackend", "StorageObjectNotFoundError"]
