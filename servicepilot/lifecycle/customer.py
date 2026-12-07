from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from servicepilot.conversations.models import Conversation
from servicepilot.customers.models import Customer
from servicepilot.lifecycle.feedback import survey_view
from servicepilot.lifecycle.models import LifecycleEvent, Outreach, ServiceVisit, Survey
from servicepilot.sms.models import SMSDelivery
from servicepilot.tenancy.models import Tenant
from servicepilot.vehicles.models import Vehicle


async def customer_surveys(session, conversation, now, survey_id=None, *, lock=False):
    query = select(Survey, ServiceVisit).join(ServiceVisit, (
        (ServiceVisit.tenant_id == Survey.tenant_id) & (ServiceVisit.customer_id == Survey.customer_id)
        & (ServiceVisit.id == Survey.visit_id)
    )).join(Outreach, (
        (Outreach.tenant_id == Survey.tenant_id) & (Outreach.customer_id == Survey.customer_id)
        & (Outreach.survey_id == Survey.id) & (Outreach.conversation_id == conversation.id)
    )).join(SMSDelivery, (
        (SMSDelivery.id == Outreach.message_id) & (SMSDelivery.tenant_id == Outreach.tenant_id)
        & (SMSDelivery.conversation_id == Outreach.conversation_id)
    )).where(
        Survey.tenant_id == conversation.tenant_id, Survey.customer_id == conversation.customer_id,
        SMSDelivery.status == "delivered",
    )
    if survey_id is not None:
        query = query.where(Survey.id == survey_id)
    else:
        query = query.where(Survey.expires_at > now)
    if lock:
        query = query.with_for_update(of=Survey)
    return (await session.execute(query.order_by(ServiceVisit.completed_at.desc()).limit(10))).all()


async def advisor_lifecycle(session, conversation, customer_id, now):
    if customer_id is None or conversation.customer_id != customer_id:
        return {}
    customer = await session.get_one(Customer, customer_id)
    rows = (await session.scalars(select(Outreach).join(SMSDelivery, (
        (SMSDelivery.id == Outreach.message_id) & (SMSDelivery.tenant_id == Outreach.tenant_id)
        & (SMSDelivery.conversation_id == Outreach.conversation_id)
    )).where(
        Outreach.tenant_id == conversation.tenant_id, Outreach.customer_id == customer_id,
        Outreach.conversation_id == conversation.id, SMSDelivery.status == "delivered",
    ).order_by(SMSDelivery.delivered_at.desc()).limit(5))).all()
    surveys = await customer_surveys(session, conversation, now)
    zone = ZoneInfo((await session.get_one(Tenant, conversation.tenant_id)).timezone)
    vehicles = (await session.scalars(select(Vehicle).where(
        Vehicle.tenant_id == conversation.tenant_id, Vehicle.customer_id == customer_id,
    ).order_by(Vehicle.ownership_reported_at.asc().nulls_first(), Vehicle.id).limit(20))).all()
    return {
        "relationship": customer.service_relationship,
        "vehicles": [{"id": str(vehicle.id), "make": vehicle.make, "model": vehicle.model, "year": vehicle.model_year,
                      "ownership": "former" if vehicle.ownership_reported_at else "current"} for vehicle in vehicles],
        "recent_outreach": [{
            "kind": row.kind, "vehicle_id": str(row.vehicle_id),
            "appointment_id": str(row.appointment_id) if row.appointment_id else None,
            "appointment_start": row.appointment_start.astimezone(zone).isoformat() if row.appointment_start else None,
            "survey_id": str(row.survey_id) if row.survey_id else None,
        } for row in rows],
        "surveys": [survey_view(survey, visit) for survey, visit in surveys],
    }


async def report_former_vehicle(
    session: AsyncSession, conversation: Conversation, message_id: UUID,
    vehicle_id: UUID, ended_on: date | None, now: datetime,
) -> str:
    vehicle = await session.scalar(select(Vehicle).where(
        Vehicle.tenant_id == conversation.tenant_id, Vehicle.customer_id == conversation.customer_id,
        Vehicle.id == vehicle_id,
    ).with_for_update())
    if vehicle is None:
        return "not_found"
    if vehicle.ownership_reported_at is not None:
        return "already_updated"
    dealer = await session.get_one(Tenant, conversation.tenant_id)
    if ended_on is not None and ended_on > now.astimezone(ZoneInfo(dealer.timezone)).date():
        return "invalid_date"
    vehicle.ownership_ended_on = ended_on
    vehicle.ownership_reported_at = now
    session.add(LifecycleEvent(
        tenant_id=conversation.tenant_id, customer_id=conversation.customer_id, conversation_id=conversation.id,
        message_id=message_id, kind="former_vehicle", subject_id=vehicle.id,
        details={"source": "customer_sms", "vehicle": f"{vehicle.make} {vehicle.model}"},
    ))
    return "updated"


async def report_relationship(session, conversation, message_id, status):
    customer = await session.scalar(select(Customer).where(
        Customer.tenant_id == conversation.tenant_id, Customer.id == conversation.customer_id,
    ).with_for_update())
    if customer.service_relationship == status:
        return "already_updated"
    previous = customer.service_relationship
    customer.service_relationship = status
    session.add(LifecycleEvent(
        tenant_id=conversation.tenant_id, customer_id=customer.id, conversation_id=conversation.id,
        message_id=message_id, kind="relationship_changed", subject_id=customer.id,
        details={"previous": previous, "status": status, "source": "customer_sms"},
    ))
    return "updated"
