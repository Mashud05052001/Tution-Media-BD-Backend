"""The tuition board, and a guardian's own posts."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import joinedload, selectinload

from app.deps import CurrentGuardian, CurrentTutor, DbSession, OptionalUser
from app.models import (
    Area,
    Bid,
    Curriculum,
    GenderPref,
    GuardianProfile,
    PostStatus,
    Role,
    Student,
    Subject,
    TimeOfDay,
    TuitionPost,
    saved_posts,
    student_subjects,
)
from app.schemas import TuitionCreate, TuitionPublic, TuitionWithContact
from app.services import (
    add_saved,
    get_or_create_area,
    get_or_create_subjects,
    next_post_code,
    post_load_options,
    remove_saved,
    serialise_posts,
)

router = APIRouter(prefix="/tuitions", tags=["tuitions"])

Sort = Literal["newest", "pay", "most_bids", "fewest_bids"]


# Shared with the bids router, so both load posts identically.
_loaded = post_load_options


@router.get("", response_model=list[TuitionPublic])
def list_tuitions(
    db: DbSession,
    viewer: OptionalUser,
    area: Annotated[list[str] | None, Query()] = None,
    curriculum: Annotated[list[Curriculum] | None, Query()] = None,
    time_of_day: TimeOfDay | None = None,
    min_budget: int = 0,
    q: str | None = None,
    hide_bidden: bool = False,
    sort: Sort = "newest",
    limit: int = Query(default=30, le=100),
    offset: int = 0,
):
    # A hired tuition is no longer biddable, so it has no place on the board.
    stmt = (
        select(TuitionPost)
        .options(*_loaded())
        .where(TuitionPost.status != PostStatus.filled)
    )

    if area:
        stmt = stmt.join(TuitionPost.area).where(
            func.lower(Area.name).in_([a.lower() for a in area])
        )
    if min_budget:
        stmt = stmt.where(TuitionPost.budget >= min_budget)
    if time_of_day:
        stmt = stmt.where(TuitionPost.time_of_day == time_of_day)
    if curriculum:
        # A post matches if *any* of its students is on that curriculum.
        stmt = stmt.where(
            TuitionPost.students.any(Student.curriculum.in_(curriculum))
        )
    # A post that asks for a male or female tutor is only shown to tutors who
    # match. Hidden rather than shown-and-refused, because a board full of
    # posts you are not eligible for is worse than a shorter one — and
    # `place_bid` enforces the same rule, so this is presentation, not
    # security.
    #
    # A tutor who has not set their gender matches nothing restricted: we
    # cannot assert they qualify, and guessing in their favour would put them
    # in front of a guardian who asked for the opposite.
    if viewer is not None and viewer.role is Role.tutor:
        mine = viewer.tutor.gender if viewer.tutor else None
        allowed = [GenderPref.any] + ([mine] if mine in (GenderPref.male, GenderPref.female) else [])
        stmt = stmt.where(TuitionPost.gender_pref.in_(allowed))

    if hide_bidden and viewer is not None and viewer.role is Role.tutor:
        # Ignored for anyone else: a guardian or a signed-out visitor has no
        # bids of their own, so the flag would silently filter nothing and
        # look broken rather than inapplicable.
        mine = select(Bid.post_id).where(Bid.tutor_id == viewer.id)
        stmt = stmt.where(TuitionPost.id.not_in(mine))
    if q:
        term = f"%{q.strip()}%"
        subject_match = (
            select(Student.post_id)
            .join(student_subjects, student_subjects.c.student_id == Student.id)
            .join(Subject, Subject.id == student_subjects.c.subject_id)
            .where(Subject.name.ilike(term))
        )
        stmt = stmt.where(
            or_(
                TuitionPost.code.ilike(term),
                TuitionPost.address.ilike(term),
                # The area is a separate row, so "Zindabazar" found nothing
                # unless the guardian had also typed it into the address.
                TuitionPost.area.has(Area.name.ilike(term)),
                TuitionPost.students.any(Student.class_label.ilike(term)),
                TuitionPost.id.in_(subject_match),
            )
        )

    if sort == "pay":
        stmt = stmt.order_by(TuitionPost.budget.desc())
    elif sort in ("most_bids", "fewest_bids"):
        bids = (
            select(Bid.post_id, func.count(Bid.id).label("n"))
            .group_by(Bid.post_id)
            .subquery()
        )
        stmt = stmt.outerjoin(bids, bids.c.post_id == TuitionPost.id)
        counted = func.coalesce(bids.c.n, 0)
        stmt = stmt.order_by(counted.desc() if sort == "most_bids" else counted.asc())
    else:
        stmt = stmt.order_by(TuitionPost.created_at.desc())

    # A total order, so pages do not overlap. Budgets and bid counts tie
    # constantly (every 5,000 post, every post with no bids yet), and Postgres
    # is free to return ties in any order — so page two of "Highest pay" could
    # repeat posts from page one and skip others, which "Show more" then
    # either showed twice or never showed at all. Newest first among equals,
    # then id, which is unique.
    stmt = stmt.order_by(TuitionPost.created_at.desc(), TuitionPost.id.desc())

    posts = db.scalars(stmt.limit(limit).offset(offset)).unique().all()
    return serialise_posts(db, posts, viewer)


# Same reason as /bids/mine/posts: these are the caller's own posts, so the
# number on them is their own.
@router.get("/mine", response_model=list[TuitionWithContact | TuitionPublic])
def my_posts(db: DbSession, guardian: CurrentGuardian):
    stmt = (
        select(TuitionPost)
        .options(*_loaded())
        .where(TuitionPost.guardian_id == guardian.user_id)
        .order_by(TuitionPost.created_at.desc())
    )
    posts = db.scalars(stmt).unique().all()
    return serialise_posts(db, posts, guardian.user)


@router.get("/saved", response_model=list[TuitionWithContact | TuitionPublic])
def saved_tuitions(db: DbSession, tutor: CurrentTutor):
    # Queried rather than walked off `tutor.saved`, so the posts arrive with
    # their students, area and guardian already loaded.
    stmt = (
        select(TuitionPost)
        .options(*_loaded())
        .join(saved_posts, saved_posts.c.post_id == TuitionPost.id)
        .where(saved_posts.c.tutor_id == tutor.user_id)
        .order_by(TuitionPost.created_at.desc())
    )
    posts = db.scalars(stmt).unique().all()
    return serialise_posts(db, posts, tutor.user)


# The union returns the richer shape only when the viewer has earned it.
@router.get("/{post_id}", response_model=TuitionWithContact | TuitionPublic)
def get_tuition(post_id: int, db: DbSession, viewer: OptionalUser):
    post = (
        db.scalars(select(TuitionPost).options(*_loaded()).where(TuitionPost.id == post_id))
        .unique()
        .first()
    )
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such tuition")
    return serialise_posts(db, [post], viewer)[0]


@router.post("", response_model=TuitionPublic, status_code=status.HTTP_201_CREATED)
def create_tuition(body: TuitionCreate, db: DbSession, guardian: CurrentGuardian):
    # Every subject across every student is resolved in one query rather than
    # one per name — a four-subject post was four sequential round trips.
    subjects = get_or_create_subjects(
        db, [name for s in body.students for name in s.subjects]
    )
    by_name = {subject.name.lower(): subject for subject in subjects}

    post = TuitionPost(
        code=next_post_code(db),
        # Assigning the relationship, not just the id, means `post.guardian`
        # is already in memory when the response is built.
        guardian=guardian,
        area=get_or_create_area(db, body.area),
        address=body.address,
        days=body.days,
        duration_hours=body.duration_hours,
        time_of_day=body.time_of_day,
        budget=body.budget,
        contact_phone=body.contact_phone,
        gender_pref=body.gender_pref,
        note=body.note,
    )
    for s in body.students:
        post.students.append(
            Student(
                class_label=s.class_label,
                curriculum=s.curriculum,
                medium=s.medium,
                gender=s.gender,
                # De-duplicated: "Physics" twice — or "Physics" and "physics" —
                # put the same row in the association table twice, and the
                # primary key turned that into a 500.
                subjects=list(
                    {by_name[n.strip().lower()].id: by_name[n.strip().lower()]
                     for n in s.subjects if n.strip()}.values()
                ),
            )
        )

    db.add(post)
    db.commit()
    # No refresh: `status` and `created_at` come back from the INSERT's
    # RETURNING clause, and every relationship the response needs was built
    # here, so re-reading the row would only cost round trips.
    return serialise_posts(db, [post], guardian.user)[0]


@router.post("/{post_id}/save", status_code=status.HTTP_204_NO_CONTENT)
def save_tuition(post_id: int, db: DbSession, tutor: CurrentTutor):
    # Existence is checked with a bare id select, and the bookmark is written
    # straight to the association table. Going through `tutor.saved` loaded
    # every post the tutor had ever saved just to add one row.
    exists = db.scalar(select(TuitionPost.id).where(TuitionPost.id == post_id))
    if exists is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such tuition")
    add_saved(db, tutor.user_id, post_id)
    db.commit()


@router.delete("/{post_id}/save", status_code=status.HTTP_204_NO_CONTENT)
def unsave_tuition(post_id: int, db: DbSession, tutor: CurrentTutor):
    # Deleting a row that is not there is already a no-op, so removing a
    # bookmark is a single statement with nothing to read first.
    remove_saved(db, tutor.user_id, post_id)
    db.commit()
