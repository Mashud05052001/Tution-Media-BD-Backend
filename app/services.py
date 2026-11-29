"""Helpers shared by the routers: lookups, code generation, serialisation.

The rule that governs this module: **the number of queries must not grow with
the number of rows being returned.** Every round trip to Neon costs roughly
200ms from the API's region, so a per-post query is not a small inefficiency —
thirty of them is a six-second page. Anything that needs per-post data takes it
from a `PostView` built once, in bulk, before serialisation starts.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from collections.abc import Iterable, Sequence

from sqlalchemy import and_, exists, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, aliased, joinedload

from app.models import (
    Area,
    Bid,
    BidStatus,
    Conversation,
    GuardianProfile,
    Message,
    Role,
    Student,
    Subject,
    TuitionPost,
    TutorProfile,
    User,
    saved_posts,
)
from app.schemas import (
    BidOut,
    PartyOut,
    StudentOut,
    ThreadOut,
    TuitionPublic,
    TuitionWithContact,
)


def post_load_options():
    """Eager-load everything `serialise_post` touches.

    Everything rides along on the main query as joins, students and their
    subjects included. Those were selectinloads, which cost a round trip per
    level — two extra on every post list — and from the deployed API a round
    trip is ~0.4s. A post has a handful of students with a handful of
    subjects, so joining them multiplies rows by a small number, which is far
    cheaper than the trips. Callers must keep `.unique()` on the result, which
    joining against a collection requires.

    Lives here rather than in a router because two routers serve posts and they
    must load them identically; a missing option does not fail, it just quietly
    becomes a query per post.
    """
    return (
        joinedload(TuitionPost.students).joinedload(Student.subjects),
        joinedload(TuitionPost.area),
        joinedload(TuitionPost.guardian).joinedload(GuardianProfile.user),
    )


def get_or_create_area(db: Session, name: str) -> Area:
    """Guardians can type an area we have not seen, so the list grows."""
    return get_or_create_areas(db, [name])[0]


def get_or_create_areas(db: Session, names: Sequence[str]) -> list[Area]:
    """Batch form: one SELECT for every name, whatever the count.

    Resolving a tutor's five areas used to be five sequential round trips.
    Order is preserved so callers can assign the result straight to a
    relationship.
    """
    return _get_or_create_named(db, Area, names)


def get_or_create_subjects(db: Session, names: Sequence[str]) -> list[Subject]:
    """Same for subjects — the picker accepts anything typed."""
    return _get_or_create_named(db, Subject, names)


def _get_or_create_named(db: Session, model, names: Sequence[str]) -> list:
    """Resolve names to rows of `model`, inserting the ones we have not seen.

    Matching is case-insensitive, and the first spelling of a duplicate wins,
    so ["Physics", "physics"] creates one row and returns it twice.
    """
    wanted: dict[str, str] = {}
    for raw in names:
        clean = raw.strip()
        if clean:
            wanted.setdefault(clean.lower(), clean)

    if not wanted:
        return []

    rows = db.scalars(
        select(model).where(func.lower(model.name).in_(wanted.keys()))
    ).all()
    found = {row.name.lower(): row for row in rows}

    missing = [original for key, original in wanted.items() if key not in found]
    if missing:
        for original in missing:
            row = model(name=original)
            db.add(row)
            found[original.lower()] = row
        # One flush for the whole batch rather than one per name.
        db.flush()

    # De-duplicated, but in the order the caller asked for.
    out, seen = [], set()
    for raw in names:
        key = raw.strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append(found[key])
    return out


def next_post_code(db: Session) -> str:
    """Human-facing reference shown on every card: TB-4821.

    Ten candidates are checked in a single query rather than one query per
    attempt, so allocating a code costs one round trip instead of up to ten.
    """
    for _ in range(3):
        candidates = {f"TB-{secrets.randbelow(9000) + 1000}" for _ in range(10)}
        taken = set(
            db.scalars(
                select(TuitionPost.code).where(TuitionPost.code.in_(candidates))
            ).all()
        )
        free = candidates - taken
        if free:
            return next(iter(free))
    raise RuntimeError("Could not allocate a post code")


@dataclass
class PostView:
    """Per-viewer data for a set of posts, fetched in bulk up front.

    Built by `build_post_view`; consumed by `serialise_post`. Holding it in one
    object is what keeps serialisation query-free — and therefore what keeps a
    thirty-post board a constant number of round trips.
    """

    viewer: User | None = None
    bid_counts: dict[int, int] = field(default_factory=dict)
    saved_ids: set[int] = field(default_factory=set)
    my_bids: dict[int, Bid] = field(default_factory=dict)

    def may_see_contact(self, post: TuitionPost) -> bool:
        """The product's core privacy rule.

        A guardian's number is visible to the guardian themselves, and to the
        one tutor whose bid they accepted. Nobody else, ever.

        Unchanged in effect from the query it replaces — the accepted bid is
        read from `my_bids`, which was loaded for this viewer only.
        """
        if self.viewer is None:
            return False
        if self.viewer.id == post.guardian_id:
            return True
        bid = self.my_bids.get(post.id)
        return bid is not None and bid.status is BidStatus.accepted


def build_post_view(
    db: Session,
    posts: Iterable[TuitionPost],
    viewer: User | None = None,
) -> PostView:
    """Collect everything `serialise_post` needs, in one query.

    Previously each post cost five: a bid count, the viewer's tutor profile,
    that profile's saved list, the viewer's bid, and the accepted-bid check for
    the contact rule. For a signed-in tutor on a thirty-post board that was
    ~150 round trips. Then it was three, one per fact. Now it is one: per post,
    the bid count and whether this tutor saved it as subqueries, and this
    tutor's own bid as an outer join — at most one row, which uq_bid_post_tutor
    guarantees.
    """
    ids = [p.id for p in posts]
    view = PostView(viewer=viewer)
    if not ids:
        return view

    bid_count = (
        select(func.count(Bid.id))
        .where(Bid.post_id == TuitionPost.id)
        .correlate(TuitionPost)
        .scalar_subquery()
    )

    # Only a tutor can save a post or hold a bid, so anyone else gets the
    # counts alone.
    if viewer is None or viewer.role is not Role.tutor:
        counts = db.execute(
            select(TuitionPost.id, bid_count).where(TuitionPost.id.in_(ids))
        ).all()
        view.bid_counts = {post_id: n for post_id, n in counts if n}
        return view

    mine = aliased(Bid)
    saved = exists().where(
        saved_posts.c.tutor_id == viewer.id,
        saved_posts.c.post_id == TuitionPost.id,
    )
    rows = db.execute(
        select(TuitionPost.id, bid_count, saved, mine)
        .outerjoin(mine, and_(mine.post_id == TuitionPost.id, mine.tutor_id == viewer.id))
        .where(TuitionPost.id.in_(ids))
    ).all()
    for post_id, n, is_saved_post, bid in rows:
        if n:
            view.bid_counts[post_id] = n
        if is_saved_post:
            view.saved_ids.add(post_id)
        if bid is not None:
            view.my_bids[post_id] = bid

    return view


def serialise_post(
    post: TuitionPost,
    view: PostView,
) -> TuitionPublic | TuitionWithContact:
    """Build the response for one post. Issues no queries.

    Returns TuitionWithContact only when the viewer has earned it — and
    TuitionPublic has no phone field at all, so the value cannot slip through
    by accident.

    Every attribute touched here is either a column on `post` or a relationship
    eager-loaded by the caller's `_loaded()`. Reaching for anything else would
    silently reintroduce a per-post query.
    """
    students = [
        StudentOut(
            id=s.id,
            class_label=s.class_label,
            curriculum=s.curriculum,
            medium=s.medium,
            gender=s.gender,
            subjects=sorted(sub.name for sub in s.subjects),
        )
        for s in post.students
    ]

    my_bid = view.my_bids.get(post.id)

    common = dict(
        id=post.id,
        code=post.code,
        area=post.area.name,
        address=post.address,
        students=students,
        days=post.days,
        duration_hours=float(post.duration_hours),
        time_of_day=post.time_of_day,
        budget=post.budget,
        gender_pref=post.gender_pref,
        note=post.note,
        status=post.status,
        created_at=post.created_at,
        bid_count=view.bid_counts.get(post.id, 0),
        guardian_name=post.guardian.user.full_name,
        saved=post.id in view.saved_ids,
        my_bid=BidOut.model_validate(my_bid) if my_bid else None,
    )

    if view.may_see_contact(post):
        # The post's own number wins; the account's is the fallback for posts
        # made before the field existed.
        return TuitionWithContact(
            **common, guardian_phone=post.contact_phone or post.guardian.user.phone
        )
    return TuitionPublic(**common)


def serialise_posts(
    db: Session,
    posts: Sequence[TuitionPost],
    viewer: User | None = None,
) -> list[TuitionPublic | TuitionWithContact]:
    """Serialise a whole page of posts in a constant number of queries."""
    view = build_post_view(db, posts, viewer)
    return [serialise_post(p, view) for p in posts]


def is_saved(db: Session, tutor_id: int, post_id: int) -> bool:
    """Whether one post is on one tutor's saved list.

    A direct row check on the association table, so toggling a bookmark does
    not load every post the tutor has ever saved.
    """
    return (
        db.scalar(
            select(saved_posts.c.post_id).where(
                saved_posts.c.tutor_id == tutor_id,
                saved_posts.c.post_id == post_id,
            )
        )
        is not None
    )


def add_saved(db: Session, tutor_id: int, post_id: int) -> None:
    """Insert the bookmark, ignoring a double-click that already saved it."""
    db.execute(
        pg_insert(saved_posts)
        .values(tutor_id=tutor_id, post_id=post_id)
        .on_conflict_do_nothing()
    )


def remove_saved(db: Session, tutor_id: int, post_id: int) -> None:
    db.execute(
        saved_posts.delete().where(
            saved_posts.c.tutor_id == tutor_id,
            saved_posts.c.post_id == post_id,
        )
    )


# --------------------------------------------------------------------------
# messaging
# --------------------------------------------------------------------------


def post_title(post: TuitionPost) -> str:
    """"Class 9 + Class 5 · Uposhohor" — one line that identifies a post.

    Built here rather than per screen so a thread list, an engagement card and
    a notification all name the same post the same way.
    """
    classes = " + ".join(s.class_label for s in post.students) or "Tuition"
    return f"{classes} · {post.area.name}"


def thread_load_options():
    """Everything `serialise_threads` touches, eager-loaded.

    Same rule as posts: a thread list must not cost a query per thread.
    """
    return (
        joinedload(Conversation.post).joinedload(TuitionPost.area),
        joinedload(Conversation.post).joinedload(TuitionPost.students),
        joinedload(Conversation.guardian).joinedload(GuardianProfile.user),
        joinedload(Conversation.guardian).joinedload(GuardianProfile.area),
        joinedload(Conversation.tutor).joinedload(TutorProfile.user),
    )


def accepted_bids_for(
    db: Session, pairs: Sequence[tuple[int, int]]
) -> dict[tuple[int, int], Bid]:
    """The accepted bid, if any, for each (post_id, tutor_id) pair.

    One query for the whole set — the alternative is a lookup per thread, and
    every thread in the list needs the answer twice over (the "Hired" badge
    and the contact rule both hang off it).
    """
    if not pairs:
        return {}
    rows = db.scalars(
        select(Bid).where(
            tuple_(Bid.post_id, Bid.tutor_id).in_(list(set(pairs))),
            Bid.status == BidStatus.accepted,
        )
    ).all()
    return {(b.post_id, b.tutor_id): b for b in rows}


def unread_counts(
    db: Session, thread_ids: Sequence[int], reader_id: int
) -> dict[int, int]:
    """How many messages in each thread this reader has not opened.

    Messages they sent themselves are excluded — a thread is never unread
    because of your own words.
    """
    if not thread_ids:
        return {}
    rows = db.execute(
        select(Message.conversation_id, func.count(Message.id))
        .where(
            Message.conversation_id.in_(thread_ids),
            Message.sender_id != reader_id,
            Message.read_at.is_(None),
        )
        .group_by(Message.conversation_id)
    ).all()
    return {thread_id: n for thread_id, n in rows}


def last_messages(db: Session, thread_ids: Sequence[int]) -> dict[int, Message]:
    """The newest message in each thread, in one query.

    DISTINCT ON is Postgres-only, which this app already is; the alternative
    is a correlated subquery per thread.
    """
    if not thread_ids:
        return {}
    stmt = (
        select(Message)
        .where(Message.conversation_id.in_(thread_ids))
        .distinct(Message.conversation_id)
        .order_by(Message.conversation_id, Message.created_at.desc())
    )
    return {m.conversation_id: m for m in db.scalars(stmt)}


def party_of(
    conversation: Conversation, *, side: Role, hired: bool
) -> PartyOut:
    """One side of a thread, with the contact rule applied.

    `hired` is the whole of that rule: a number crosses between these two
    people only once a bid between them has been accepted. It is passed in
    rather than looked up, so the caller can resolve it in bulk.
    """
    if side is Role.tutor:
        tutor = conversation.tutor
        return PartyOut(
            id=tutor.user_id,
            name=tutor.user.full_name,
            role=Role.tutor,
            subtitle=tutor.institution,
            phone=tutor.user.phone if hired else None,
        )
    guardian = conversation.guardian
    # A thread belongs to one post, so the number for that post is the right
    # one to show — same rule as the board.
    phone = conversation.post.contact_phone or guardian.user.phone
    return PartyOut(
        id=guardian.user_id,
        name=guardian.user.full_name,
        role=Role.guardian,
        subtitle=guardian.area.name if guardian.area else conversation.post.area.name,
        phone=phone if hired else None,
    )


def serialise_threads(
    db: Session, conversations: Sequence[Conversation], viewer: User
) -> list[ThreadOut]:
    """A reader's thread list, in a constant number of queries."""
    if not conversations:
        return []

    ids = [c.id for c in conversations]
    unread = unread_counts(db, ids, viewer.id)
    latest = last_messages(db, ids)
    accepted = accepted_bids_for(db, [(c.post_id, c.tutor_id) for c in conversations])

    # The reader sees the *other* seat.
    other_side = Role.guardian if viewer.role is Role.tutor else Role.tutor

    out = []
    for c in conversations:
        hired = (c.post_id, c.tutor_id) in accepted
        message = latest.get(c.id)
        out.append(
            ThreadOut(
                id=c.id,
                post_id=c.post_id,
                post_code=c.post.code,
                post_title=post_title(c.post),
                other=party_of(c, side=other_side, hired=hired),
                last_message=message.body if message else None,
                last_message_at=c.last_message_at,
                unread=unread.get(c.id, 0),
                hired=hired,
            )
        )
    return out
