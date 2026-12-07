from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, ForeignKeyConstraint, Index, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from servicepilot.db.base import Base, Record, TenantOwned

APPOINTMENT_JOURNEY = "appointment-journey"
APPOINTMENT_STAGES = ("maintenance-reminder", "book", "reschedule", "appointment-reminder", "cancel")


class DemoVisit(Record, Base):
    __tablename__ = "demo_visits"

    credential: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    active_scenario: Mapped[str | None] = mapped_column(String(32))
    turns: Mapped[int] = mapped_column(server_default="0")
    resets: Mapped[int] = mapped_column(server_default="0")
    write_window: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    writes: Mapped[int] = mapped_column(server_default="0")


class DemoReferralOpening(Base):
    __tablename__ = "demo_referral_openings"

    browser_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    referral: Mapped[str] = mapped_column(String(32), primary_key=True, index=True)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp(), index=True)


class DemoRun(TenantOwned, Base):
    __tablename__ = "demo_runs"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        ForeignKeyConstraint(["tenant_id", "employee_id"], ["employees.tenant_id", "employees.id"]),
        Index("uq_demo_runs_current", "visit_id", "scenario", unique=True,
              postgresql_where=text("retired_at IS NULL")),
    )

    visit_id: Mapped[UUID] = mapped_column(ForeignKey("demo_visits.id"), index=True)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), unique=True)
    customer_id: Mapped[UUID]
    employee_id: Mapped[UUID]
    scenario: Mapped[str] = mapped_column(String(32))
    original_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    skipped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DemoAppointmentJourney(Base):
    __tablename__ = "demo_appointment_journeys"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        ForeignKeyConstraint(["tenant_id", "customer_id", "appointment_id"],
                             ["appointments.tenant_id", "appointments.customer_id", "appointments.id"]),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("demo_runs.tenant_id"), primary_key=True)
    customer_id: Mapped[UUID]
    appointment_id: Mapped[UUID | None]
    stage: Mapped[str] = mapped_column(String(32))
    progress: Mapped[dict[str, str]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))


def live_demo_run(tenant_id):
    return (
        DemoRun.__table__.join(DemoVisit.__table__, DemoVisit.id == DemoRun.visit_id),
        (DemoRun.tenant_id == tenant_id, DemoRun.retired_at.is_(None),
         DemoVisit.ended_at.is_(None), DemoVisit.expires_at > func.clock_timestamp()),
    )
