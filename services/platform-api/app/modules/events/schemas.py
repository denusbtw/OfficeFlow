import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, EmailStr, Field, HttpUrl, model_validator

from app.core.schemas import Out, Page, Strict, TimeZoneName


class Capability(StrEnum):
    RSVP = "rsvp"
    BOOKING = "booking"
    FOOD = "food"  # allows attaching a food-order session
    FINANCE = "finance"  # allows linking expense requests


class Visibility(StrEnum):
    ORGANIZATION = "ORGANIZATION"
    DEPARTMENT = "DEPARTMENT"
    INVITE_ONLY = "INVITE_ONLY"


class LocationMode(StrEnum):
    ONSITE = "ONSITE"
    ONLINE = "ONLINE"
    HYBRID = "HYBRID"


class RsvpChoice(StrEnum):
    ACCEPTED = "ACCEPTED"
    DECLINED = "DECLINED"
    TENTATIVE = "TENTATIVE"


class EventsSettings(BaseModel):
    """Per-organization policy. Templates cannot weaken it."""

    model_config = {"extra": "forbid"}
    require_approval_for_all: bool = False
    max_capacity: int | None = Field(None, ge=1, le=100_000)
    # Background jobs (ADR-0009): SCHEDULED -> ACTIVE at start, ACTIVE -> COMPLETED at end.
    auto_lifecycle: bool = True
    # Reminder to ACCEPTED/TENTATIVE participants this many hours before start; 0 disables.
    reminder_hours_before: int = Field(24, ge=0, le=168)


# ------------------------------------------------------------------ templates


class TemplateCreate(Strict):
    key: str = Field(pattern=r"^[a-z0-9_]{2,64}$")
    name: str = Field(min_length=1, max_length=200)
    category: str = Field(pattern=r"^[a-z0-9_]{2,64}$")
    description: str = Field("", max_length=5000)
    capabilities: list[Capability] = Field(default_factory=list, max_length=10)
    requires_approval: bool = False
    default_duration_minutes: int = Field(60, ge=5, le=10080)
    default_visibility: Visibility = Visibility.ORGANIZATION


class TemplateUpdate(Strict):
    name: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = Field(None, max_length=5000)
    capabilities: list[Capability] | None = Field(None, max_length=10)
    requires_approval: bool | None = None
    default_duration_minutes: int | None = Field(None, ge=5, le=10080)
    default_visibility: Visibility | None = None
    archived: bool | None = None


class TemplateOut(Out):
    id: uuid.UUID
    organization_id: uuid.UUID | None
    key: str
    name: str
    category: str
    description: str
    capabilities: list[str]
    requires_approval: bool
    default_duration_minutes: int
    default_visibility: str
    version: int
    archived: bool


# ------------------------------------------------------------------ events


class _EventFields(Strict):
    title: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = Field(None, max_length=20000)
    visibility: Visibility | None = None
    department_id: uuid.UUID | None = None
    location_mode: LocationMode | None = None
    location_text: str | None = Field(None, max_length=300)
    online_url: HttpUrl | None = None
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime | None = None
    timezone: TimeZoneName | None = None
    capacity: int | None = Field(None, ge=1, le=100_000)
    registration_deadline: AwareDatetime | None = None


class EventCreate(_EventFields):
    title: str = Field(min_length=1, max_length=200)
    template_id: uuid.UUID | None = None
    # Required for custom events (no template); for templated events, they may
    # only add capabilities, never drop the template's ones.
    capabilities: list[Capability] | None = Field(None, max_length=10)
    category: str | None = Field(None, pattern=r"^[a-z0-9_]{2,64}$")
    requires_approval: bool | None = None
    starts_at: AwareDatetime

    @model_validator(mode="after")
    def _custom(self):
        if self.template_id is None and self.category is None:
            raise ValueError("category is required for an event without a template")
        return self


class EventUpdate(_EventFields):
    pass


class EventReschedule(Strict):
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    reason: str | None = Field(None, max_length=500)


class TransitionIn(Strict):
    reason: str | None = Field(None, max_length=500)


class EventOut(Out):
    id: uuid.UUID
    organizer_user_id: uuid.UUID
    department_id: uuid.UUID | None
    template_id: uuid.UUID | None
    template_version: int | None
    category: str
    capabilities: list[str]
    requires_approval: bool
    title: str
    description: str
    visibility: str
    location_mode: str
    location_text: str | None
    online_url: str | None
    starts_at: datetime
    ends_at: datetime
    timezone: str
    capacity: int | None
    registration_deadline: datetime | None
    status: str
    status_reason: str | None
    archived_at: datetime | None = None
    series_id: uuid.UUID | None = None
    occurrence_key: str | None = None
    is_exception: bool = False
    version: int
    created_at: datetime
    updated_at: datetime


class InviteIn(Strict):
    user_ids: list[uuid.UUID] = Field(default_factory=list, max_length=1000)
    department_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def _nonempty(self):
        if not self.user_ids and not self.department_ids:
            raise ValueError("user_ids or department_ids is required")
        return self


class InviteOut(BaseModel):
    invited: int
    already_participating: int


class RsvpIn(Strict):
    status: RsvpChoice
    waitlist: bool = False


class GuestCreate(Strict):
    full_name: str = Field(min_length=1, max_length=200)
    email: EmailStr | None = None
    company: str | None = Field(None, max_length=200)


class GuestOut(Out):
    id: uuid.UUID
    event_id: uuid.UUID
    full_name: str
    email: str | None
    company: str | None
    status: str
    checked_in_at: datetime | None
    created_at: datetime


class ParticipantOut(Out):
    user_id: uuid.UUID
    full_name: str
    rsvp_status: str
    source: str
    responded_at: datetime | None


class ParticipantsPage(Page[ParticipantOut]):
    summary: dict[str, int]
