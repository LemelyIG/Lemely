"""What the scripts that write reference tables share with the console (D19).

Ingest transactions hold the reference lock *shared* and a publish or rollback
holds it *exclusively*, so an ingest runs wholly before or wholly after a
publish and always sees the removals committed before it. Teacher uploads take
no lock and always win. This module imports no dataset: the repositories that
use it are imported by the datasets.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy.orm import aliased

from lemely.db.models.reference_admin import ReferenceChangeRow, ReferenceChangeset
from lemely.reference_admin.canonical import key_id

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

    from lemely.reference_admin.types import DatasetId, JsonDict

_LOCK_NAME = "lemely.reference"


def lock_reference(session: Session, *, shared: bool) -> None:
    """Hold the reference lock until the transaction ends."""
    function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    session.execute(sa.text(f"SELECT {function}(hashtextextended(:name, 0))"), {"name": _LOCK_NAME})


def removed_by_admin(session: Session, dataset: DatasetId, keys: Sequence[JsonDict]) -> set[str]:
    """Ids of the ``keys`` whose latest console change removed the row.

    A publish that leaves no row is a removal. A rollback that leaves no row
    restores the state from before the change it reverts: a removal only if
    the row was admin-removed then, so undoing an add hides nothing from ingest.

    Call it after :func:`lock_reference`: a publish that commits later is not seen.
    """
    ids = {key_id(key) for key in keys}
    if not ids:
        return set()
    target = aliased(ReferenceChangeset)
    history = (
        sa.select(
            ReferenceChangeRow.key_id,
            ReferenceChangeset.position,
            ReferenceChangeRow.after.is_(None).label("absent"),
            target.position.label("reverts_position"),
        )
        .join(ReferenceChangeset, ReferenceChangeset.id == ReferenceChangeRow.changeset_id)
        .outerjoin(target, target.id == ReferenceChangeset.reverts_id)
        .where(ReferenceChangeRow.dataset == dataset, ReferenceChangeRow.key_id.in_(ids))
        .order_by(ReferenceChangeRow.key_id, ReferenceChangeset.position)
    )
    removed: dict[str, list[tuple[int, bool]]] = {}
    for kid, position, absent, reverts_position in session.execute(history):
        steps = removed.setdefault(str(kid), [])
        if not absent:
            status = False
        elif reverts_position is None:
            status = True  # a publish removed the row
        else:  # the status just before the reverted change
            earlier = [s for p, s in steps if p < reverts_position]
            status = earlier[-1] if earlier else False
        steps.append((position, status))
    return {kid for kid, steps in removed.items() if steps[-1][1]}
