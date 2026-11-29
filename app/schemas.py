"""
Request and response shapes.

The important pair here is TuitionPublic / TuitionWithContact. FastAPI strips
anything not declared on the response model, so a guardian's phone number
cannot leak by forgetting a condition — the field simply is not on the model
a browsing tutor receives.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from app.config import get_settings
from app.security import normalise_phone
from app.models import (
    BidStatus,
    Curriculum,
    GenderPref,
    NotificationKind,
    PostStatus,
    Role,
    StudentGender,
    TimeOfDay,
    Weekday,
)


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --------------------------------------------------------------------------
# auth
# --------------------------------------------------------------------------


class GoogleSignIn(BaseModel):
    """What the "Sign in with Google" button hands back.

    `credential` is the ID token Google signed. `role` is only consulted when
    the token belongs to nobody yet, since an existing account's role is not
    the caller's to change.
    """

    credential: str
    role: Role | None = None


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: Role
    user_id: int
    # True only on the response that created the account. The client uses it to
    # send a genuinely new person to set-up and everyone else to their own home
    # page — a question only the API can answer, since it is the one that knows
    # whether the row already existed.
    is_new: bool = False


class MeOut(ORMModel):
    id: int
    # Null on an account created through Google until its owner adds a number.
    phone: str | None
    full_name: str
    email: str | None
    role: Role
    created_at: datetime


# --------------------------------------------------------------------------
# students and tuitions
# --------------------------------------------------------------------------


def _optional_phone(raw: str | None) -> str | None:
    """A profile's phone: blank clears it, anything else must be a real number.

    The profile endpoints used to normalise and store whatever arrived, so
    "123" saved as "0123", and a long paste overflowed the 14-character
    column into a 500. Same rule as a post's contact number.
    """
    if raw is None or not raw.strip():
        return None
    phone = normalise_phone(raw)
    if len(phone) != 11 or not phone.startswith("01"):
        raise ValueError("Enter a Bangladeshi mobile number, like 01712345678")
    return phone


class StudentIn(BaseModel):
    class_label: str = Field(min_length=1, max_length=40)
    curriculum: Curriculum
    medium: str = Field(max_length=20)
    gender: StudentGender
    subjects: list[str] = Field(min_length=1)


class StudentOut(BaseModel):
    id: int
    class_label: str
    curriculum: Curriculum
    medium: str
    gender: StudentGender
    subjects: list[str]


class TuitionCreate(BaseModel):
    area: str = Field(min_length=1, max_length=80)
    address: str = Field(min_length=3, max_length=255)
    students: list[StudentIn] = Field(min_length=1)
    days: list[Weekday] = Field(min_length=1)
    duration_hours: float = Field(gt=0, le=8)
    time_of_day: TimeOfDay
    budget: int = Field(gt=0)
    # Required: a post whose winner cannot phone the guardian is a dead end,
    # and this is the moment the guardian is thinking about the tuition.
    contact_phone: str
    gender_pref: GenderPref = GenderPref.any
    note: str | None = Field(default=None, max_length=500)

    @field_validator("area")
    @classmethod
    def _area_named(cls, raw: str) -> str:
        # "   " passed min_length and created an area with no name.
        area = raw.strip()
        if not area:
            raise ValueError("Enter the area this tuition is in")
        return area

    @field_validator("contact_phone")
    @classmethod
    def _canonical_phone(cls, raw: str) -> str:
        """Store 01712345678, however it was typed, and refuse what is not one.

        Normalising here rather than in the router means every caller gets the
        same treatment and the column never holds two spellings of a number.
        """
        phone = normalise_phone(raw)
        if len(phone) != 11 or not phone.startswith("01"):
            raise ValueError("Enter a Bangladeshi mobile number, like 01712345678")
        return phone


class TuitionPublic(BaseModel):
    """What a browsing tutor sees. No guardian contact details."""

    id: int
    code: str
    area: str
    address: str
    students: list[StudentOut]
    days: list[Weekday]
    duration_hours: float
    time_of_day: TimeOfDay
    budget: int
    gender_pref: GenderPref
    note: str | None
    status: PostStatus
    created_at: datetime
    bid_count: int
    guardian_name: str
    # Per-viewer state, filled in for the signed-in tutor.
    saved: bool = False
    my_bid: BidOut | None = None


class TuitionWithContact(TuitionPublic):
    """Returned only to the tutor whose bid was accepted, and to the guardian
    who owns the post."""

    # Nullable because earning the right to see the number is a separate
    # question from one existing: an account created through Google has no
    # phone until its owner adds one in settings. Requiring a string here made
    # a guardian's own posts fail to serialise until they had filled it in,
    # which the browser then reported as a blocked request rather than a 500.
    guardian_phone: str | None


# --------------------------------------------------------------------------
# bids
# --------------------------------------------------------------------------


class BidCreate(BaseModel):
    amount: int = Field(gt=0)
    message: str | None = Field(default=None, max_length=240)


class BidOut(ORMModel):
    id: int
    post_id: int
    amount: int
    message: str | None
    status: BidStatus
    created_at: datetime
    # When the guardian last ruled on it. Null while a bid is still waiting,
    # which is what separates "placed three days ago, no answer" from
    # "turned down three days ago" on the tutor's own list.
    decided_at: datetime | None = None
    # How many bids this tutor has placed on this post. The first was free.
    attempts: int = 1
    # Held off the wire: the client never needs the timestamp, only whether a
    # fee is still owed, which `rebid_required` below answers.
    rebid_paid_at: datetime | None = Field(default=None, exclude=True)

    @computed_field
    @property
    def rebid_required(self) -> bool:
        """Whether bidding on this post again costs the tutor money.

        Only a declined bid is chargeable. Editing a bid nobody has ruled on
        is the tutor adjusting their own offer, not a second attempt, and
        charging for that would make every typo cost fifty taka.
        """
        return self.status is BidStatus.declined and self.rebid_paid_at is None

    @computed_field
    @property
    def rebid_fee(self) -> int:
        """Quoted on the bid itself so the button can name the price without
        the client holding a copy of the server's pricing."""
        return get_settings().rebid_fee


