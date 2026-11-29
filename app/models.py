"""
Schema for TuitionBD.

Mirrors frontend/src/shared/types.ts. The one structural rule worth stating
up front: a post has *many students*, each with their own class, curriculum
and subjects — siblings are frequently in different classes, so those fields
belong per student rather than per post.
"""

from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Table,
    Column,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


# --------------------------------------------------------------------------
# enums — values match the string unions in shared/types.ts
# --------------------------------------------------------------------------


class Role(str, enum.Enum):
    guardian = "guardian"
    tutor = "tutor"


class Curriculum(str, enum.Enum):
    bangla = "bangla"
    english = "english"
    british = "british"
    madrasha = "madrasha"


class TimeOfDay(str, enum.Enum):
    morning = "morning"
    afternoon = "afternoon"
    evening = "evening"
    night = "night"


class GenderPref(str, enum.Enum):
    any = "any"
    male = "male"
    female = "female"


class StudentGender(str, enum.Enum):
    boy = "boy"
    girl = "girl"


class PostStatus(str, enum.Enum):
    open = "open"
    reviewing = "reviewing"
    filled = "filled"


class BidStatus(str, enum.Enum):
    pending = "pending"
    shortlisted = "shortlisted"
    accepted = "accepted"
    declined = "declined"


class Weekday(str, enum.Enum):
    """Saturday-first, as the week runs in Bangladesh."""

    sat = "sat"
    sun = "sun"
    mon = "mon"
    tue = "tue"
    wed = "wed"
    thu = "thu"
    fri = "fri"


class DocumentKind(str, enum.Enum):
    national_id = "national_id"
    student_id = "student_id"
    certificate = "certificate"


class DocumentStatus(str, enum.Enum):
    pending = "pending"
    verified = "verified"
    rejected = "rejected"


class NotificationKind(str, enum.Enum):
    """What a bell row is about.

    Stored rather than inferred from the wording, because the client needs it
    to decide where the row leads: a decision on a bid belongs on Updates, a
    new bid belongs on that post's bid list, and a message belongs in its
    thread. Parsing the title to work that out would break the first time
    someone reworded it.
    """

    bid_placed = "bid_placed"
    bid_shortlisted = "bid_shortlisted"
    bid_accepted = "bid_accepted"
    bid_declined = "bid_declined"
    message = "message"
    review = "review"


def _enum(py_enum: type[enum.Enum], name: str) -> Enum:
    """Store the value ('bangla'), not the member name, so the column reads
    the same as the TypeScript union."""
    return Enum(py_enum, name=name, values_callable=lambda e: [m.value for m in e])


# --------------------------------------------------------------------------
# association tables
# --------------------------------------------------------------------------

student_subjects = Table(
    "student_subjects",
    Base.metadata,
    Column("student_id", ForeignKey("students.id", ondelete="CASCADE"), primary_key=True),
    Column("subject_id", ForeignKey("subjects.id", ondelete="CASCADE"), primary_key=True),
)

tutor_subjects = Table(
    "tutor_subjects",
    Base.metadata,
    Column("tutor_id", ForeignKey("tutor_profiles.user_id", ondelete="CASCADE"), primary_key=True),
    Column("subject_id", ForeignKey("subjects.id", ondelete="CASCADE"), primary_key=True),
)

tutor_areas = Table(
    "tutor_areas",
    Base.metadata,
    Column("tutor_id", ForeignKey("tutor_profiles.user_id", ondelete="CASCADE"), primary_key=True),
    Column("area_id", ForeignKey("areas.id", ondelete="CASCADE"), primary_key=True),
)

saved_posts = Table(
    "saved_posts",
    Base.metadata,
    Column("tutor_id", ForeignKey("tutor_profiles.user_id", ondelete="CASCADE"), primary_key=True),
    Column("post_id", ForeignKey("tuition_posts.id", ondelete="CASCADE"), primary_key=True),
)


# --------------------------------------------------------------------------
# lookups
# --------------------------------------------------------------------------


class Area(Base):
    __tablename__ = "areas"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)


class Subject(Base):
    """Seeded from SUBJECT_OPTIONS, but guardians and tutors can type their
    own — so this grows rather than being a closed list."""

    __tablename__ = "subjects"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)


