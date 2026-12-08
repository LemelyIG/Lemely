"""Google Cloud Storage :class:`~lemely.io.storage.StorageBackend` (DS12).

The official SDK rather than a thin httpx client — chosen for library-managed
retries and checksums. The client is built lazily on first use, never at
construction or import, so a misconfigured deploy fails on its first upload
with a readable ``ExternalServiceError`` instead of at startup with a
traceback, and the health route never touches it.

Uploads are **create-only**: ``if_generation_match=0`` refuses to overwrite an
existing key and, as a side effect, switches on the SDK's conditional retry
policy. Every key this codebase writes carries a server-generated UUID, so a
precondition failure is a bug and is surfaced as one.

**The tutor evidence bucket (SC-22).** Tutors' identity and qualification
documents go to their own bucket. GCS bucket names are one global namespace, so
a bucket name is only safe if this project created it. Two checks follow from
that. The settings default ``lemely-tutor-evidence`` is a name no Lemely
project owns, so every operation on it is refused at once, without a read
(:class:`ExternalServiceError` naming ``LEMELY_STORAGE__TUTOR_EVIDENCE_BUCKET``).
The refusal is at first use and never at construction, because the backend is
built at app startup and serves the uploads and avatars buckets as well. For
any other evidence bucket, before the first operation on it the backend reads
that bucket's settings and refuses one that does not enforce public access
prevention and uniform bucket-level access, or that belongs to any project but
``storage.gcs_project_number`` (:class:`ExternalServiceError`, which the
evidence routes already turn into "storage unavailable"), so no document is
written to or read from a bucket that has not been shown to be private and
ours. The owner matters because the first two settings are the bucket owner's
to set: a stranger who registers this environment's name first can enforce
both and grant our runtime account access, and only the owning project number
tells that bucket from ours. With no project number configured, ownership
cannot be shown, so the evidence bucket is refused before any read. That second
check needs the network, so it runs on first use and not in the constructor,
which stays offline; it touches only the evidence bucket, so uploads and
avatars behave exactly as before. A passed check is remembered for the life of
the backend; a failed one is not, so the next request retries it once the
operator has fixed the bucket or the setting. ``lemely doctor`` runs the same
check on demand through :meth:`GcsStorageBackend.check_tutor_evidence_bucket`.

**The two corpus buckets** (:class:`GcsCorpusStore`) get the same check, for the
same reasons, each at its own first use.
"""

from __future__ import annotations

import hashlib
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, BinaryIO

import google.auth
import google.auth.transport.requests
import requests
from google.api_core.exceptions import (
    Forbidden,
    GoogleAPICallError,
    GoogleAPIError,
    NotFound,
    PreconditionFailed,
)
from google.api_core.retry import if_transient_error
from google.auth.exceptions import DefaultCredentialsError, GoogleAuthError
from google.cloud import storage
from google.cloud.storage.constants import PUBLIC_ACCESS_PREVENTION_ENFORCED
from google.cloud.storage.exceptions import DataCorruption
from google.cloud.storage.retry import DEFAULT_RETRY_IF_GENERATION_SPECIFIED
from urllib3.exceptions import HTTPError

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
    corpus_buckets_refusal,
    corpus_disposition,
    require_object_key,
)
from lemely.runtime.config import (
    DEFAULT_CORPUS_BUCKET,
    DEFAULT_CORPUS_UPLOADS_BUCKET,
    DEFAULT_TUTOR_EVIDENCE_BUCKET,
)
from lemely.runtime.errors import ExternalServiceError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_TRANSFER_TIMEOUT_SECONDS = 30.0
# The rewrite reference asks for at least 30 s; one call may copy the whole object.
_REWRITE_TIMEOUT_SECONDS = 60.0
# A 100 MiB copy within one region takes one call; this only bounds a server that
# never says done.
_MAX_REWRITE_CALLS = 100
#: A budgeted promote's own retry of a transient failure: first pause, doubling to the cap.
_RETRY_FIRST_PAUSE_SECONDS = 0.25
_RETRY_MAX_PAUSE_SECONDS = 4.0


def _left(stop: float | None, cap: float) -> float:
    """The timeout for a call: ``cap``, or less when ``stop`` is near; none past it."""
    if stop is None:
        return cap
    left = stop - time.monotonic()
    if left <= 0:
        raise ExternalServiceError("Corpus promote did not finish.")
    return min(cap, left)


