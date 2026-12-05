"""Corpus uploads: browser → quarantine object → verified → immutable corpus object.

``create_upload`` opens a create-only upload session in the uploads bucket and
records an ``open`` attempt. ``finalize_upload`` takes a lease on the attempt,
reads back exactly the generation it saw, checks its size, SHA-256 and content,
copies it into the corpus bucket (never over anything) and, in one fenced
transaction, marks the attempt ``verified``, audits it and saves the draft.

Fencing: the lease's ``lease_until`` (database clock) is the holder's token.
Every status change made after the claim compares it, so a holder that overran
its lease and was taken over changes nothing. Each blocking step runs with what
is left of :data:`FINALIZE_BUDGET_SECONDS`; one that overruns is abandoned, which
is safe because promote is create-only and the record step is fenced.

Nothing here deletes from the corpus bucket. ``discard`` only ever names an
upload, and only the generation this attempt read. No upload URL, object path or
storage error text is logged, audited or returned: storage errors carry bucket
and object names, so only their type is logged.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

import sqlalchemy as sa
import structlog
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from lemely.db.models.reference_admin import CorpusUpload, ReferenceDraft
from lemely.io.corpus_verify import (
    ALLOWED_TYPES,
    REJECT_MESSAGES,
    VERIFY_TIMEOUT_SECONDS,
    ZIP,
    CorpusFileRejected,
    verify_file,
)
from lemely.io.storage import CorpusObjectTooLargeError, StorageObjectNotFoundError
from lemely.reference_admin.canonical import key_id
from lemely.reference_admin.datasets.corpus_files import CorpusFilePayload, object_path
from lemely.reference_admin.drafts import DraftView, save_draft, state_hash, write_audit
from lemely.reference_admin.errors import AdminError, invalid
from lemely.reference_admin.limits import CORPUS_FILE_MAX_BYTES, UPLOAD_ATTEMPT_SECONDS
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.types import Issue
from lemely.runtime.errors import ExternalServiceError
from lemely.runtime.sandbox import SandboxFailure

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from datetime import datetime

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.corpus_verify import FileFacts
    from lemely.io.storage import CorpusArea, CorpusStore, ObjectStat
    from lemely.reference_admin.types import JsonDict

__all__ = [
    "FINALIZE_BUDGET_SECONDS",
    "LEASE_SECONDS",
    "PROCESS_LOCK_WAIT_SECONDS",
    "UPLOAD_ORIGIN",
    "ObjectConflict",
    "ObjectRejected",
    "StepOverrun",
    "Steps",
    "create_upload",
    "finalize_upload",
    "process_slot",
    "promote_object",
    "verify_object",
]

log = structlog.get_logger(__name__)

#: The only page that uploads: a resumable session answers CORS for this origin alone.
UPLOAD_ORIGIN: Final = "https://admin.lemelyig.com"
#: All of one finalize, under the 120 s an admin request may take.
FINALIZE_BUDGET_SECONDS: float = 110.0
#: How long a claim holds an attempt. Longer than the budget, so a live holder keeps it.
LEASE_SECONDS: Final = 300
#: How long a finalize waits for another one in this process (2 GiB instance: one at a time).
PROCESS_LOCK_WAIT_SECONDS: float = 20.0
#: Row locks the fenced updates wait for, at most.
_LOCK_TIMEOUT: Final = "SET LOCAL lock_timeout = '5s'"

_FINALIZE_LOCK = threading.Lock()
_SHA256: Final = re.compile(r"[0-9a-f]{64}")
_FILENAME_MAX: Final = 255
_DATASET: Final = "corpus_files"
_ORIGIN: Final = "admin"
_AUDIT_ACTION: Final = "reference.corpus_upload"
_AUDIT_KIND: Final = "corpus_upload"


@dataclass(frozen=True)
class FinalizeBody:
    """What the admin says about the file; the facts come from the bytes."""

    kind: str
    paper: JsonDict | None
    source_url: str | None


@dataclass(frozen=True)
class _Claim:
    lease: datetime
    sha256: str
    size: int
    content_type: str
    path: str


class StepOverrun(Exception):
    """A step outlived its budget and was abandoned."""


class _LeaseLost(Exception):
    """Another holder took the attempt over: this one may change nothing."""


def _busy(status: int = 503) -> AdminError:
    return AdminError("busy_retry", status)


def _not_found() -> AdminError:
    return AdminError("not_found", 404)


def _rejection(code: str) -> AdminError:
    message = REJECT_MESSAGES.get(code, "The file was refused.")
    return AdminError("invalid", 422, reason=code, issues=[asdict(Issue(None, "file", message))])


# -- create ------------------------------------------------------------------------


def _declaration_issues(sha256: str, size: int, filename: str, content_type: str) -> list[Issue]:
    issues: list[Issue] = []
    if _SHA256.fullmatch(sha256) is None:
        issues.append(Issue(None, "sha256", "Give the SHA-256 as 64 lowercase hex digits."))
    if isinstance(size, bool) or not 0 < size <= CORPUS_FILE_MAX_BYTES:
        issues.append(Issue(None, "bytes", f"A file has 1 to {CORPUS_FILE_MAX_BYTES} bytes."))
    if content_type == ZIP:
        issues.append(Issue(None, "contentType", REJECT_MESSAGES["zip_not_accepted"]))
    elif content_type not in ALLOWED_TYPES:
        issues.append(Issue(None, "contentType", "This file type is not accepted."))
    if not 0 < len(filename) <= _FILENAME_MAX or not filename.isprintable():
        issues.append(Issue(None, "filename", "Name the file in 1 to 255 printable characters."))
    return issues


def _newest_verified(session: Session, sha256: str) -> CorpusUpload | None:
    return session.scalar(
        sa.select(CorpusUpload)
        .where(CorpusUpload.sha256 == sha256, CorpusUpload.status == "verified")
        .order_by(CorpusUpload.created_at.desc(), CorpusUpload.id.desc())
        .limit(1)
    )


def _pages(upload: CorpusUpload) -> int | None:
    value = (upload.facts or {}).get("pages")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _audit(session: Session, upload: CorpusUpload, admin_id: uuid.UUID, how: str) -> None:
    write_audit(
        session,
        action=_AUDIT_ACTION,
        target_kind=_AUDIT_KIND,
        target_id=upload.id,
        admin_id=admin_id,
        reason=f"Corpus file {upload.sha256[:12]} {how}.",
        facts={
            "sha256": upload.sha256,
            "bytes": upload.bytes,
            "contentType": upload.content_type,
            "pages": _pages(upload),
            "how": how,
        },
    )


def _exists(
    sm: sessionmaker[Session],
    store: CorpusStore,
    *,
    admin_id: uuid.UUID,
    sha256: str,
    size: int,
    filename: str,
) -> JsonDict | None:
    """A new verified attempt copying a verified one, when its object is there; else ``None``."""
    with sm() as session:
        found = _newest_verified(session, sha256)
    if found is None:
        return None
    if found.bytes != size:
        raise invalid([Issue(None, "bytes", f"These bytes were verified as {found.bytes} long.")])
    stat = _storage(lambda: store.stat(object_path(sha256), area="corpus"))
    if stat is None or stat.size != found.bytes:
        return None
    new_id = uuid.uuid4()
    with sm.begin() as session:
        copy = CorpusUpload(
            id=new_id,
            sha256=sha256,
            bytes=found.bytes,
            filename=filename,
            content_type=found.content_type,
            object_path=str(new_id),
            generation=found.generation,
            status="verified",
            facts=found.facts,
            expires_at=sa.func.now() + sa.text(f"interval '{UPLOAD_ATTEMPT_SECONDS} seconds'"),
            created_by=admin_id,
        )
        session.add(copy)
        session.flush()
        _audit(session, copy, admin_id, "already verified")
    return {"status": "exists", "uploadId": str(new_id)}


def _storage[T](call: Callable[[], T]) -> T:
    """Run a storage call outside finalize; an outage is ``busy_retry`` (503), text unlogged."""
    try:
        return call()
    except ExternalServiceError as exc:
        log.warning("corpus_storage_unavailable", error_type=type(exc).__name__)
        raise _busy() from None


def create_upload(
    sm: sessionmaker[Session],
    store: CorpusStore,
    *,
    admin_id: uuid.UUID,
    sha256: str,
    size: int,
    filename: str,
    content_type: str,
) -> JsonDict:
    """Start an upload: ``{status: upload, uploadId, uploadUrl, expiresAt}``.

    Bytes already verified, whose object is in the corpus bucket, answer
    ``{status: exists, uploadId}`` with a new verified attempt and no session.
    The upload URL is a credential: it is returned once and never stored.
    """
    issues = _declaration_issues(sha256, size, filename, content_type)
    if content_type == ZIP:  # bulk ZIPs are unpacked in the browser; never stored
        raise AdminError(
            "invalid", 422, reason="zip_not_accepted", issues=[asdict(i) for i in issues]
        )
    if issues:
        raise invalid(issues)
    copied = _exists(sm, store, admin_id=admin_id, sha256=sha256, size=size, filename=filename)
    if copied is not None:
        return copied
    new_id = uuid.uuid4()
    url = _storage(
        lambda: store.start_upload(
            str(new_id), size=size, content_type=content_type, origin=UPLOAD_ORIGIN
        )
    )
    with sm.begin() as session:
        expires_at = session.execute(
            sa.insert(CorpusUpload)
            .values(
                id=new_id,
                sha256=sha256,
                bytes=size,
                filename=filename,
                content_type=content_type,
                object_path=str(new_id),
                expires_at=sa.func.now() + sa.text(f"interval '{UPLOAD_ATTEMPT_SECONDS} seconds'"),
                created_by=admin_id,
            )
            .returning(CorpusUpload.expires_at)
        ).scalar_one()
    return {
        "status": "upload",
        "uploadId": str(new_id),
        "uploadUrl": url,
        "expiresAt": expires_at.isoformat(),
    }


# -- finalize: the attempt's state ---------------------------------------------------


def _payload(upload: CorpusUpload, body: FinalizeBody) -> JsonDict:
    return {
        "sha256": upload.sha256,
        "kind": body.kind,
        "paper": body.paper,
        "sourceUrl": body.source_url,
        "filename": upload.filename,
        "contentType": upload.content_type,
        "bytes": upload.bytes,
        "pages": _pages(upload),
    }


def _check_body(body: FinalizeBody) -> None:
    """Refuse a malformed kind, paper or source before any lease or storage call."""
    probe = {
        "sha256": "0" * 64,
        "kind": body.kind,
        "paper": body.paper,
        "sourceUrl": body.source_url,
        "filename": "f",
        "contentType": "application/pdf",
        "bytes": 1,
        "pages": None,
    }
    try:
        CorpusFilePayload.model_validate(probe)
    except ValidationError as exc:
        raise invalid(body_issues(exc.errors())) from None


#: Locations FastAPI puts first in a request error's ``loc``.
_LOCATIONS: Final = frozenset({"body", "query", "path", "header", "cookie"})
#: Messages that would quote the input, replaced by what was expected.
_MESSAGES: Final = {
    "uuid_parsing": "Input should be a valid UUID.",
    "uuid_type": "Input should be a valid UUID.",
}


def body_issues(errors: object) -> list[Issue]:
    """Pydantic errors as issues, the same shape as the router's own 422s.

    A copy of ``lemely.web.reference_route.validation_issues``: this layer must not
    import the web package. ``tests/test_web_admin_corpus.py`` keeps the two equal.
    """
    issues: list[Issue] = []
    for error in errors if isinstance(errors, list) else []:
        loc = [str(p) for p in error.get("loc", ())]
        if loc and loc[0] in _LOCATIONS:
            loc = loc[1:]
        message = _MESSAGES.get(str(error.get("type")), str(error.get("msg", "Invalid value.")))
        issues.append(Issue(None, ".".join(loc) or None, message))
    return issues


def _draft(session: Session, upload: CorpusUpload, body: FinalizeBody) -> JsonDict:
    """The draft made from this verified attempt: the existing one, else a new one."""
    existing = session.scalar(
        sa.select(ReferenceDraft)
        .where(ReferenceDraft.upload_id == upload.id)
        .order_by(ReferenceDraft.created_at.desc())
        .limit(1)
    )
    if existing is not None:
        return DraftView.from_record(existing).as_dict()
    if upload.created_by is None:
        raise _not_found()
    key: JsonDict = {"sha256": upload.sha256}
    live = REGISTRY[_DATASET].state(session, [key], lock=False).get(key_id(key))
    return save_draft(
        session,
        dataset=_DATASET,
        op="upsert",
        key=key,
        payload=_payload(upload, body),
        base_sha256=state_hash(live),
        draft_revision=None,
        origin=_ORIGIN,
        admin_id=upload.created_by,
        upload_id=upload.id,
    ).as_dict()


def _answer_or_claim(
    sm: sessionmaker[Session],
    upload_id: uuid.UUID,
    admin_id: uuid.UUID,
    body: FinalizeBody,
    *,
    claim: bool,
) -> JsonDict | _Claim | None:
    """A settled attempt's answer, a new claim, or ``None`` (work to do, ``claim`` false)."""
    expired = False
    with sm() as session, session.begin():
        upload = session.scalar(
            sa.select(CorpusUpload).where(CorpusUpload.id == upload_id).with_for_update()
        )
        if upload is None or upload.created_by != admin_id:
            raise _not_found()
        if upload.status == "verified":
            return _draft(session, upload, body)
        if upload.status == "rejected":
            raise _rejection(upload.error or "")
        now = session.scalar(sa.select(sa.func.now()))
        assert now is not None  # noqa: S101 -- now() is never NULL
        leased = upload.lease_until is not None and upload.lease_until > now
        if upload.status == "verifying" and leased:
            raise _busy(409)
        if upload.status == "expired" or upload.expires_at <= now:
            upload.status, upload.lease_until = "expired", None
            expired = True
        elif not claim:
            return None
        else:
            lease = session.execute(
                sa.update(CorpusUpload)
                .where(CorpusUpload.id == upload_id)
                .values(
                    status="verifying",
                    lease_until=sa.func.now() + sa.text(f"interval '{LEASE_SECONDS} seconds'"),
                )
                .returning(CorpusUpload.lease_until)
            ).scalar_one()
            assert lease is not None  # noqa: S101 -- set on the line above
            return _Claim(
                lease, upload.sha256, upload.bytes, upload.content_type, upload.object_path
            )
    if expired:
        raise _not_found()
    return None  # pragma: no cover - every branch above returns or raises


