from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from servicepilot.appointments.models import Appointment
from servicepilot.appointments.service import AppointmentConflict, RecordNotFound
from servicepilot.lifecycle.feedback import create_survey
from servicepilot.lifecycle.models import LifecycleEvent, MaintenanceDue, ServiceVisit
from servicepilot.tenancy.models import Tenant


async def complete_appointment(
    session: AsyncSession, tenant_id: UUID, appointment_id: UUID, completed_at: datetime,
) -> ServiceVisit:
    appointment = await session.scalar(select(Appointment).where(
        Appointment.tenant_id == tenant_id, Appointment.id == appointment_id,
    ).with_for_update())
    if appointment is None:
        raise RecordNotFound("Appointment not found")
    existing = await session.scalar(select(ServiceVisit).where(
        ServiceVisit.tenant_id == tenant_id, ServiceVisit.appointment_id == appointment.id,
    ))
    if existing is not None:
        return existing
    now = await session.scalar(select(func.clock_timestamp()))
    if appointment.status != "scheduled" or not appointment.scheduled_start <= completed_at <= now:
        raise AppointmentConflict("Appointment is not eligible for completion")
    visit = ServiceVisit(
        tenant_id=tenant_id, customer_id=appointment.customer_id, vehicle_id=appointment.vehicle_id,
        appointment_id=appointment.id, service_type=appointment.service_type, completed_at=completed_at,
    )
    appointment.status = "completed"
    await record_visit(session, visit)
    return visit


async def record_visit(session: AsyncSession, visit: ServiceVisit) -> None:
    dealer = await session.get_one(Tenant, visit.tenant_id)
    session.add(visit)
    await session.flush()
    completion_date = visit.completed_at.astimezone(ZoneInfo(dealer.timezone)).date()
    await session.execute(update(MaintenanceDue).where(
        MaintenanceDue.tenant_id == visit.tenant_id, MaintenanceDue.customer_id == visit.customer_id,
        MaintenanceDue.vehicle_id == visit.vehicle_id,
        func.lower(MaintenanceDue.service_type) == visit.service_type.lower(),
        MaintenanceDue.completed_visit_id.is_(None),
        MaintenanceDue.due_date <= completion_date,
    ).values(completed_visit_id=visit.id))
    await create_survey(session, visit)
    session.add(LifecycleEvent(
        tenant_id=visit.tenant_id, customer_id=visit.customer_id, kind="service_completed", subject_id=visit.id,
    ))