def placeholder_evidence_bucket_refusal(bucket: str) -> str | None:
    """Why ``bucket`` must not hold tutor evidence, if it is the settings default; else ``None``.

    Compared trimmed and case-folded, so no spelling of the default slips through. Offline: the
    backend raises it at the evidence bucket's first use, and ``lemely doctor`` reports it.
    """
    return _EVIDENCE_CHECK.placeholder_refusal(bucket)


@dataclass(frozen=True)
class _PrivateBucket:
    """A bucket that must be shown to be private and ours before first use: how to name it.

    ``label`` is the bucket in messages, ``variable`` the setting (and, after
    ``LEMELY_STORAGE__``, the GitHub override ``GCS_<variable>``), ``defaults`` the
    placeholder names no Lemely project owns, ``contents`` and ``suffix`` what would leak
    and what deploy.yml names the bucket instead.
    """

    label: str
    variable: str
    defaults: tuple[str, ...]
    contents: str
    suffix: str

    def placeholder_refusal(self, bucket: str) -> str | None:
        """Why ``bucket`` is a placeholder default, else ``None``. Offline."""
        name = bucket.strip().lower()
        if name not in self.defaults:
            return None
        return (
            f"LEMELY_STORAGE__{self.variable} is the placeholder default "
            f"{name!r}. GCS bucket names are global and no "
            f"Lemely project owns that one, so {self.contents} would go to whoever "
            "creates it. Set it to this environment's private bucket: deploy.yml "
            f"sets <project-id>-{self.suffix}-<env>, which scripts/gcp-bootstrap.sh "
            "creates."
        )

    def offline_refusal(self, bucket: str, project_number: int | None) -> str | None:
        """Why ``bucket`` is refused before any read (placeholder, no number), else ``None``."""
        placeholder = self.placeholder_refusal(bucket)
        if placeholder is not None:
            return placeholder
        if project_number is None:
            return (
                f"Refusing to use the {self.label} {bucket}: "
                "LEMELY_STORAGE__GCS_PROJECT_NUMBER is not set, so the bucket cannot be "
                "shown to belong to this project. Set it to this project's number "
                "(`gcloud projects describe <project-id> --format='value(projectNumber)'`); "
                "deploy.yml derives it from GCP_WORKLOAD_IDENTITY_PROVIDER."
            )
        return None

    def require(
        self,
        client: Callable[[], Any],
        bucket: str,
        project_number: int | None,
        *,
        timeout: float = _TRANSFER_TIMEOUT_SECONDS,
    ) -> None:
        """Raise :class:`ExternalServiceError` unless ``bucket`` is private and ours.

        Refuses at once, without a read, when the bucket is a placeholder default or no
        project number is configured. Otherwise reads the bucket's settings
        (``storage.buckets.get``, which ``scripts/gcp-bootstrap.sh`` grants the runtime
        account on this bucket through ``roles/storage.legacyBucketReader``) and requires
        public access prevention ``enforced``, uniform bucket-level access on, and the owning
        project number equal to the configured one.
        """
        offline = self.offline_refusal(bucket, project_number)
        if offline is not None:
            raise ExternalServiceError(offline)
        try:
            metadata = client().get_bucket(bucket, timeout=timeout)
        except NotFound as exc:
            raise ExternalServiceError(
                f"The {self.label} {bucket} does not exist. "
                "Run scripts/gcp-bootstrap.sh, which creates it private."
            ) from exc
        except GoogleAPICallError as exc:
            raise ExternalServiceError(
                f"Cannot read the settings of the {self.label} {bucket} ({exc}). "
                "The runtime service account needs storage.buckets.get on it; "
                "scripts/gcp-bootstrap.sh grants roles/storage.legacyBucketReader there."
            ) from exc
        iam = metadata.iam_configuration
        prevention = iam.public_access_prevention
        uniform = iam.uniform_bucket_level_access_enabled
        if prevention != PUBLIC_ACCESS_PREVENTION_ENFORCED or uniform is not True:
            raise ExternalServiceError(
                f"Refusing to use the {self.label} {bucket}: public access "
                f"prevention is {prevention!r} and uniform bucket-level access is "
                f"{'on' if uniform else 'off'}; both must be enforced. Run "
                f"`gcloud storage buckets update gs://{bucket} "
                "--uniform-bucket-level-access --public-access-prevention`, or "
                "scripts/gcp-bootstrap.sh."
            )
        owner = metadata.project_number
        if owner != project_number:
            found = (
                "reports no owning project number"
                if owner is None
                else f"belongs to project number {owner}"
            )
            raise ExternalServiceError(
                f"Refusing to use the {self.label} {bucket}: it {found}, not this "
                f"project's {project_number} (LEMELY_STORAGE__GCS_PROJECT_NUMBER). "
                "Bucket names are global, so another project may have registered this name "
                "first. Do not use it: create a private bucket under another name in this "
                f"project and point GCS_{self.variable} at it (docs/deployment.md §5.10)."
            )


