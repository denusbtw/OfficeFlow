import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from app.core.schemas import Currency, Out, Strict, TimeZoneName


class FoodSettings(BaseModel):
    model_config = {"extra": "forbid"}
    monthly_subsidy_limit_minor: int | None = Field(None, ge=0, le=10**10)


class VendorKind(StrEnum):
    RESTAURANT = "RESTAURANT"
    CAFETERIA = "CAFETERIA"
    INTERNAL_KITCHEN = "INTERNAL_KITCHEN"
    CORPORATE_CANTEEN = "CORPORATE_CANTEEN"
    CATERING = "CATERING"
    OTHER = "OTHER"


class VendorCreate(Strict):
    name: str = Field(min_length=1, max_length=200)
    kind: VendorKind
    currency: Currency
    min_order_minor: int = Field(0, ge=0, le=10**10)
    delivery_fee_minor: int = Field(0, ge=0, le=10**10)
    integration: str = Field("MANUAL", pattern="^(MANUAL|SIMULATED)$")


class VendorUpdate(Strict):
    name: str | None = Field(None, min_length=1, max_length=200)
    min_order_minor: int | None = Field(None, ge=0, le=10**10)
    delivery_fee_minor: int | None = Field(None, ge=0, le=10**10)
    status: str | None = Field(None, pattern="^(ACTIVE|INACTIVE)$")


class VendorOut(Out):
    id: uuid.UUID
    name: str
    kind: str
    currency: str
    min_order_minor: int
    delivery_fee_minor: int
    integration: str
    status: str


class MenuItemCreate(Strict):
    name: str = Field(min_length=1, max_length=200)
    category: str = Field("", max_length=100)
    description: str = Field("", max_length=2000)
    price_minor: int = Field(gt=0, le=10**9)
    dietary_labels: list[str] = Field(default_factory=list, max_length=10)
    allergens: list[str] = Field(default_factory=list, max_length=20)


class MenuItemUpdate(Strict):
    name: str | None = Field(None, min_length=1, max_length=200)
    category: str | None = Field(None, max_length=100)
    price_minor: int | None = Field(None, gt=0, le=10**9)
    available: bool | None = None
    description: str | None = Field(None, max_length=2000)
    dietary_labels: list[str] | None = Field(None, max_length=10)
    allergens: list[str] | None = Field(None, max_length=20)


class MenuItemOut(Out):
    id: uuid.UUID
    vendor_id: uuid.UUID
    category: str
    name: str
    description: str
    price_minor: int
    dietary_labels: list[str]
    allergens: list[str] = []
    available: bool


class SessionCreate(Strict):
    title: str = Field(min_length=1, max_length=200)
    vendor_ids: list[uuid.UUID] = Field(min_length=1, max_length=20)
    vendor_policy: str = Field(pattern="^(SINGLE|MULTIPLE)$")
    funding: str = Field(pattern="^(COMPANY|EMPLOYEE|MIXED)$")
    company_allowance_minor: int | None = Field(None, ge=0, le=10**9)
    threshold_percent: int | None = Field(None, ge=1, le=100)
    deadline_at: AwareDatetime
    delivery_at: AwareDatetime | None = None
    timezone: TimeZoneName | None = None
    audience: str = Field("ORGANIZATION", pattern="^(ORGANIZATION|DEPARTMENT)$")
    department_id: uuid.UUID | None = None
    event_id: uuid.UUID | None = None
    finance_category_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _rules(self):
        if self.vendor_policy == "SINGLE" and len(self.vendor_ids) != 1:
            raise ValueError("SINGLE vendor policy needs exactly one vendor")
        if self.funding == "MIXED" and self.company_allowance_minor is None:
            raise ValueError("MIXED funding needs company_allowance_minor")
        if self.audience == "DEPARTMENT" and self.department_id is None:
            raise ValueError("DEPARTMENT audience needs department_id")
        if self.delivery_at is not None and self.delivery_at < self.deadline_at:
            raise ValueError("delivery_at must not be before deadline_at")
        return self


class SessionOut(Out):
    id: uuid.UUID
    organizer_user_id: uuid.UUID
    title: str
    event_id: uuid.UUID | None
    audience: str
    department_id: uuid.UUID | None
    currency: str
    deadline_at: datetime
    delivery_at: datetime | None
    timezone: str | None = None
    vendor_policy: str
    funding: str
    company_allowance_minor: int | None
    threshold_percent: int | None
    finance_category_id: uuid.UUID | None
    finance_request_id: uuid.UUID | None
    status: str
    status_reason: str | None
    vendor_ids: list[uuid.UUID] = []


class LineIn(Strict):
    menu_item_id: uuid.UUID
    quantity: int = Field(1, ge=1, le=50)
    note: str = Field("", max_length=300)
    dietary_note: str = Field("", max_length=300)


class MyOrderIn(Strict):
    lines: list[LineIn] = Field(max_length=50)


class ShareIn(Strict):
    user_id: uuid.UUID
    weight: int = Field(1, ge=1, le=100)


class SharedItemCreate(Strict):
    menu_item_id: uuid.UUID
    quantity: int = Field(1, ge=1, le=50)
    shares: list[ShareIn] = Field(min_length=2, max_length=50)


class LineOut(BaseModel):
    menu_item_id: uuid.UUID
    vendor_id: uuid.UUID
    name: str
    quantity: int
    unit_price_minor: int
    total_minor: int
    note: str = ""
    dietary_note: str = ""


class SharedPartOut(BaseModel):
    shared_item_id: uuid.UUID
    menu_item_id: uuid.UUID
    vendor_id: uuid.UUID
    name: str
    quantity: int
    item_total_minor: int
    weight: int
    my_share_minor: int


class ParticipantCost(BaseModel):
    user_id: uuid.UUID
    items_minor: int
    delivery_fee_share_minor: int
    total_minor: int
    company_pays_minor: int
    employee_pays_minor: int


class MyOrderOut(BaseModel):
    session_id: uuid.UUID
    currency: str
    lines: list[LineOut]
    shared: list[SharedPartOut]
    items_minor: int
    note: str


class GroupLine(BaseModel):
    menu_item_id: uuid.UUID
    name: str
    quantity: int
    unit_price_minor: int
    total_minor: int
    notes: list[str] = []


class GroupOut(BaseModel):
    id: uuid.UUID | None
    vendor_id: uuid.UUID
    vendor_name: str
    status: str
    ineligible_reasons: list[str]
    participants: int
    subtotal_minor: int
    delivery_fee_minor: int
    total_minor: int
    delivered_amount_minor: int | None = None
    refund_minor: int = 0
    adjustments: list[dict] = []
    external_ref: str | None
    lines: list[GroupLine]


class SummaryOut(BaseModel):
    session: SessionOut
    participants_total: int
    groups: list[GroupOut]
    participants: list[ParticipantCost]
    total_minor: int
    company_total_minor: int
    employee_total_minor: int


class GroupAction(Strict):
    note: str | None = Field(None, max_length=500)
    external_ref: str | None = Field(None, max_length=120)


class SubstituteIn(Strict):
    original_menu_item_id: uuid.UUID
    substitute_name: str = Field(min_length=1, max_length=200)
    price_delta_minor: int = Field(0, ge=-(10**9), le=10**9)
    note: str | None = Field(None, max_length=500)


class PartialDeliverIn(Strict):
    delivered_amount_minor: int = Field(ge=0, le=10**10)
    note: str | None = Field(None, max_length=500)


class RefundIn(Strict):
    refund_minor: int = Field(gt=0, le=10**10)
    note: str | None = Field(None, max_length=500)
