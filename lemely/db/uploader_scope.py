"""Who may see rows an uploader owns: the one rule for papers and upload batches (DS11).

A viewer sees what they uploaded, and a school admin also sees what teachers of their school
uploaded. :func:`teacher_paper_visible` and the batch repository both build on
:func:`uploader_visible`, so the two cannot drift apart.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy import or_, select

from lemely.db.models.enums import MembershipRole, Role
from lemely.db.models.orgs import SchoolMembership

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import InstrumentedAttribute
    from sqlalchemy.sql import ColumnElement


def uploader_visible(
    uploaded_by: InstrumentedAttribute[uuid.UUID], viewer_id: uuid.UUID, viewer_role: Role
) -> ColumnElement[bool]:
    """WHERE clause: ``viewer`` may see a row whose uploader column is ``uploaded_by``.

    A platform admin matches everything here; a caller that must not expose rows to one
    (the batch repository) refuses that role before using this.
    """
    if viewer_role is Role.platform_admin:
        return sa.true()
    own = uploaded_by == viewer_id
    if viewer_role is not Role.school_admin:
        return own
    admin_schools = select(SchoolMembership.school_id).where(
        SchoolMembership.user_id == viewer_id,
        SchoolMembership.membership_role == MembershipRole.school_admin,
    )
    teachers = select(SchoolMembership.user_id).where(
        SchoolMembership.school_id.in_(admin_schools),
        SchoolMembership.membership_role == MembershipRole.teacher,
    )
    return or_(own, uploaded_by.in_(teachers))