def _fenced(
    sm: sessionmaker[Session], upload_id: uuid.UUID, lease: datetime, **values: object
) -> bool:
    """Change the attempt only if this lease still holds it."""
    with sm.begin() as session:
        session.execute(sa.text(_LOCK_TIMEOUT))
        changed = session.execute(
            sa.update(CorpusUpload)
            .where(
                CorpusUpload.id == upload_id,
                CorpusUpload.status == "verifying",
                CorpusUpload.lease_until == lease,
            )
            .values(**values)
            .returning(CorpusUpload.id)
        ).first()
    return changed is not None


def _release(sm: sessionmaker[Session], upload_id: uuid.UUID, lease: datetime) -> None:
    """Back to ``open`` for a retry on the same id; a lost lease changes nothing."""
    try:
        _fenced(sm, upload_id, lease, status="open", lease_until=None)
    except SQLAlchemyError as exc:  # the lease runs out on its own
        log.warning("corpus_upload_release_failed", error_type=type(exc).__name__)


def _record(
    sm: sessionmaker[Session],
    upload_id: uuid.UUID,
    lease: datetime,
    *,
    generation: int,
    pages: int | None,
    body: FinalizeBody,
) -> JsonDict:
    """One transaction: verified, facts, audit, draft. A refused draft keeps ``verified``."""
    refused: AdminError | None = None
    draft: JsonDict | None = None
    with sm.begin() as session:
        session.execute(sa.text(_LOCK_TIMEOUT))
        upload = session.execute(
            sa.update(CorpusUpload)
            .where(
                CorpusUpload.id == upload_id,
                CorpusUpload.status == "verifying",
                CorpusUpload.lease_until == lease,
            )
            .values(
                status="verified",
                facts={"pages": pages},
                generation=generation,
                lease_until=None,
                error=None,
            )
            .returning(CorpusUpload)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if upload is None or upload.created_by is None:
            raise _LeaseLost
        _audit(session, upload, upload.created_by, "verified")
        try:
            with session.begin_nested():
                draft = _draft(session, upload, body)
        except AdminError as exc:
            refused = exc
    if refused is not None:
        raise refused
    assert draft is not None  # noqa: S101 -- set unless refused
    return draft


# -- the work, shared with release files (``release_files``) ------------------------


class Steps:
    """One request's deadline, and the threads its blocking steps run in.

    A step still running at the deadline is abandoned with :class:`StepOverrun`, not
    stopped: a storage call in flight or a database transaction cannot be cancelled.
    :func:`process_slot` therefore leaves the process slot and the scratch directory
    with such a step until it returns.
    """

    def __init__(self, deadline: float) -> None:
        self.deadline = deadline
        self._threads: list[threading.Thread] = []

    def left(self) -> float:
        return self.deadline - time.monotonic()

    def run[T](self, call: Callable[[], T], *, until: float | None = None) -> T:
        """``call()`` in a daemon thread, abandoned with :class:`StepOverrun` at the deadline.

        ``until`` gives this step an earlier deadline of its own, never a later one.
        """
        stop = self.deadline if until is None else min(until, self.deadline)
        outcome: list[object] = []
        failure: list[BaseException] = []

        def run() -> None:
            try:
                outcome.append(call())
            except BaseException as exc:  # handed to the caller's thread
                failure.append(exc)

        worker = threading.Thread(target=run, name="corpus-finalize-step", daemon=True)
        self._threads.append(worker)
        worker.start()
        worker.join(max(stop - time.monotonic(), 0.0))
        if worker.is_alive():
            raise StepOverrun
        if failure:
            raise failure[0]
        return outcome[0]  # type: ignore[return-value]

    def running(self) -> list[threading.Thread]:
        return [t for t in self._threads if t.is_alive()]


def _hand_over(steps: Steps, scratch: Path) -> None:
    """Remove ``scratch`` and release the slot once every step has returned.

    At once when none is running; otherwise from a thread that waits for them, so
    the request still answers at its budget and the next one waits for the slot as
    it would for any other.
    """
    running = steps.running()

    def finish() -> None:
        for step in running:
            step.join()
        shutil.rmtree(scratch, ignore_errors=True)
        _FINALIZE_LOCK.release()

    if not running:
        finish()
        return
    log.warning("corpus_upload_step_outlived_budget", steps=len(running))
    threading.Thread(target=finish, name="corpus-finalize-hand-over", daemon=True).start()


@contextmanager
def process_slot(deadline: float) -> Iterator[tuple[Steps, Path]]:
    """Hold this process's one verify slot (2 GiB instance); 409 ``busy_retry`` after waiting.

    Shared by finalize and release file staging: each reads a whole file to disk and
    checks it in the sandbox. Yields the request's :class:`Steps` and a scratch
    directory; both the slot and the directory stay held until every step run through
    those ``Steps`` has returned, even one abandoned at the deadline.
    """
    wait = min(PROCESS_LOCK_WAIT_SECONDS, max(deadline - time.monotonic(), 0.0))
    if not _FINALIZE_LOCK.acquire(timeout=wait):
        raise _busy(409)
    try:
        scratch = Path(tempfile.mkdtemp(prefix="lemely-corpus-"))
    except BaseException:
        _FINALIZE_LOCK.release()
        raise
    steps = Steps(deadline)
    try:
        yield steps, scratch
    finally:
        _hand_over(steps, scratch)  # releases the slot, now or once its steps return


class ObjectRejected(Exception):
    """The bytes are refused; ``generation`` is the one read, the only one to discard."""

    def __init__(self, code: str, generation: int) -> None:
        super().__init__(code)
        self.code = code
        self.generation = generation


class _Missing(Exception):
    """No upload object yet: the browser has not finished."""


class ObjectConflict(Exception):
    """A different object already holds the content address."""


def _download(
    store: CorpusStore, path: str, target: str, *, generation: int, size: int, area: CorpusArea
) -> str:
    """Read one generation into ``target``, opened and closed by the step that writes it."""
    with open(target, "wb") as dest:
        return store.download_to(path, dest, generation=generation, max_bytes=size, area=area)


def _same_object(store: CorpusStore, sha256: str, size: int, steps: Steps) -> bool:
    """Whether the corpus object at the address is these bytes: size, then a re-hash."""
    dest = object_path(sha256)
    existing = steps.run(lambda: store.stat(dest, area="corpus"))
    if existing is None:
        raise StorageObjectNotFoundError(dest)  # cannot happen: nothing deletes there
    if existing.size != size:
        return False
    try:
        digest = steps.run(
            lambda: _download(
                store, dest, os.devnull, generation=existing.generation, size=size, area="corpus"
            )
        )
    except CorpusObjectTooLargeError:
        return False
    return digest == sha256


def verify_object(
    store: CorpusStore,
    path: str,
    stat: ObjectStat,
    *,
    sha256: str,
    size: int,
    content_type: str,
    steps: Steps,
    scratch: Path,
) -> FileFacts:
    """Check upload ``path`` exactly at ``stat.generation``: its size, SHA-256 and content.

    Reads that generation into ``scratch`` and checks it in the sandbox, each step run
    by ``steps``. Raises :class:`ObjectRejected` for refused bytes, :class:`StepOverrun`
    past the deadline, and the store's errors (``StorageObjectNotFoundError`` when the
    generation is gone).
    """
    if stat.size != size:
        raise ObjectRejected("size_mismatch", stat.generation)
    local = scratch / "upload"
    try:
        digest = steps.run(
            lambda: _download(
                store, path, str(local), generation=stat.generation, size=size, area="uploads"
            )
        )
    except CorpusObjectTooLargeError:
        raise ObjectRejected("size_mismatch", stat.generation) from None
    if digest != sha256:
        raise ObjectRejected("hash_mismatch", stat.generation)
    timeout = min(VERIFY_TIMEOUT_SECONDS, steps.left())
    if timeout <= 0:
        raise StepOverrun
    try:
        return steps.run(lambda: verify_file(local, content_type=content_type, timeout=timeout))
    except CorpusFileRejected as exc:
        raise ObjectRejected(exc.code, stat.generation) from None


def promote_object(
    store: CorpusStore, path: str, *, generation: int, sha256: str, size: int, steps: Steps
) -> None:
    """Copy upload ``path`` at ``generation`` to the content address; never overwrites.

    One deadline (``steps``) covers the store's bucket checks, rewrites and conflict
    lookup. An object already there is fine only if it is the same bytes (size, then a
    re-hash); otherwise :class:`ObjectConflict`, and nothing is touched.
    """
    left = steps.left()
    if left <= 0:
        raise StepOverrun
    dest = object_path(sha256)
    if not steps.run(
        lambda: store.promote(path, dest, generation=generation, timeout=left)
    ) and not _same_object(store, sha256, size, steps):
        raise ObjectConflict


def _work(store: CorpusStore, claim: _Claim, steps: Steps, scratch: Path) -> tuple[int, int | None]:
    """Stat, read, check and promote; ``(generation, pages)``. Raises what decides the outcome."""
    stat = steps.run(lambda: store.stat(claim.path))
    if stat is None:
        raise _Missing
    facts = verify_object(
        store,
        claim.path,
        stat,
        sha256=claim.sha256,
        size=claim.size,
        content_type=claim.content_type,
        steps=steps,
        scratch=scratch,
    )
    promote_object(
        store,
        claim.path,
        generation=stat.generation,
        sha256=claim.sha256,
        size=claim.size,
        steps=steps,
    )
    return stat.generation, facts.pages


def _discard(store: CorpusStore, claim: _Claim, generation: int) -> None:
    """Best effort: the uploads bucket's lifecycle rule removes what this misses."""
    try:
        store.discard(claim.path, generation=generation)
    except Exception as exc:  # only logged: the attempt's outcome stands
        log.warning("corpus_upload_discard_failed", error_type=type(exc).__name__)


def finalize_upload(
    sm: sessionmaker[Session],
    store: CorpusStore,
    *,
    upload_id: uuid.UUID,
    admin_id: uuid.UUID,
    kind: str,
    paper: JsonDict | None,
    source_url: str | None,
) -> JsonDict:
    """Verify an upload and return its draft (``DraftView.as_dict()``).

    404 ``not_found``: no such attempt, someone else's, or expired. 409
    ``busy_retry``: another finalize holds it. 409 ``upload_incomplete``: the
    browser has not finished. 422 ``invalid`` with ``reason``: the bytes were
    refused (the attempt is ``rejected`` for good). 409 ``object_conflict``:
    other bytes hold the address; nothing is deleted. 503 ``busy_retry``: storage,
    the worker or the budget failed; the attempt is ``open`` again.
    """
    deadline = time.monotonic() + FINALIZE_BUDGET_SECONDS
    body = FinalizeBody(kind, paper, source_url)
    _check_body(body)
    settled = _answer_or_claim(sm, upload_id, admin_id, body, claim=False)
    if settled is not None:
        assert isinstance(settled, dict)  # noqa: S101 -- claim=False never claims
        return settled
    with process_slot(deadline) as (steps, scratch):
        claimed = _answer_or_claim(sm, upload_id, admin_id, body, claim=True)
        if not isinstance(claimed, _Claim):
            assert claimed is not None  # noqa: S101 -- claim=True claims or answers
            return claimed
        return _finalize_claimed(sm, store, upload_id, claimed, steps, body, scratch)


def _finalize_claimed(
    sm: sessionmaker[Session],
    store: CorpusStore,
    upload_id: uuid.UUID,
    claim: _Claim,
    steps: Steps,
    body: FinalizeBody,
    scratch: Path,
) -> JsonDict:
    try:
        generation, pages = _work(store, claim, steps, scratch)
        draft = steps.run(
            lambda: _record(
                sm, upload_id, claim.lease, generation=generation, pages=pages, body=body
            ),
        )
    except ObjectRejected as exc:
        if not _fenced(
            sm, upload_id, claim.lease, status="rejected", error=exc.code, lease_until=None
        ):
            raise _busy(409) from None
        _discard(store, claim, exc.generation)
        raise _rejection(exc.code) from None
    except _LeaseLost:
        raise _busy(409) from None
    except _Missing:
        _release(sm, upload_id, claim.lease)
        raise AdminError("upload_incomplete", 409) from None
    except ObjectConflict:
        _release(sm, upload_id, claim.lease)
        log.warning("corpus_upload_object_conflict", upload_id=str(upload_id))
        raise AdminError("object_conflict", 409) from None
    except (
        StepOverrun,
        ExternalServiceError,
        StorageObjectNotFoundError,
        SandboxFailure,
        OperationalError,
        OSError,
    ) as exc:
        _release(sm, upload_id, claim.lease)
        log.warning("corpus_upload_retry", error_type=type(exc).__name__)
        raise _busy() from None
    except AdminError:
        raise  # a refused draft: the attempt stays verified
    except Exception as exc:  # unforeseen: retryable, and its text may name storage
        _release(sm, upload_id, claim.lease)
        log.error("corpus_upload_unexpected", error_type=type(exc).__name__)
        raise _busy() from None
    _discard(store, claim, generation)
    return draft