# --------------------------------------------------------------------------
# people
# --------------------------------------------------------------------------


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    # +880 numbers, stored without formatting: 01712345678. A contact detail
    # rather than a credential — sign-in is Google only — so it is null until
    # its owner fills it in, and it is what an accepted tutor is shown.
    # Not unique: it stopped being an identity when sign-in became Google
    # only, and two people in one household may share a number.
    phone: Mapped[str | None] = mapped_column(String(14), index=True)
    # Google's stable per-user id. Accounts are keyed on this rather than on
    # the email address, because an address can be reassigned and the one we
    # store on a phone-signup account was never verified.
    google_sub: Mapped[str | None] = mapped_column(String(64), unique=True, index=True)
    role: Mapped[Role] = mapped_column(_enum(Role, "role"))
    full_name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str | None] = mapped_column(String(160))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    guardian: Mapped[GuardianProfile | None] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    tutor: Mapped[TutorProfile | None] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    documents: Mapped[list[Document]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    notifications: Mapped[list[Notification]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class GuardianProfile(Base):
    __tablename__ = "guardian_profiles"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    area_id: Mapped[int | None] = mapped_column(ForeignKey("areas.id"))
    # Pre-fills the address field when posting a tuition.
    default_address: Mapped[str | None] = mapped_column(String(255))
    preferred_language: Mapped[str | None] = mapped_column(String(20))

    user: Mapped[User] = relationship(back_populates="guardian")
    area: Mapped[Area | None] = relationship()
    posts: Mapped[list[TuitionPost]] = relationship(
        back_populates="guardian", cascade="all, delete-orphan"
    )


class TutorProfile(Base):
    __tablename__ = "tutor_profiles"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    institution: Mapped[str | None] = mapped_column(String(160))
    experience_years: Mapped[int | None] = mapped_column(Integer)
    bio: Mapped[str | None] = mapped_column(Text)
    gender: Mapped[GenderPref | None] = mapped_column(_enum(GenderPref, "tutor_gender"))
    rate_from: Mapped[int | None] = mapped_column(Integer)
    rate_to: Mapped[int | None] = mapped_column(Integer)
    travel_km: Mapped[int | None] = mapped_column(Integer)
    # Which weekdays the tutor is free — the tutor-side mirror of a post's days.
    free_days: Mapped[list[Weekday] | None] = mapped_column(
        ARRAY(_enum(Weekday, "weekday"))
    )
    times_of_day: Mapped[list[TimeOfDay] | None] = mapped_column(
        ARRAY(_enum(TimeOfDay, "time_of_day"))
    )
    # Class labels are free text on a post ("Class 9", "HSC 1st Year"), so the
    # tutor's side stores them the same way rather than as a lookup table.
    classes: Mapped[list[str] | None] = mapped_column(ARRAY(String(40)))
    curricula: Mapped[list[Curriculum] | None] = mapped_column(
        ARRAY(_enum(Curriculum, "curriculum"))
    )
    rating: Mapped[float | None] = mapped_column(Numeric(2, 1))
    review_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))

    user: Mapped[User] = relationship(back_populates="tutor")
    subjects: Mapped[list[Subject]] = relationship(secondary=tutor_subjects)
    areas: Mapped[list[Area]] = relationship(secondary=tutor_areas)
    bids: Mapped[list[Bid]] = relationship(
        back_populates="tutor", cascade="all, delete-orphan"
    )
    # `rating` and `review_count` above are the rolled-up form of these, kept
    # on the profile so a board of thirty bids does not aggregate per tutor.
    reviews: Mapped[list[Review]] = relationship(
        back_populates="tutor", cascade="all, delete-orphan"
    )
    saved: Mapped[list[TuitionPost]] = relationship(secondary=saved_posts)

    __table_args__ = (
        CheckConstraint("rate_to IS NULL OR rate_from IS NULL OR rate_to >= rate_from",
                        name="ck_tutor_rate_range"),
    )


# --------------------------------------------------------------------------
# tuitions
# --------------------------------------------------------------------------