class ReviewIn(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=600)


class ReviewOut(ORMModel):
    id: int
    post_id: int
    tutor_id: int
    rating: int
    comment: str | None
    created_at: datetime
    updated_at: datetime | None = None
    # Filled in by the router. A tutor reading their own reviews sees who
    # wrote each one; that name is all they are shown of the guardian here.
    guardian_name: str | None = None


class TutorSummary(BaseModel):
    """The tutor as a guardian sees them while comparing bids."""

    id: int
    name: str
    institution: str | None
    experience_years: int | None
    rating: float | None
    review_count: int
    verified: bool
    subjects: list[str]
    # The mirror of the guardian-phone rule: filled in only once this bid has
    # been accepted, and null before that even though the column has a value.
    # A guardian who has hired someone needs to reach them from the screen
    # where they hired them, not only from the Updates page.
    #
    # Null after acceptance too when the tutor signed in with Google and has
    # never added a number, which is the common case for a new account.
    phone: str | None = None


class BidWithTutor(BaseModel):
    id: int
    amount: int
    message: str | None
    status: BidStatus
    created_at: datetime
    tutor: TutorSummary


# --------------------------------------------------------------------------
# profiles
# --------------------------------------------------------------------------


class TutorProfileIn(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    phone: str | None = Field(default=None, max_length=20)
    institution: str | None = None
    experience_years: int | None = Field(default=None, ge=0, le=60)
    bio: str | None = Field(default=None, max_length=600)
    gender: GenderPref | None = None
    rate_from: int | None = Field(default=None, gt=0)
    rate_to: int | None = Field(default=None, gt=0)
    travel_km: int | None = Field(default=None, ge=0)
    free_days: list[Weekday] | None = None
    times_of_day: list[TimeOfDay] | None = None
    classes: list[str] | None = None
    curricula: list[Curriculum] | None = None
    subjects: list[str] | None = None
    areas: list[str] | None = None

    @field_validator("phone")
    @classmethod
    def _phone_ok(cls, raw: str | None) -> str | None:
        return _optional_phone(raw)

    @model_validator(mode="after")
    def _rate_in_order(self):
        if self.rate_from and self.rate_to and self.rate_to < self.rate_from:
            raise ValueError("The top of the rate range must be at least the bottom")
        return self


class TutorProfileOut(BaseModel):
    user_id: int
    full_name: str
    phone: str | None
    institution: str | None
    experience_years: int | None
    bio: str | None
    gender: GenderPref | None
    rate_from: int | None
    rate_to: int | None
    travel_km: int | None
    free_days: list[Weekday]
    times_of_day: list[TimeOfDay]
    classes: list[str]
    curricula: list[Curriculum]
    rating: float | None
    review_count: int
    subjects: list[str]
    areas: list[str]


class GuardianProfileIn(BaseModel):
    # Not a credential any more — this is the number the accepted tutor gets.
    phone: str | None = Field(default=None, max_length=20)
    area: str | None = None
    default_address: str | None = Field(default=None, max_length=255)
    preferred_language: str | None = Field(default=None, max_length=20)
    email: str | None = None
    full_name: str | None = Field(default=None, min_length=2, max_length=120)

    @field_validator("phone")
    @classmethod
    def _phone_ok(cls, raw: str | None) -> str | None:
        return _optional_phone(raw)


class GuardianProfileOut(BaseModel):
    user_id: int
    full_name: str
    phone: str | None
    email: str | None
    area: str | None
    default_address: str | None
    preferred_language: str | None


# --------------------------------------------------------------------------
# notifications
# --------------------------------------------------------------------------


class NotificationOut(ORMModel):
    id: int
    title: str
    meta: str | None
    # The post this is about, so the bell can link to it. Null on rows that
    # predate the column, which the client shows as plain text.
    post_id: int | None = None
    # What happened, so the client can send the reader to the right screen
    # rather than guessing from the post alone.
    kind: NotificationKind | None = None
    thread_id: int | None = None
    read_at: datetime | None
    created_at: datetime


class UnreadCount(BaseModel):
    unread: int


# --------------------------------------------------------------------------
# messaging
# --------------------------------------------------------------------------


class PartyOut(BaseModel):
    """The other person in a thread, as the reader is allowed to see them."""

    id: int
    name: str
    role: Role
    # Institution for a tutor, area for a guardian — one line of context under
    # the name, so a thread list is readable without opening anything.
    subtitle: str | None = None
    # Same rule as a post's contact details: shared only once a bid between
    # these two has been accepted. Null otherwise, and null when the earner
    # simply has not added a number.
    phone: str | None = None


class MessageOut(ORMModel):
    id: int
    conversation_id: int
    sender_id: int
    body: str
    read_at: datetime | None
    created_at: datetime


class MessageCreate(BaseModel):
    body: str = Field(min_length=1, max_length=2000)


class ThreadOpen(BaseModel):
    """Start (or find) the thread for one tutor on one post.

    A tutor may omit `tutor_id` — it can only be themselves — and a guardian
    must name which of their bidders they mean.
    """

    post_id: int
    tutor_id: int | None = None


class ThreadOut(BaseModel):
    id: int
    post_id: int
    post_code: str
    # "Class 9 · Uposhohor", built server-side so every list renders it the
    # same way.
    post_title: str
    other: PartyOut
    last_message: str | None
    last_message_at: datetime | None
    unread: int
    # Whether this pair has an accepted bid. Drives the "Hired" badge and is
    # the same condition that reveals the phone number above.
    hired: bool


# --------------------------------------------------------------------------
# updates
# --------------------------------------------------------------------------


class EngagementOut(BaseModel):
    """An accepted bid, seen from whichever side is asking.

    This is what "a bid was accepted" finally amounts to for both people: a
    confirmed arrangement, the other party's number, and a way to talk to
    them. Both sides get the same shape, with `other` filled in from the
    opposite seat.
    """

    bid_id: int
    post_id: int
    post_code: str
    post_title: str
    area: str
    address: str
    students: list[StudentOut]
    days: list[Weekday]
    duration_hours: float
    time_of_day: TimeOfDay
    amount: int
    budget: int
    decided_at: datetime | None
    other: PartyOut
    thread_id: int | None
    unread: int
    # The rating this arrangement has been given, 1-5, or null for none yet.
    # Sent to both sides: the guardian's card uses it to open the stars in the
    # right state, and the tutor's to show what they were given. Carried here
    # rather than fetched per card, which on a page of ten arrangements would
    # be ten requests to answer a question one join already answers.
    my_rating: int | None = None
    my_rating_comment: str | None = None


class UpdatesOut(BaseModel):
    engagements: list[EngagementOut]
    # Threads with activity, so Updates can show messages without a second
    # round trip.
    threads: list[ThreadOut]
    unread_messages: int


# Resolve the forward reference in TuitionPublic.my_bid.
TuitionPublic.model_rebuild()
