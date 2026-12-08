import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from app.core.schemas import Out, Strict, TimeZoneName


class ResourceType(StrEnum):
    ROOM = "ROOM"
    EQUIPMENT = "EQUIPMENT"
    OTHER = "OTHER"


class BookingSettings(BaseModel):
    model_config = {"extra": "forbid"}
    max_days_ahead: int = Field(90, ge=1, le=730)


class ResourceCreate(Strict):
    resource_type: ResourceType
    name: str = Field(min_length=1, max_length=200)
    description: str = Field("", max_length=5000)
    location: str | None = Field(None, max_length=300)
    capacity: int | None = Field(None, ge=1, le=10_000)
    max_booking_minutes: int = Field(480, ge=5, le=10080)


class ResourceUpdate(Strict):
    name: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = Field(None, max_length=5000)
    location: str | None = Field(None, max_length=300)
    capacity: int | None = Field(None, ge=1, le=10_000)
    max_booking_minutes: int | None = Field(None, ge=5, le=10080)
    status: str | None = Field(None, pattern="^(ACTIVE|INACTIVE)$")


class ResourceOut(Out):
    id: uuid.UUID
    resource_type: str
    name: str
    description: str
    location: str | None
    capacity: int | None
    max_booking_minutes: int
    status: str


class AvailabilityOut(BaseModel):
    resource: ResourceOut
    available: bool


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
    timezone: TimeZoneName | None = None


class BlockCreate(_Period):
    resource_id: uuid.UUID
    purpose: str = Field(min_length=1, max_length=300)


class BookingReschedule(_Period):
    pass


class CancelIn(Strict):
    reason: str | None = Field(None, max_length=300)


class BookingOut(Out):
    id: uuid.UUID
    resource_id: uuid.UUID
    user_id: uuid.UUID
    event_id: uuid.UUID | None
    kind: str
    purpose: str
    attendee_count: int | None
    starts_at: datetime
    ends_at: datetime
    timezone: str
    status: str
    cancelled_at: datetime | None
    cancel_reason: str | None
    version: int
    created_at: datetime