class TuitionPost(Base):
    __tablename__ = "tuition_posts"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Human-facing reference shown on every card: TB-4821
    code: Mapped[str] = mapped_column(String(12), unique=True, index=True)
    guardian_id: Mapped[int] = mapped_column(
        ForeignKey("guardian_profiles.user_id", ondelete="CASCADE"), index=True
    )
    area_id: Mapped[int] = mapped_column(ForeignKey("areas.id"), index=True)
    # Street-level, so a tutor can judge the commute before bidding.
    address: Mapped[str] = mapped_column(String(255))
    days: Mapped[list[Weekday]] = mapped_column(ARRAY(_enum(Weekday, "weekday")))
    duration_hours: Mapped[float] = mapped_column(Numeric(3, 1))
    time_of_day: Mapped[TimeOfDay] = mapped_column(_enum(TimeOfDay, "time_of_day"))
    budget: Mapped[int] = mapped_column(Integer)
    # The number the hired tutor is given, asked for on the post itself.
    #
    # Per post rather than per account: a guardian may want a different contact
    # on different tuitions, and an account created through Google carries no
    # number at all until someone fills one in — which left the one tutor who
    # had earned it with nothing to call. Nullable only for posts made before
    # the field existed; those still fall back to the account.
    contact_phone: Mapped[str | None] = mapped_column(String(14))
    gender_pref: Mapped[GenderPref] = mapped_column(_enum(GenderPref, "gender_pref"))
    note: Mapped[str | None] = mapped_column(Text)
    status: Mapped[PostStatus] = mapped_column(
        _enum(PostStatus, "post_status"), server_default=text("'open'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )

    guardian: Mapped[GuardianProfile] = relationship(back_populates="posts")
    area: Mapped[Area] = relationship()
    students: Mapped[list[Student]] = relationship(
        back_populates="post", cascade="all, delete-orphan"
    )
    bids: Mapped[list[Bid]] = relationship(
        back_populates="post", cascade="all, delete-orphan"
    )

    # One tuple, not two. A second __table_args__ assignment silently replaced
    # the first, so both CHECK constraints below were never declared to
    # SQLAlchemy and never reached the database.
    __table_args__ = (
        CheckConstraint("budget > 0", name="ck_post_budget_positive"),
        CheckConstraint("cardinality(days) > 0", name="ck_post_has_days"),
        # The board never shows a hired post, so index only the rows it can
        # return, in the order it returns them. Measured at 40k posts:
        # filtered board 0.563ms -> 0.246ms.
        Index(
            "ix_posts_open_created",
            created_at.desc(),
            postgresql_where=text("status <> 'filled'"),
        ),
    )


class Student(Base):
    """One child in a post. Siblings sit in different classes on different
    curricula, so these fields are per student, not per post."""

    __tablename__ = "students"

    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(
        ForeignKey("tuition_posts.id", ondelete="CASCADE"), index=True
    )
    class_label: Mapped[str] = mapped_column(String(40))
    curriculum: Mapped[Curriculum] = mapped_column(_enum(Curriculum, "curriculum"))
    medium: Mapped[str] = mapped_column(String(20))
    gender: Mapped[StudentGender] = mapped_column(_enum(StudentGender, "student_gender"))

    post: Mapped[TuitionPost] = relationship(back_populates="students")
    subjects: Mapped[list[Subject]] = relationship(secondary=student_subjects)


class Bid(Base):
    __tablename__ = "bids"

    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(
        ForeignKey("tuition_posts.id", ondelete="CASCADE"), index=True
    )
    tutor_id: Mapped[int] = mapped_column(
        ForeignKey("tutor_profiles.user_id", ondelete="CASCADE"), index=True
    )
    amount: Mapped[int] = mapped_column(Integer)
    message: Mapped[str | None] = mapped_column(Text)
    status: Mapped[BidStatus] = mapped_column(
        _enum(BidStatus, "bid_status"), server_default=text("'pending'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # When the guardian last ruled on this bid. `created_at` answers "when did
    # the tutor bid", which is a different question: an Updates feed that
    # ordered hires by it would put a week-old bid accepted this morning below
    # a bid placed yesterday.
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # How many times this tutor has bid on this post. Re-bidding updates the
    # row rather than adding one, so without a counter the second attempt is
    # indistinguishable from the first — and the first is the free one.
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    # Set when a rebid has been paid for, cleared when that bid is placed.
    # A timestamp rather than a flag so there is something to reconcile a
    # payment against, and consumed on use so paying twice in a row cannot
    # bank a spare attempt.
    rebid_paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    post: Mapped[TuitionPost] = relationship(back_populates="bids")
    tutor: Mapped[TutorProfile] = relationship(back_populates="bids")

    __table_args__ = (
        # A tutor bids once per post; re-bidding updates the row.
        UniqueConstraint("post_id", "tutor_id", name="uq_bid_post_tutor"),
        CheckConstraint("amount > 0", name="ck_bid_amount_positive"),
        # At most one accepted bid per post. A partial unique index enforces
        # this in the database, so two concurrent accepts cannot both win.
        Index(
            "uq_one_accepted_bid_per_post",
            "post_id",
            unique=True,
            postgresql_where=text("status = 'accepted'"),
        ),
    )


class Review(Base):
    """A guardian's rating of the tutor they hired, for one tuition.

    Keyed on the post, not on the pair of people: a guardian who hires the
    same tutor for a second child is rating a second job, and should not have
    the first rating silently overwritten by it.

    Only the guardian who owns the post may write one, and only once a bid on
    it has been accepted — a rating from someone who never studied with the
    tutor is worth less than no rating at all on a board this small.
    """

    __tablename__ = "reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(
        ForeignKey("tuition_posts.id", ondelete="CASCADE"), index=True
    )
    tutor_id: Mapped[int] = mapped_column(
        ForeignKey("tutor_profiles.user_id", ondelete="CASCADE"), index=True
    )
    guardian_id: Mapped[int] = mapped_column(
        ForeignKey("guardian_profiles.user_id", ondelete="CASCADE"), index=True
    )
    rating: Mapped[int] = mapped_column(Integer)
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Touched when a guardian changes their mind. Kept separate from
    # created_at so "rated in October, edited in December" stays readable.
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    post: Mapped[TuitionPost] = relationship()
    tutor: Mapped[TutorProfile] = relationship(back_populates="reviews")

    __table_args__ = (
        # One rating per tuition from its guardian; a second write edits it.
        UniqueConstraint("post_id", "guardian_id", name="uq_review_post_guardian"),
        CheckConstraint("rating BETWEEN 1 AND 5", name="ck_review_rating_range"),
    )


# --------------------------------------------------------------------------
# messaging
# --------------------------------------------------------------------------


class Conversation(Base):
    """One thread between a guardian and a tutor, about one post.

    Hung off the post rather than off the pair of people, because the same
    tutor can bid on two of the same guardian's posts and those are two
    different conversations — "when can you start?" means something different
    in each. `guardian_id` is denormalised from the post so the thread list
    can be read with one indexed predicate per role instead of a join.
    """

    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(
        ForeignKey("tuition_posts.id", ondelete="CASCADE"), index=True
    )
    guardian_id: Mapped[int] = mapped_column(
        ForeignKey("guardian_profiles.user_id", ondelete="CASCADE"), index=True
    )
    tutor_id: Mapped[int] = mapped_column(
        ForeignKey("tutor_profiles.user_id", ondelete="CASCADE"), index=True
    )
    # Touched on every send. The thread list orders by it, so keeping it here
    # saves a MAX(created_at) over messages per thread on every read.
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    post: Mapped[TuitionPost] = relationship()
    guardian: Mapped[GuardianProfile] = relationship()
    tutor: Mapped[TutorProfile] = relationship()
    messages: Mapped[list[Message]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="Message.created_at",
    )

    __table_args__ = (
        # One thread per tutor per post — opening a chat twice must land in
        # the same place, from either side.
        UniqueConstraint("post_id", "tutor_id", name="uq_thread_post_tutor"),
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    sender_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    body: Mapped[str] = mapped_column(Text)
    # When the *other* party read it. Null on anything they have not opened,
    # which is what the unread count and the tick in the bubble both read.
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    conversation: Mapped[Conversation] = relationship(back_populates="messages")
    sender: Mapped[User] = relationship()

    __table_args__ = (
        # A thread is always read oldest-first for one conversation; the
        # unread count filters the same rows on read_at.
        Index("ix_messages_thread_created", "conversation_id", "created_at"),
    )


# --------------------------------------------------------------------------
# verification and notifications
# --------------------------------------------------------------------------


class Document(Base):
    """Uploaded ID scans. The bytes live in the Neon `id-card` bucket; only
    the object key is stored here."""

    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[DocumentKind] = mapped_column(_enum(DocumentKind, "document_kind"))
    bucket: Mapped[str] = mapped_column(String(40))
    object_key: Mapped[str] = mapped_column(String(255))
    status: Mapped[DocumentStatus] = mapped_column(
        _enum(DocumentStatus, "document_status"), server_default=text("'pending'")
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    user: Mapped[User] = relationship(back_populates="documents")


class BannedIp(Base):
    """An address refused at the door.

    Kept in the database rather than in memory so a ban outlives a restart and
    every instance honours it. `expires_at` is what makes a ban temporary — the
    middleware deletes rows once they lapse, so an address that behaves is not
    punished forever.
    """

    __tablename__ = "banned_ips"

    # IPv6 needs 45 characters; the address itself is the key, since one
    # address has at most one ban.
    ip: Mapped[str] = mapped_column(String(45), primary_key=True)
    reason: Mapped[str] = mapped_column(String(200))
    hits: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(200))
    meta: Mapped[str | None] = mapped_column(String(200))
    # What the row is about, so the bell can take someone to it. Nullable
    # because rows written before this column existed have no target, and
    # because a future notification need not be about a post at all; the client
    # renders those as plain text rather than a link. Cleared rather than
    # orphaned if the post goes.
    post_id: Mapped[int | None] = mapped_column(
        ForeignKey("tuition_posts.id", ondelete="SET NULL")
    )
    # Which kind of event this was, so the client can route it. Nullable for
    # the same reason as post_id: rows written before the column existed say
    # nothing about themselves, and those fall back to the post.
    kind: Mapped[NotificationKind | None] = mapped_column(
        _enum(NotificationKind, "notification_kind")
    )
    # Set on a message notification, so the bell opens the thread itself
    # rather than the post it hangs off.
    thread_id: Mapped[int | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )

    user: Mapped[User] = relationship(back_populates="notifications")

    __table_args__ = (
        # The bell reads one user's rows newest-first. Measured at 60k rows
        # across 86 users: 0.488ms -> 0.125ms against the two single-column
        # indexes this replaces in the planner's choice.
        Index("ix_notifications_user_created", "user_id", created_at.desc()),
    )


