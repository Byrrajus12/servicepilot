from datetime import date, datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKeyConstraint, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from servicepilot.db.base import Base, TenantOwned


def customer_fk():
    return ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"])


def vehicle_fk():
    return ForeignKeyConstraint(
        ["tenant_id", "customer_id", "vehicle_id"], ["vehicles.tenant_id", "vehicles.customer_id", "vehicles.id"],
    )


def source_fk(column: str, table: str):
    return ForeignKeyConstraint(
        ["tenant_id", "customer_id", column], [f"{table}.tenant_id", f"{table}.customer_id", f"{table}.id"],
    )


def message_fk(column: str):
    return ForeignKeyConstraint(
        ["tenant_id", "conversation_id", column],
        ["messages.tenant_id", "messages.conversation_id", "messages.id"],
    )


class ServiceVisit(TenantOwned, Base):
    __tablename__ = "service_visits"
    __table_args__ = (
        vehicle_fk(), source_fk("appointment_id", "appointments"),
        UniqueConstraint("tenant_id", "customer_id", "id"),
        UniqueConstraint("tenant_id", "appointment_id"),
        Index(None, "tenant_id", "customer_id", "completed_at"),
    )

    customer_id: Mapped[UUID]
    vehicle_id: Mapped[UUID]
    appointment_id: Mapped[UUID | None]
    service_type: Mapped[str] = mapped_column(String(120))
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source: Mapped[str] = mapped_column(String(24), server_default="mock_dms")


class MaintenanceDue(TenantOwned, Base):
    __tablename__ = "maintenance_due"
    __table_args__ = (
        vehicle_fk(), source_fk("source_visit_id", "service_visits"), source_fk("completed_visit_id", "service_visits"),
        UniqueConstraint("tenant_id", "customer_id", "id"),
        UniqueConstraint("tenant_id", "vehicle_id", "service_type", "due_date"),
        Index(None, "due_date"),
    )

    customer_id: Mapped[UUID]
    vehicle_id: Mapped[UUID]
    source_visit_id: Mapped[UUID | None]
    completed_visit_id: Mapped[UUID | None]
    service_type: Mapped[str] = mapped_column(String(120))
    due_date: Mapped[date] = mapped_column(Date)


class Survey(TenantOwned, Base):
    __tablename__ = "feedback_surveys"
    __table_args__ = (
        source_fk("visit_id", "service_visits"),
        UniqueConstraint("tenant_id", "customer_id", "id"),
        UniqueConstraint("tenant_id", "visit_id"),
        UniqueConstraint("token_digest"),
        CheckConstraint("method IN ('web', 'sms')", name="method"),
        CheckConstraint("(submitted_at IS NULL) = (method IS NULL) AND "
                        "(submitted_at IS NULL) = (answers IS NULL)", name="submission"),
        Index(None, "tenant_id", "customer_id", "expires_at"),
    )

    customer_id: Mapped[UUID]
    visit_id: Mapped[UUID]
    version: Mapped[int] = mapped_column(server_default="1")
    token_digest: Mapped[str | None] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    draft: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    answers: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    method: Mapped[str | None] = mapped_column(String(8))


class Outreach(TenantOwned, Base):
    __tablename__ = "scheduled_outreach"
    __table_args__ = (
        vehicle_fk(), source_fk("appointment_id", "appointments"),
        source_fk("maintenance_id", "maintenance_due"), source_fk("survey_id", "feedback_surveys"),
        message_fk("message_id"), UniqueConstraint("tenant_id", "dedupe_key"), UniqueConstraint("message_id"),
        CheckConstraint("num_nonnulls(appointment_id, maintenance_id, survey_id) = 1 AND "
                        "((kind = 'appointment' AND appointment_id IS NOT NULL AND appointment_start IS NOT NULL) "
                        "OR (kind = 'maintenance' AND maintenance_id IS NOT NULL) "
                        "OR (kind = 'feedback' AND survey_id IS NOT NULL))", name="source"),
        CheckConstraint("state IN ('scheduled', 'queued', 'suppressed', 'cancelled')", name="state"),
        Index(None, "state", "scheduled_at"),
    )

    customer_id: Mapped[UUID]
    vehicle_id: Mapped[UUID]
    kind: Mapped[str] = mapped_column(String(16))
    dedupe_key: Mapped[str] = mapped_column(String(120))
    appointment_id: Mapped[UUID | None]
    appointment_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    maintenance_id: Mapped[UUID | None]
    survey_id: Mapped[UUID | None]
    conversation_id: Mapped[UUID | None]
    message_id: Mapped[UUID | None]
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    simulation_immediate: Mapped[bool] = mapped_column(server_default="false")
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(String(16), server_default="scheduled")
    reason: Mapped[str | None] = mapped_column(String(48))


class LifecycleEvent(TenantOwned, Base):
    __tablename__ = "lifecycle_events"
    __table_args__ = (
        customer_fk(), message_fk("message_id"),
        ForeignKeyConstraint(["tenant_id", "conversation_id"], ["conversations.tenant_id", "conversations.id"]),
        Index(None, "tenant_id", "conversation_id", "created_at"),
        Index(None, "tenant_id", "customer_id", "created_at"),
    )

    customer_id: Mapped[UUID]
    conversation_id: Mapped[UUID | None]
    message_id: Mapped[UUID | None]
    kind: Mapped[str] = mapped_column(String(32))
    subject_id: Mapped[UUID]
    details: Mapped[dict] = mapped_column(JSONB, server_default="{}")
