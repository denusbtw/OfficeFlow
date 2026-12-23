import uuid
from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, computed_field, model_validator

from app.core.schemas import Out, Strict, TimeZoneName


class ResourceType(StrEnum):
    ROOM = "ROOM"
    EQUIPMENT = "EQUIPMENT"
    WORKSTATION = "WORKSTATION"
    PARKING = "PARKING"
    CUSTOM = "CUSTOM"
    OTHER = "OTHER"


class BookingSettings(BaseModel):
    model_config = {"extra": "forbid"}
    max_days_ahead: int = Field(90, ge=1, le=730)
    max_active_bookings_per_user: int | None = Field(None, ge=1, le=500)
    require_checkin: bool = False
    checkin_grace_minutes: int = Field(15, ge=1, le=120)


class FloorPlanCreate(Strict):
    name: str = Field(min_length=1, max_length=200)
    floor: str = Field("", max_length=50)
    description: str = Field("", max_length=5000)
    width: int = Field(1000, ge=100, le=20_000)
    height: int = Field(600, ge=100, le=20_000)
    layout: dict = Field(default_factory=dict)


class FloorPlanOut(Out):
    id: uuid.UUID
    name: str
    floor: str
    description: str
    width: int
    height: int
    layout: dict
    created_at: datetime


class ResourceCreate(Strict):
    resource_type: ResourceType
    custom_type: str | None = Field(None, min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    description: str = Field("", max_length=5000)
    location: str | None = Field(None, max_length=300)
    floor: str | None = Field(None, max_length=50)
    zone: str | None = Field(None, max_length=100)
    floor_plan_id: uuid.UUID | None = None
    map_x: int | None = Field(None, ge=0, le=20_000)
    map_y: int | None = Field(None, ge=0, le=20_000)
    capacity: int | None = Field(None, ge=1, le=10_000)
    is_shared_capacity: bool = False
    max_booking_minutes: int = Field(480, ge=5, le=10080)
    requires_approval: bool = False
    min_priority: int = Field(0, ge=0, le=100)

    @model_validator(mode="after")
    def _check(self):
        if self.is_shared_capacity and self.capacity is None:
            raise ValueError("is_shared_capacity requires capacity to be set")
        if self.resource_type == ResourceType.CUSTOM and not self.custom_type:
            raise ValueError("custom_type is required when resource_type is CUSTOM")
        return self


class ResourceUpdate(Strict):
    name: str | None = Field(None, min_length=1, max_length=200)
    custom_type: str | None = Field(None, min_length=1, max_length=64)
    description: str | None = Field(None, max_length=5000)
    location: str | None = Field(None, max_length=300)
    floor: str | None = Field(None, max_length=50)
    zone: str | None = Field(None, max_length=100)
    floor_plan_id: uuid.UUID | None = None
    map_x: int | None = Field(None, ge=0, le=20_000)
    map_y: int | None = Field(None, ge=0, le=20_000)
    capacity: int | None = Field(None, ge=1, le=10_000)
    is_shared_capacity: bool | None = None
    max_booking_minutes: int | None = Field(None, ge=5, le=10080)
    requires_approval: bool | None = None
    min_priority: int | None = Field(None, ge=0, le=100)
    status: str | None = Field(None, pattern="^(ACTIVE|INACTIVE)$")


class ResourceOut(Out):
    id: uuid.UUID
    resource_type: str
    custom_type: str | None = None
    name: str
    description: str
    location: str | None
    floor: str | None = None
    zone: str | None = None
    floor_plan_id: uuid.UUID | None = None
    map_x: int | None = None
    map_y: int | None = None
    capacity: int | None
    is_shared_capacity: bool = False
    max_booking_minutes: int
    requires_approval: bool = False
    min_priority: int = 0
    status: str
    calendar_mode: str
    calendar_connection_id: uuid.UUID | None
    external_calendar_id: str | None
    last_pulled_at: datetime | None


class AvailabilityOut(BaseModel):
    resource: ResourceOut
    available: bool
    remaining_capacity: int | None = None


class _Period(Strict):
    starts_at: AwareDatetime
    ends_at: AwareDatetime

    @model_validator(mode="after")
    def _order(self):
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be after starts_at")
        return self


class BookingCreate(_Period):
    resource_id: uuid.UUID
    purpose: str = Field("", max_length=300)
    attendee_count: int | None = Field(None, ge=1, le=10_000)
    event_id: uuid.UUID | None = None
    booked_for_user_id: uuid.UUID | None = None
    timezone: TimeZoneName | None = None
    priority: int = Field(0, ge=0, le=100)


class RecurringBookingCreate(_Period):
    resource_id: uuid.UUID
    purpose: str = Field("", max_length=300)
    attendee_count: int | None = Field(None, ge=1, le=10_000)
    booked_for_user_id: uuid.UUID | None = None
    timezone: TimeZoneName | None = None
    priority: int = Field(0, ge=0, le=100)
    freq: str = Field(pattern="^(DAILY|WEEKLY)$")
    interval: int = Field(1, ge=1, le=12)
    count: int = Field(ge=1, le=52)


class WaitlistCreate(_Period):
    purpose: str = Field("", max_length=300)
    attendee_count: int | None = Field(None, ge=1, le=10_000)


class WaitlistOut(Out):
    id: uuid.UUID
    resource_id: uuid.UUID
    user_id: uuid.UUID
    starts_at: datetime
    ends_at: datetime
    purpose: str
    attendee_count: int | None
    status: str
    promoted_booking_id: uuid.UUID | None
    created_at: datetime


class BlockCreate(_Period):
    resource_id: uuid.UUID
    purpose: str = Field(min_length=1, max_length=300)


class BookingReschedule(_Period):
    pass


class CancelIn(Strict):
    reason: str | None = Field(None, max_length=300)


class BookingDecisionIn(Strict):
    comment: str | None = Field(None, max_length=500)


class DepartmentQuotaCreate(Strict):
    department_id: uuid.UUID
    resource_type: ResourceType | None = None
    max_hours_per_week: int | None = Field(None, ge=1, le=1000)
    max_active_bookings: int | None = Field(None, ge=1, le=1000)

    @model_validator(mode="after")
    def _at_least_one(self):
        if self.max_hours_per_week is None and self.max_active_bookings is None:
            raise ValueError("Set max_hours_per_week or max_active_bookings")
        return self


class DepartmentQuotaOut(Out):
    id: uuid.UUID
    department_id: uuid.UUID
    resource_type: str | None
    max_hours_per_week: int | None
    max_active_bookings: int | None
    created_at: datetime


class BookingOut(Out):
    id: uuid.UUID
    resource_id: uuid.UUID
    user_id: uuid.UUID
    booked_for_user_id: uuid.UUID | None = None
    event_id: uuid.UUID | None
    recurrence_group_id: uuid.UUID | None = None
    kind: str
    purpose: str
    attendee_count: int | None
    starts_at: datetime
    ends_at: datetime
    timezone: str
    status: str
    priority: int = 0
    approved_by_user_id: uuid.UUID | None = None
    approved_at: datetime | None = None
    approval_comment: str | None = None
    checked_in_at: datetime | None = None
    cancelled_at: datetime | None
    cancel_reason: str | None
    external_sync: str | None
    external_event_id: str | None
    external_synced_at: datetime | None
    sync_error: str | None
    version: int
    created_at: datetime


class CalendarProvider(StrEnum):
    MOCK = "MOCK"
    GOOGLE = "GOOGLE"


class CalendarConnectionCreate(Strict):
    name: str = Field(min_length=1, max_length=200)
    provider: CalendarProvider
    # GOOGLE: the service-account key JSON as issued by Google Cloud. Never a
    # user's password (spec 14.3). Stored encrypted, never returned.
    credentials: dict | None = None


class CalendarConnectionOut(Out):
    id: uuid.UUID
    name: str
    provider: str
    status: str
    has_credentials: bool
    last_checked_at: datetime | None
    last_error: str | None
    revoked_at: datetime | None
    created_at: datetime

    @computed_field
    def provider_mode(self) -> Literal["MOCK", "LIVE", "DISCONNECTED"]:
        """Configured transport, not evidence of a successful synchronization."""
        if self.status == "REVOKED" or self.revoked_at:
            return "DISCONNECTED"
        return "MOCK" if self.provider == "MOCK" else "LIVE"

    @computed_field
    def check_status(self) -> Literal["NOT_CHECKED", "SUCCEEDED", "FAILED", "REVOKED"]:
        """Administrative ACTIVE alone does not mean the provider has ever answered."""
        if self.status == "REVOKED" or self.revoked_at:
            return "REVOKED"
        if self.last_error or self.status == "ERROR":
            return "FAILED"
        return "SUCCEEDED" if self.last_checked_at else "NOT_CHECKED"

    @model_validator(mode="before")
    @classmethod
    def _flag(cls, v):
        if not isinstance(v, dict):
            v = {
                k: getattr(v, k)
                for k in (
                    "id",
                    "name",
                    "provider",
                    "status",
                    "last_checked_at",
                    "last_error",
                    "revoked_at",
                    "created_at",
                )
            } | {"has_credentials": bool(getattr(v, "credentials", None))}
        return v


class ConnectionTestIn(Strict):
    calendar_id: str | None = Field(None, min_length=1, max_length=300)


class ResourceCalendarIn(Strict):
    mode: str = Field(pattern="^(INTERNAL|EXTERNAL)$")
    connection_id: uuid.UUID | None = None
    external_calendar_id: str | None = Field(None, min_length=1, max_length=300)

    @model_validator(mode="after")
    def _external_needs_mapping(self):
        if self.mode == "EXTERNAL" and (
            self.connection_id is None or self.external_calendar_id is None
        ):
            raise ValueError("EXTERNAL mode needs connection_id and external_calendar_id")
        return self


class SyncIssueOut(Out):
    id: uuid.UUID
    resource_id: uuid.UUID | None
    booking_id: uuid.UUID | None
    kind: str
    detail: str
    status: str
    resolved_at: datetime | None
    resolved_by_user_id: uuid.UUID | None
    created_at: datetime


class MockEventIn(_Period):
    calendar_id: str = Field(min_length=1, max_length=300)
    event_id: str = Field(min_length=1, max_length=300, pattern="^[a-v0-9]{5,300}$")
    summary: str = Field("", max_length=500)
    cancelled: bool = False


class MockEventOut(Out):
    calendar_id: str
    event_id: str
    summary: str
    starts_at: datetime
    ends_at: datetime
    status: str
    etag: int


class MockCalendarIn(Strict):
    calendar_id: str = Field(min_length=1, max_length=300)


class MockOutageIn(MockCalendarIn):
    until: AwareDatetime | None = None
