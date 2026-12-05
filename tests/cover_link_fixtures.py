"""Shared world for the L6 cover-linking repository tests.

School S1: teacher T1 (class C1: Amira, Omar; class C4: Yusuf), teacher T2 (class C2: Zainab),
school admin A1 (teaches nothing). School S2: teacher T3 (class C3: Layla).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from lemely.db.models.enums import MembershipRole, Role
from lemely.db.models.orgs import ClassEnrollment, School, SchoolClass, SchoolMembership
from lemely.db.models.users import User
from lemely.db.teacher_paper_repo import TeacherPaperRepository
from tests.marking_fixtures import seed_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


@dataclass(frozen=True, slots=True)
class World:
    t1: uuid.UUID
    t2: uuid.UUID
    t3: uuid.UUID
    a1: uuid.UUID
    amira: uuid.UUID
    omar: uuid.UUID
    yusuf: uuid.UUID
    zainab: uuid.UUID
    layla: uuid.UUID


def repo_for(sm: sessionmaker[Session]) -> TeacherPaperRepository:
    return TeacherPaperRepository(sm, stale_after=timedelta(minutes=15))


def _student(sm: sessionmaker[Session], name: str, class_id: uuid.UUID) -> uuid.UUID:
    sid = seed_user(sm, Role.student)
    with sm.begin() as session:
        user = session.get(User, sid)
        assert user is not None
        user.display_name = name
        session.add(ClassEnrollment(class_id=class_id, student_id=sid))
    return sid


def _class(
    sm: sessionmaker[Session], teacher: uuid.UUID, school: uuid.UUID, name: str
) -> uuid.UUID:
    cid = uuid.uuid4()
    with sm.begin() as session:
        session.add(SchoolClass(id=cid, teacher_id=teacher, school_id=school, name=name))
    return cid


def seed_world(sm: sessionmaker[Session]) -> World:
    t1, t2, t3 = (seed_user(sm, Role.teacher) for _ in range(3))
    a1 = seed_user(sm, Role.school_admin)
    s1, s2 = uuid.uuid4(), uuid.uuid4()
    with sm.begin() as session:
        session.add_all([School(id=s1, name="S1"), School(id=s2, name="S2")])
        session.flush()
        session.add_all(
            [
                SchoolMembership(school_id=s1, user_id=t1, membership_role=MembershipRole.teacher),
                SchoolMembership(school_id=s1, user_id=t2, membership_role=MembershipRole.teacher),
                SchoolMembership(
                    school_id=s1, user_id=a1, membership_role=MembershipRole.school_admin
                ),
                SchoolMembership(school_id=s2, user_id=t3, membership_role=MembershipRole.teacher),
            ]
        )
    c1, c4 = _class(sm, t1, s1, "C1"), _class(sm, t1, s1, "C4")
    c2, c3 = _class(sm, t2, s1, "C2"), _class(sm, t3, s2, "C3")
    return World(
        t1=t1,
        t2=t2,
        t3=t3,
        a1=a1,
        amira=_student(sm, "Amira Hassan", c1),
        omar=_student(sm, "Omar Khaled", c1),
        yusuf=_student(sm, "Yusuf Ali", c4),
        zainab=_student(sm, "Zainab Noor", c2),
        layla=_student(sm, "Layla Samir", c3),
    )