_EVIDENCE_CHECK = _PrivateBucket(
    label="tutor evidence bucket",
    variable="TUTOR_EVIDENCE_BUCKET",
    defaults=(DEFAULT_TUTOR_EVIDENCE_BUCKET,),
    contents="tutors' documents",
    suffix="tutor-evidence",
)
_CORPUS_DEFAULTS = (DEFAULT_CORPUS_BUCKET, DEFAULT_CORPUS_UPLOADS_BUCKET)
_CORPUS_CHECKS: dict[CorpusArea, _PrivateBucket] = {
    "corpus": _PrivateBucket(
        label="corpus bucket",
        variable="CORPUS_BUCKET",
        defaults=_CORPUS_DEFAULTS,
        contents="exam files",
        suffix="corpus",
    ),
    "uploads": _PrivateBucket(
        label="corpus uploads bucket",
        variable="CORPUS_UPLOADS_BUCKET",
        defaults=_CORPUS_DEFAULTS,
        contents="exam files",
        suffix="corpus-uploads",
    ),
}


# The scope IAM signBlob demands. `storage.Client.SCOPE` is the three
# `devstorage.*` scopes and nothing else, so the credential the client holds
# refreshes to a token that `iamcredentials.googleapis.com` refuses with
# ACCESS_TOKEN_SCOPE_INSUFFICIENT — see `_signing_token`.
_IAM_SIGN_SCOPE = "https://www.googleapis.com/auth/cloud-platform"


