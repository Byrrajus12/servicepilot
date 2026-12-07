from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

Answer = int | bool | str


class SurveyQuestion(BaseModel):
    key: str
    kind: Literal["rating", "boolean", "text"]
    label: str
    required: bool
    min: int | None = None
    max: int | None = None
    max_length: int | None = None


class FeedbackForm(BaseModel):
    dealership: str
    service_type: str
    completed_at: datetime
    completed_on: date
    submitted: bool
    questions: list[SurveyQuestion]
    draft: dict[str, Answer]


class FeedbackResult(BaseModel):
    submitted: bool
    already_submitted: bool


class Page[Item](BaseModel):
    items: list[Item]
    next_offset: int | None


class VehicleSummary(BaseModel):
    id: UUID
    make: str
    model: str
    model_year: int


class CustomerSummary(BaseModel):
    id: UUID
    name: str
    phone_number: str


class OutreachSummary(BaseModel):
    id: UUID
    customer: CustomerSummary
    vehicle: VehicleSummary
    kind: Literal["appointment", "maintenance", "feedback"]
    appointment_id: UUID | None
    appointment_start: datetime | None
    conversation_id: UUID | None
    scheduled_at: datetime
    delivered_at: datetime | None
    status: str
    reason: str | None


class FeedbackSummary(BaseModel):
    invitation: str | None
    status: Literal["pending", "submitted", "expired"]
    method: Literal["web", "sms"] | None
    submitted_at: datetime | None
    answers: dict[str, Answer] | None


class ServiceHistoryEntry(BaseModel):
    id: UUID
    vehicle: VehicleSummary
    service_type: str
    completed_at: datetime
    feedback: FeedbackSummary | None


class MaintenanceSummary(BaseModel):
    id: UUID
    vehicle: VehicleSummary
    service_type: str
    due_date: date
    completed: bool
    outreach_suppressed_for_former_vehicle: bool