class GcsStorageBackend:
    """Real :class:`StorageBackend` over ``google.cloud.storage``."""

    def __init__(
        self,
        *,
        project: str | None = None,
        tutor_evidence_bucket: str | None = None,
        project_number: int | None = None,
        _client: Any = None,
    ) -> None:
        """Optionally inject a client (tests); otherwise one is built on first use.

        ``project`` is ``settings.storage.gcs_project``: Application Default
        Credentials usually carry or infer a project on their own, so this is
        only needed when that inference is wrong or absent (a user-account
        credential with no associated quota project).

        ``tutor_evidence_bucket`` is ``settings.storage.tutor_evidence_bucket``:
        the bucket that must be shown to be private and ours before first use
        (module docstring). The settings default is accepted here and refused
        at its first use, like an unset ``project_number``. ``None`` names no
        evidence bucket and checks nothing.

        ``project_number`` is ``settings.storage.gcs_project_number``, the
        project that must own the evidence bucket. ``None`` is accepted here, so
        scans and avatars keep working, and refuses the evidence bucket at its
        first use.

        Construction never raises: ``get_storage_backend`` and ``get_sweeper``
        build this backend at startup, so a refusal here would stop the whole
        app, scan uploads, avatars and the purge job included.
        """
        self._raw_client: Any = _client
        self._project = project
        self._evidence_bucket = tutor_evidence_bucket
        self._project_number = project_number
        self._evidence_bucket_private = False

    def check_tutor_evidence_bucket(self) -> None:
        """Run the evidence bucket's first-use check now (``lemely doctor``).

        Raises exactly what the first evidence operation would, and a pass is
        remembered the same way. With no evidence bucket configured there is
        nothing to check.
        """
        if self._evidence_bucket is not None:
            self._require_private_evidence_bucket(self._evidence_bucket)

    def _require_private_evidence_bucket(self, bucket: str) -> None:
        """Refuse an operation on the evidence bucket until it is shown to be private and ours.

        The rules are :meth:`_PrivateBucket.require`'s. Any other bucket returns at
        once. See the module docstring for why this runs on first use and why
        only a pass is remembered.
        """
        if bucket != self._evidence_bucket or self._evidence_bucket_private:
            return
        _EVIDENCE_CHECK.require(self._client, bucket, self._project_number)
        self._evidence_bucket_private = True

    def _client(self) -> Any:
        if self._raw_client is None:
            try:
                self._raw_client = storage.Client(project=self._project)
            except DefaultCredentialsError as exc:
                raise ExternalServiceError(
                    "Google Cloud Storage needs application-default credentials: "
                    "on Cloud Run attach a runtime service account; locally run "
                    "`gcloud auth application-default login` or set "
                    "LEMELY_STORAGE__BACKEND=local."
                ) from exc
        return self._raw_client

    def _blob(self, bucket: str, object_path: str) -> Any:
        return self._client().bucket(bucket).blob(object_path)

    def upload(
        self,
        bucket: str,
        object_path: str,
        data: bytes,
        content_type: str | None,
    ) -> None:
        """Create ``object_path`` in ``bucket``. An existing key is an error."""
        self._require_private_evidence_bucket(bucket)
        try:
            self._blob(bucket, object_path).upload_from_string(
                data,
                content_type=content_type or "application/octet-stream",
                if_generation_match=0,
                retry=DEFAULT_RETRY_IF_GENERATION_SPECIFIED,
                timeout=_TRANSFER_TIMEOUT_SECONDS,
            )
        except PreconditionFailed as exc:
            raise ExternalServiceError(
                f"Object {bucket}/{object_path} already exists; keys must be unique."
            ) from exc
        except GoogleAPICallError as exc:
            raise ExternalServiceError(f"Storage upload failed: {exc}") from exc

    def download(self, bucket: str, object_path: str, *, max_bytes: int | None = None) -> bytes:
        """Return the bytes at ``object_path``; missing → :class:`StorageObjectNotFoundError`.

        With ``max_bytes`` the read is a range request for the first ``max_bytes + 1``
        bytes (``end`` is inclusive), and a longer object raises
        :class:`StorageObjectTooLargeError`.
        """
        self._require_private_evidence_bucket(bucket)
        bounds: dict[str, int] = {} if max_bytes is None else {"start": 0, "end": max_bytes}
        try:
            data: bytes = self._blob(bucket, object_path).download_as_bytes(
                timeout=_TRANSFER_TIMEOUT_SECONDS, **bounds
            )
        except NotFound as exc:
            raise StorageObjectNotFoundError(f"No object at {bucket}/{object_path}: {exc}") from exc
        except GoogleAPICallError as exc:
            raise ExternalServiceError(f"Storage download failed: {exc}") from exc
        if max_bytes is not None and len(data) > max_bytes:
            raise StorageObjectTooLargeError(
                f"Object {bucket}/{object_path} exceeds {max_bytes} bytes"
            )
        return data

    def delete(self, bucket: str, object_path: str) -> None:
        """Delete ``object_path``; a missing object is not an error."""
        self._require_private_evidence_bucket(bucket)
        try:
            self._blob(bucket, object_path).delete()
        except NotFound:
            return
        except GoogleAPICallError as exc:
            raise ExternalServiceError(f"Storage delete failed: {exc}") from exc

    def probe_bucket(self, bucket: str) -> None:
        """Prove ``bucket`` answers with these credentials, using object permissions only.

        Lists at most one object (``storage.objects.list``, which ``roles/storage.objectAdmin``
        grants). It does **not** read the bucket's metadata (``storage.buckets.get``), which the
        runtime account holds only on the evidence bucket. The evidence bucket still gets its
        privacy and ownership check first, exactly as a delete or a listing would.
        """
        self._require_private_evidence_bucket(bucket)
        try:
            next(iter(self._client().list_blobs(bucket, max_results=1)), None)
        except GoogleAPICallError as exc:
            raise ExternalServiceError(f"Storage probe failed on {bucket}: {exc}") from exc

    def list_objects(self, bucket: str, prefix: str) -> list[str]:
        """Every object key in ``bucket`` that starts with ``prefix`` (the account purge)."""
        self._require_private_evidence_bucket(bucket)
        try:
            return sorted(blob.name for blob in self._client().list_blobs(bucket, prefix=prefix))
        except GoogleAPICallError as exc:
            raise ExternalServiceError(f"Storage list failed: {exc}") from exc

    def _signing_token(self) -> str:
        """Mint an access token that IAM signBlob will actually accept.

        Not the storage client's own token. ``storage.Client.SCOPE`` is the
        three ``devstorage.*`` scopes, and a workload-identity credential
        narrows its metadata token to exactly the scopes it was asked for — so
        the token the client holds is storage-only. Handing that to
        ``iamcredentials.googleapis.com`` fails, and the failure is not a
        permission problem anyone can fix in IAM::

            Error calling the IAM signBytes API: 403 "Request had insufficient
            authentication scopes." reason: ACCESS_TOKEN_SCOPE_INSUFFICIENT,
            method: google.iam.credentials.v1.IAMCredentials.SignBlob

        :func:`~lemely.web.routers.me._avatar_url_for` swallows that by design
        ("never fail the profile read"), so the whole visible effect was every
        profile rendering its initials: a user could upload a picture, get a
        200, and never see it anywhere. Fixed by asking ADC for a second,
        ``cloud-platform``-scoped credential and signing with that.

        Separate from the ``roles/iam.serviceAccountTokenCreator`` binding
        ``scripts/gcp-bootstrap.sh`` grants, which is also required and was
        already in place — a token with the wrong scope is refused before any
        IAM policy is consulted.
        """
        # `Any` for the same reason the client itself is: google-auth returns a
        # union of credential classes whose `refresh`/`token` are untyped, and
        # this module already treats SDK objects as opaque.
        signing_credentials: Any
        try:
            signing_credentials, _ = google.auth.default(scopes=[_IAM_SIGN_SCOPE])
        except DefaultCredentialsError as exc:
            raise ExternalServiceError(
                "Cannot create a signed URL: no Application Default Credentials "
                "are available to mint an IAM signing token. On Cloud Run attach "
                "a runtime service account; locally run `gcloud auth "
                "application-default login` or set LEMELY_STORAGE__BACKEND=local."
            ) from exc
        signing_credentials.refresh(google.auth.transport.requests.Request())
        token: str = signing_credentials.token
        return token

    def create_signed_url(
        self,
        bucket: str,
        object_path: str,
        expires_in: int,
        *,
        disposition: str | None = None,
        content_type: str | None = None,
    ) -> str:
        """Create a V4 signed URL for ``{bucket}/{object_path}``.

        ``disposition`` becomes the signed ``response-content-disposition``
        query parameter, so GCS answers with that ``Content-Disposition``
        header and the value cannot be edited without breaking the signature
        (evidence downloads use ``attachment``, SC-22). ``content_type``
        becomes the signed ``response-content-type`` parameter the same way,
        so the response carries the caller's type (an evidence file's sniffed
        type from its database row, T10 review R8) rather than whatever the
        object's stored metadata says. ``None`` for either adds nothing, so
        avatar URLs are unchanged.

        A service-account JSON key credential exposes a ``signer`` and can sign
        entirely locally; ``google-cloud-storage`` uses it automatically. A
        workload-identity credential (Cloud Run/GCE/GKE) has no ``signer`` at
        all, so passing ``service_account_email``/``access_token`` explicitly
        makes the library sign through the IAM ``signBlob`` API instead — the
        documented workaround for that credential shape. The token comes from
        :meth:`_signing_token`, **not** from this client's own credential,
        which carries only the ``devstorage.*`` scopes and is refused; that
        method's docstring has the whole story.

        ``hasattr(credentials, "signer")`` is the discriminator, and the choice
        matters: ``getattr(credentials, "private_key", None)`` is not a valid
        test, because no google-auth credential exposes a public
        ``private_key`` (``service_account.Credentials`` keeps it behind
        ``signer``). That check was always falsy, so an earlier version always
        took the signBlob branch even for a JSON key that could have signed
        offline.

        Plain user credentials (``gcloud auth application-default login``) have
        neither, and cannot sign at all — raised here by name rather than left
        to fail later with an ``AttributeError`` on ``service_account_email``.

        Ported from the implementation #220 added; on Cloud Run the runtime
        service account additionally needs ``roles/iam.serviceAccountTokenCreator``
        for the signBlob call to succeed.
        """
        from datetime import timedelta

        self._require_private_evidence_bucket(bucket)
        client = self._client()
        credentials = getattr(client, "_credentials", None)
        try:
            blob = client.bucket(bucket).blob(object_path)
            sign_kwargs: dict[str, Any] = {}
            if disposition is not None:
                sign_kwargs["response_disposition"] = disposition
            if content_type is not None:
                sign_kwargs["response_type"] = content_type
            if credentials is not None and not hasattr(credentials, "signer"):
                if not hasattr(credentials, "service_account_email"):
                    raise ExternalServiceError(
                        "Cannot create a signed URL: the configured Application "
                        "Default Credentials are user credentials (e.g. from "
                        "`gcloud auth application-default login`), which can "
                        "neither sign locally nor use IAM signBlob. Configure a "
                        "service-account JSON key or an attached service account."
                    )
                # Refresh the client's own credential purely to learn *who* is
                # signing: `compute_engine.Credentials.service_account_email` is
                # documented as "not guaranteed to be set until refresh has been
                # called". Its *token* is deliberately not reused — see
                # `_signing_token`.
                credentials.refresh(google.auth.transport.requests.Request())
                sign_kwargs["service_account_email"] = credentials.service_account_email
                sign_kwargs["access_token"] = self._signing_token()
            signed: str = blob.generate_signed_url(
                version="v4",
                expiration=timedelta(seconds=expires_in),
                method="GET",
                **sign_kwargs,
            )
        except GoogleAPICallError as exc:
            raise ExternalServiceError(f"GCS sign failed: {exc}") from exc
        return signed


class _BoundedHash:
    """A file that hashes what it passes on, and stops before passing on too much."""

    def __init__(self, dest: BinaryIO, max_bytes: int) -> None:
        self._dest = dest
        self._left = max_bytes
        self.sha256 = hashlib.sha256()

    def write(self, chunk: bytes) -> int:
        self._left -= len(chunk)
        if self._left < 0:
            raise CorpusObjectTooLargeError("The stored file is larger than allowed.")
        self.sha256.update(chunk)
        self._dest.write(chunk)
        return len(chunk)


@contextmanager
def _corpus_errors(action: str) -> Iterator[None]:
    """Turn whatever the SDK raises into the store's two errors."""
    try:
        yield
    except NotFound as exc:
        raise StorageObjectNotFoundError(f"Corpus {action}: no such object generation.") from exc
    except (
        GoogleAPIError,
        GoogleAuthError,
        DataCorruption,
        requests.RequestException,
        HTTPError,  # a raw download streams through urllib3
        ConnectionError,
        TimeoutError,
    ) as exc:
        raise ExternalServiceError(f"Corpus {action} failed: {exc}") from exc


class GcsCorpusStore:
    """Real :class:`~lemely.io.storage.CorpusStore` over ``google.cloud.storage``.

    What the runtime account may do is the second guard: on the corpus bucket it
    holds ``objectCreator`` + ``objectViewer`` + ``legacyBucketReader``, so GCS
    refuses it a delete or an overwrite whatever this class does. Construction is
    offline and never raises, like :class:`GcsStorageBackend`'s; refusals come at
    the first operation.
    """

    def __init__(
        self,
        *,
        corpus_bucket: str,
        uploads_bucket: str,
        project_number: int | None,
        project: str | None = None,
        other_buckets: tuple[str, ...] = (),
        signs_copies: bool = False,
        _client: Any = None,
    ) -> None:
        """Bind to the two buckets; ``other_buckets`` are the ones neither may be.

        ``signs_copies`` is true only in staging: elsewhere ``signed_copy`` refuses.
        """
        # The plain backend owns client construction and V4 signing.
        self._gcs = GcsStorageBackend(project=project, _client=_client)
        self.signs_copies = signs_copies
        self._names: dict[CorpusArea, str] = {"corpus": corpus_bucket, "uploads": uploads_bucket}
        self._project_number = project_number
        self._other_buckets = other_buckets
        self._checked: set[CorpusArea] = set()

    def check_buckets(self, *, network: bool = True) -> None:
        """Run both buckets' first-use checks now (``lemely doctor``).

        Raises what the first operation on each bucket would. ``network=False`` runs only
        the offline part: separate names, no placeholder, a project number.
        """
        self._refuse_shared()
        for area, check in _CORPUS_CHECKS.items():
            offline = check.offline_refusal(self._names[area], self._project_number)
            if offline is not None:
                raise ExternalServiceError(offline)
        if network:
            for area in _CORPUS_CHECKS:
                self._bucket(area)

    def _refuse_shared(self) -> None:
        refusal = corpus_buckets_refusal(
            self._names["corpus"], self._names["uploads"], self._other_buckets
        )
        if refusal is not None:
            raise ExternalServiceError(refusal)

    def _bucket(self, area: CorpusArea, *, stop: float | None = None) -> Any:
        """The bucket, once it has been shown to be private, ours and separate.

        With ``stop`` (``time.monotonic()``), a first-use check gets only what is left.
        """
        name = self._names[area]
        if area not in self._checked:
            self._refuse_shared()
            timeout = _left(stop, _TRANSFER_TIMEOUT_SECONDS)
            with _corpus_errors("bucket check"):
                _CORPUS_CHECKS[area].require(
                    self._gcs._client, name, self._project_number, timeout=timeout
                )
            self._checked.add(area)
        return self._gcs._client().bucket(name)

    def start_upload(self, path: str, *, size: int, content_type: str, origin: str | None) -> str:
        """Open a create-only resumable session in the uploads bucket.

        ``origin`` must be given now: GCS takes a session's CORS answer from the
        request that created it, not from the ones that use it.
        """
        blob = self._bucket("uploads").blob(require_object_key(path))
        with _corpus_errors("upload start"):
            url: str = blob.create_resumable_upload_session(
                content_type=content_type,
                size=size,
                origin=origin,
                timeout=_TRANSFER_TIMEOUT_SECONDS,
                if_generation_match=0,
                retry=DEFAULT_RETRY_IF_GENERATION_SPECIFIED,
            )
        return url

    def stat(self, path: str, *, area: CorpusArea = "uploads") -> ObjectStat | None:
        """Read the live object's generation, size and CRC32C."""
        return self._stat(path, area, _TRANSFER_TIMEOUT_SECONDS)

    def _stat(self, path: str, area: CorpusArea, timeout: float) -> ObjectStat | None:
        bucket = self._bucket(area)
        with _corpus_errors("stat"):
            blob = bucket.get_blob(require_object_key(path), timeout=timeout)
        if blob is None:
            return None
        return ObjectStat(generation=blob.generation, size=blob.size, crc32c=blob.crc32c)

    def download_to(
        self,
        path: str,
        dest: BinaryIO,
        *,
        generation: int,
        max_bytes: int,
        area: CorpusArea = "uploads",
    ) -> str:
        """Stream one generation, as stored (``raw_download``: never decompressed)."""
        blob = self._bucket(area).blob(require_object_key(path), generation=generation)
        sink = _BoundedHash(dest, max_bytes)
        with _corpus_errors("download"):
            blob.download_to_file(sink, raw_download=True, timeout=_TRANSFER_TIMEOUT_SECONDS)
        return sink.sha256.hexdigest()

    def promote(
        self, src: str, dest: str, *, generation: int, timeout: float | None = None
    ) -> bool:
        """Rewrite ``src`` at ``generation`` into the corpus bucket, create-only.

        ``ifGenerationMatch=0`` refuses an existing destination. That refusal can
        arrive as 412 (the precondition) or 403 (the account may not overwrite, and
        GCS does not document which is judged first), and 412 is also what a
        replaced source gives, so either is settled by looking for the destination.
        The stored type is inert on purpose; ``signed_read`` sets the real one.
        With ``timeout``, one deadline from entry covers the first-use bucket checks,
        every rewrite attempt and the conflict lookup: each call is given only what is
        left, and none starts after it. Retries are then this loop's own, since the
        SDK's reuse the first attempt's timeout. A call in flight cannot be cancelled,
        so its timeout is the bound; the finalize keeps its slot until it returns.
        """
        stop = None if timeout is None else time.monotonic() + timeout
        source = self._bucket("uploads", stop=stop).blob(
            require_object_key(src), generation=generation
        )
        target = self._bucket("corpus", stop=stop).blob(require_object_key(dest))
        target.content_type = "application/octet-stream"
        token: str | None = None
        pause = _RETRY_FIRST_PAUSE_SECONDS
        with _corpus_errors("promote"):
            for _ in range(_MAX_REWRITE_CALLS):
                left = _left(stop, _REWRITE_TIMEOUT_SECONDS)
                try:
                    token, _, _ = target.rewrite(
                        source,
                        token=token,
                        if_generation_match=0,
                        if_source_generation_match=generation,
                        timeout=left,
                        # Generation-matched, so the SDK retries it when unbudgeted.
                        retry=DEFAULT_RETRY_IF_GENERATION_SPECIFIED if stop is None else None,
                    )
                except (PreconditionFailed, Forbidden) as exc:
                    if self._stat(dest, "corpus", _left(stop, _TRANSFER_TIMEOUT_SECONDS)):
                        return False
                    if isinstance(exc, PreconditionFailed):
                        raise StorageObjectNotFoundError(
                            "Corpus promote: the upload changed after it was verified."
                        ) from exc
                    raise
                except Exception as exc:
                    if stop is None or not if_transient_error(exc):
                        raise
                    time.sleep(min(pause, max(stop - time.monotonic(), 0.0)))
                    pause = min(pause * 2, _RETRY_MAX_PAUSE_SECONDS)
                    continue
                if token is None:
                    return True
        raise ExternalServiceError("Corpus promote did not finish.")

    def discard(self, path: str, *, generation: int) -> None:
        """Delete one generation from the uploads bucket, and only there."""
        blob = self._bucket("uploads").blob(require_object_key(path), generation=generation)
        with _corpus_errors("discard"):
            try:
                blob.delete(if_generation_match=generation, timeout=_TRANSFER_TIMEOUT_SECONDS)
            except (NotFound, PreconditionFailed):
                return

    def signed_read(self, path: str, *, filename: str, content_type: str) -> str:
        """Sign a 300 s attachment link, the way avatar and evidence links are signed."""
        key = require_object_key(path)
        self._bucket("corpus")
        with _corpus_errors("sign"):
            return self._gcs.create_signed_url(
                self._names["corpus"],
                key,
                CORPUS_SIGNED_READ_SECONDS,
                disposition=corpus_disposition(filename),
                content_type=content_type,
            )

    def signed_copy(self, path: str) -> str:
        """Sign a bare 900 s V4 GET of one corpus object: no disposition, no type override."""
        key = require_object_key(path)
        if not self.signs_copies:
            raise ExternalServiceError("Copy links are signed only in staging.")
        self._bucket("corpus")
        with _corpus_errors("sign"):
            return self._gcs.create_signed_url(self._names["corpus"], key, CORPUS_COPY_SECONDS)

    def put_new(self, path: str, source: BinaryIO, *, size: int, content_type: str) -> ObjectStat:
        """Upload ``size`` bytes to the uploads bucket, create-only, CRC32C-checked by GCS.

        A source longer or shorter than ``size`` leaves nothing behind: the object just
        created is discarded by its generation.
        """
        blob = self._bucket("uploads").blob(require_object_key(path))
        with _corpus_errors("upload"):
            try:
                blob.upload_from_file(
                    source,
                    size=size,
                    content_type=content_type,
                    if_generation_match=0,
                    checksum="crc32c",
                    timeout=_TRANSFER_TIMEOUT_SECONDS,
                    retry=DEFAULT_RETRY_IF_GENERATION_SPECIFIED,
                )
            except PreconditionFailed as exc:
                raise ExternalServiceError(
                    f"Upload {path} already exists; keys must be unique."
                ) from exc
            except ValueError as exc:
                # The SDK read fewer than ``size`` bytes. It refuses before the request
                # that would finalise an object, so there is nothing to discard.
                raise CorpusObjectTooLargeError("The file is not the size declared.") from exc
        stat = ObjectStat(generation=blob.generation, size=blob.size, crc32c=blob.crc32c)
        if stat.size != size or source.read(1):
            self.discard(path, generation=stat.generation)
            raise CorpusObjectTooLargeError("The file is not the size declared.")
        return stat

    def list_objects(self, page_token: str | None = None) -> ObjectPage:
        """One page of the corpus bucket: one ``objects.list`` request, names/sizes/times only."""
        bucket = self._bucket("corpus")
        with _corpus_errors("list"):
            blobs = bucket.list_blobs(
                page_size=CORPUS_LIST_PAGE,
                page_token=page_token,
                fields="items(name,size,timeCreated),nextPageToken",
                timeout=_TRANSFER_TIMEOUT_SECONDS,
            )
            page = next(blobs.pages, None)
            listed = tuple(
                ListedObject(path=b.name, size=int(b.size), created=b.time_created)
                for b in (page or ())
            )
        return ObjectPage(objects=listed, next_token=blobs.next_page_token)


__all__ = ["GcsCorpusStore", "GcsStorageBackend", "placeholder_evidence_bucket_refusal"]
