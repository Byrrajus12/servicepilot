"""Tenant-scoped read models for the employee workspace."""

from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import AwareDatetime
from sqlalchemy import and_, case, exists, func, literal, or_, select, tuple_, union_all

from servicepilot.appointments.models import Appointment
from servicepilot.appointments.schemas import AppointmentResponse
from servicepilot.config import SIMULATED_RECIPIENT
from servicepilot.conversations.models import Conversation, Message
from servicepilot.conversations.pending import AppointmentActionResult
from servicepilot.customers.models import Customer
from servicepilot.lifecycle.models import LifecycleEvent, MaintenanceDue, Outreach, ServiceVisit, Survey
from servicepilot.lifecycle.schemas import MaintenanceSummary, OutreachSummary, Page, ServiceHistoryEntry
from servicepilot.sms.models import SMSDelivery
from servicepilot.sms.policy import consent_for
from servicepilot.staff.auth import EmployeeTransaction
from servicepilot.staff.consultations import followup_status, with_followup
from servicepilot.staff.models import Consultation, OwnershipEvent, StaffNote
from servicepilot.staff.routes import StaffRoute, consultation_view, conversation_view, get_thread, waiting_filter
from servicepilot.tenancy.models import Tenant
from servicepilot.vehicles.models import Vehicle

router = APIRouter(prefix="/staff/hub", tags=["staff hub"], route_class=StaffRoute)
Limit = Annotated[int, Query(ge=1, le=50)]
Offset = Annotated[int, Query(ge=0, le=2_147_483_647)]
Search = Annotated[str, Query(max_length=120)]
Filter = Literal["all", "mine", "unassigned", "attention", "ai", "human"]


def page_of(rows: list, offset: int, limit: int) -> dict:
    return {"items": rows[:limit], "next_offset": offset + limit if len(rows) > limit else None}


def bounds(day: date, days: int, timezone: str) -> tuple[datetime, datetime]:
    zone = ZoneInfo(timezone)
    return (
        datetime.combine(day, time.min, zone),
        datetime.combine(day + timedelta(days=days), time.min, zone),
    )


def customer_view(customer: Customer) -> dict:
    return {"id": customer.id, "name": customer.name, "phone_number": customer.phone_number}


def vehicle_view(vehicle: Vehicle) -> dict:
    return {key: getattr(vehicle, key) for key in ("id", "make", "model", "model_year")}


def redact_feedback(body):
    return func.regexp_replace(body, '/feedback#[A-Za-z0-9_-]{43}', '/feedback [private link]', 'g')


def customer_join():
    duplicate = Customer.__table__.alias("duplicate_phone")
    return and_(
        Customer.id == Conversation.customer_id, Customer.tenant_id == Conversation.tenant_id,
        or_(Conversation.sender_number.is_(None), Customer.phone_number == Conversation.sender_number),
        or_(Conversation.sender_number.is_(None), ~exists().where(
            duplicate.c.tenant_id == Customer.tenant_id, duplicate.c.phone_number == Customer.phone_number,
            duplicate.c.id != Customer.id,
        )),
    )


def demo_enabled(request: Request, dealer: Tenant) -> bool:
    from servicepilot.seed import DEALERSHIPS

    settings = request.app.state.settings
    return (
        settings.staff_browser_origin is not None and settings.enable_staff_sms_demo
        and settings.enable_sms_simulation and settings.sms_transport == "simulation"
        and dealer.slug in {slug for slug, _, _ in DEALERSHIPS}
    )


@router.get("/workspace")
async def workspace(tx: EmployeeTransaction, request: Request) -> dict:
    session, employee, _ = tx
    dealer = await session.get_one(Tenant, employee.tenant_id)
    return {key: getattr(dealer, key) for key in (
        "id", "slug", "name", "timezone", "opens_at", "closes_at", "service_days",
    )} | {"demo_enabled": demo_enabled(request, dealer), "demo_number": SIMULATED_RECIPIENT}


@router.get("/inbox")
async def inbox(
    tx: EmployeeTransaction, filter: Filter = "all", q: Search = "", customer_id: UUID | None = None,
    offset: Offset = 0, limit: Limit = 30,
) -> dict:
    session, employee, _ = tx
    waiting = waiting_filter()
    latest = select(Message.id).where(
        Message.tenant_id == Conversation.tenant_id, Message.conversation_id == Conversation.id,
    ).order_by(Message.occurred_at.desc(), Message.created_at.desc(), Message.id.desc()).limit(1).correlate(
        Conversation,
    ).scalar_subquery()
    query = (
        select(Conversation, Customer.name, redact_feedback(Message.body), Message.occurred_at, SMSDelivery.status, waiting)
        .select_from(Conversation)
        .outerjoin_from(Conversation, Customer, customer_join())
        .outerjoin_from(Conversation, Message, and_(Message.id == latest, Message.tenant_id == Conversation.tenant_id))
        .outerjoin_from(Message, SMSDelivery, and_(SMSDelivery.id == Message.id, SMSDelivery.tenant_id == Message.tenant_id))
        .where(Conversation.tenant_id == employee.tenant_id)
    )
    filters = {
        "mine": Conversation.assigned_employee_id == employee.id,
        "unassigned": Conversation.assigned_employee_id.is_(None),
        "attention": exists().where(
            Consultation.tenant_id == Conversation.tenant_id, Consultation.conversation_id == Conversation.id,
            Consultation.status == "open",
        ),
        "ai": Conversation.owner == "ai", "human": Conversation.owner == "human",
    }
    if filter != "all":
        query = query.where(filters[filter])
    if q.strip():
        query = query.where(or_(
            Customer.name.icontains(q.strip(), autoescape=True),
            Conversation.sender_number.icontains(q.strip(), autoescape=True),
            redact_feedback(Message.body).icontains(q.strip(), autoescape=True),
        ))
    if customer_id is not None:
        query = query.where(Customer.id == customer_id)
    rows = await session.execute(query.order_by(
        func.coalesce(Message.occurred_at, Conversation.updated_at).desc(), Conversation.id.desc(),
    ).offset(offset).limit(limit + 1))
    return page_of([
        conversation_view(thread, needs_staff) | {
            "customer_name": name, "sender_number": thread.sender_number, "preview": body,
            "last_activity": occurred_at or thread.updated_at, "delivery_status": delivery,
        } for thread, name, body, occurred_at, delivery, needs_staff in rows
    ], offset, limit)


def delivery_join():
    return and_(
        SMSDelivery.id == Message.id, SMSDelivery.tenant_id == Message.tenant_id,
        SMSDelivery.conversation_id == Message.conversation_id,
    )


def timeline_message_rows(tenant: UUID, conversation: UUID):
    return select(
        Message.id, Message.occurred_at.label("at"), case(
            (Message.direction == "inbound", "customer"),
            (Message.employee_id.is_not(None), "employee"),
            (Outreach.kind.is_not(None), func.concat("outreach_", Outreach.kind)), else_="advisor",
        ).label("kind"), redact_feedback(Message.body).label("body"), Message.employee_id, SMSDelivery.status.label("status"),
    ).select_from(Message).outerjoin(SMSDelivery, delivery_join()).outerjoin(Outreach, and_(
        Outreach.message_id == Message.id, Outreach.tenant_id == Message.tenant_id,
        Outreach.conversation_id == Message.conversation_id,
    )).where(
        Message.tenant_id == tenant, Message.conversation_id == conversation,
    )


@router.get("/conversations/{conversation_id}/timeline")
async def timeline(
    conversation_id: UUID, tx: EmployeeTransaction, limit: Limit = 40,
    before_at: AwareDatetime | None = None, before_id: UUID | None = None,
) -> dict:
    session, employee, _ = tx
    tenant = employee.tenant_id
    await get_thread(session, employee, conversation_id)

    def scoped(model, *columns):
        return select(*columns).where(model.tenant_id == tenant, model.conversation_id == conversation_id)

    entries = union_all(
        timeline_message_rows(tenant, conversation_id),
        select(LifecycleEvent.id, LifecycleEvent.created_at, literal("lifecycle"), case(
            (LifecycleEvent.kind == "former_vehicle", func.concat(LifecycleEvent.details["vehicle"].as_string(), " marked formerly owned")),
            (LifecycleEvent.kind == "relationship_changed", case(
                (LifecycleEvent.details["status"].as_string() == "relocated", "Customer relocated"),
                else_="Customer services elsewhere",
            )),
            else_="Service feedback submitted",
        ), literal(None), literal(None)).where(
            LifecycleEvent.tenant_id == tenant, or_(
                LifecycleEvent.conversation_id == conversation_id,
                and_(LifecycleEvent.kind == "survey_submitted", LifecycleEvent.conversation_id.is_(None),
                     exists().where(Outreach.tenant_id == tenant, Outreach.conversation_id == conversation_id,
                                    Outreach.survey_id == LifecycleEvent.subject_id)),
            ),
        ),
        scoped(StaffNote, StaffNote.id, StaffNote.created_at, literal("note"), StaffNote.body,
               StaffNote.employee_id, literal(None)),
        scoped(OwnershipEvent, OwnershipEvent.id, OwnershipEvent.created_at, literal("ownership"),
               case(
                   (OwnershipEvent.previous_owner == OwnershipEvent.owner, "Assignment changed"),
                   (OwnershipEvent.owner == "ai", "Returned to AI"),
                   else_="Employee took ownership",
               ), OwnershipEvent.employee_id, OwnershipEvent.owner),
        scoped(AppointmentActionResult, AppointmentActionResult.id, AppointmentActionResult.created_at,
               literal("appointment"), func.concat(
                   AppointmentActionResult.proposal["service_type"].as_string(), " · ",
                   AppointmentActionResult.proposal["kind"].as_string(),
               ), literal(None), AppointmentActionResult.outcome),
    ).subquery()
    query = select(entries)
    if (before_at is None) != (before_id is None):
        raise HTTPException(422, "Provide both timeline cursor fields")
    if before_at is not None:
        query = query.where(tuple_(entries.c.at, entries.c.id) < (before_at, before_id))
    rows = (await session.execute(query.order_by(entries.c.at.desc(), entries.c.id.desc()).limit(limit + 1))).mappings().all()
    return {
        "items": [dict(row) for row in rows[:limit]],
        "before": {"before_at": rows[limit - 1]["at"], "before_id": rows[limit - 1]["id"]} if len(rows) > limit else None,
    }


@router.get("/customers")
async def customers(tx: EmployeeTransaction, q: Search = "", offset: Offset = 0, limit: Limit = 25) -> dict:
    session, employee, _ = tx
    query = select(Customer).where(Customer.tenant_id == employee.tenant_id)
    if q.strip():
        query = query.where(or_(
            Customer.name.icontains(q.strip(), autoescape=True),
            Customer.phone_number.icontains(q.strip(), autoescape=True),
        ))
    rows = await session.scalars(query.order_by(func.lower(Customer.name), Customer.id).offset(offset).limit(limit + 1))
    return page_of([customer_view(row) for row in rows], offset, limit)


@router.get("/customers/{customer_id}")
async def customer_detail(customer_id: UUID, tx: EmployeeTransaction, offset: Offset = 0, limit: Limit = 20) -> dict:
    session, employee, _ = tx
    customer = await session.scalar(select(Customer).where(Customer.tenant_id == employee.tenant_id, Customer.id == customer_id))
    if customer is None:
        raise HTTPException(404, "Customer not found")
    rows = await session.scalars(select(Vehicle).where(
        Vehicle.tenant_id == employee.tenant_id, Vehicle.customer_id == customer.id,
    ).order_by(Vehicle.model_year.desc(), Vehicle.id).offset(offset).limit(limit + 1))
    dealer = await session.get_one(Tenant, employee.tenant_id)
    consent = await consent_for(session, employee.tenant_id, "simulation", customer.phone_number, SIMULATED_RECIPIENT)
    return customer_view(customer) | {
        "outreach_enabled": dealer.proactive_outreach,
        "sms_suppressed": bool(consent and consent.suppressed),
        "relationship": customer.service_relationship,
        "preferences": {
            "appointment": customer.appointment_reminders, "maintenance": customer.maintenance_reminders,
            "feedback": customer.feedback_requests,
        },
        "vehicles": page_of([
            vehicle_view(vehicle) | {
                "ownership": "former" if vehicle.ownership_reported_at is not None else "current",
                "ownership_ended_on": vehicle.ownership_ended_on, "ownership_reported_at": vehicle.ownership_reported_at,
            } for vehicle in rows
        ], offset, limit),
    }


def outreach_status(job: Outreach, delivery: SMSDelivery | None) -> str:
    if job.state != "queued" or delivery is None or delivery.status == "pending":
        return job.state
    if delivery.status == "failed" and delivery.error_code in {
        "sms_suppressed", "prompt_expired", "identity_changed", "ownership_changed",
        "ownership_or_lease_changed", "conversation_closed",
    }:
        return "suppressed"
    return delivery.status


@router.get("/customers/{customer_id}/service-history", response_model=Page[ServiceHistoryEntry])
async def service_history(customer_id: UUID, tx: EmployeeTransaction, offset: Offset = 0, limit: Limit = 20) -> dict:
    session, employee, _ = tx
    tenant = employee.tenant_id
    rows = await session.execute(select(ServiceVisit, Vehicle, Survey, Outreach, SMSDelivery)
        .select_from(ServiceVisit)
        .join(Vehicle, and_(Vehicle.tenant_id == tenant, Vehicle.customer_id == customer_id,
                           Vehicle.id == ServiceVisit.vehicle_id))
        .outerjoin(Survey, and_(Survey.tenant_id == tenant, Survey.customer_id == customer_id, Survey.visit_id == ServiceVisit.id))
        .outerjoin(Outreach, and_(Outreach.tenant_id == tenant, Outreach.customer_id == customer_id, Outreach.survey_id == Survey.id))
        .outerjoin(SMSDelivery, and_(SMSDelivery.tenant_id == tenant, SMSDelivery.id == Outreach.message_id))
        .where(ServiceVisit.tenant_id == tenant, ServiceVisit.customer_id == customer_id)
        .order_by(ServiceVisit.completed_at.desc(), ServiceVisit.id).offset(offset).limit(limit + 1))
    return page_of([{
        "id": visit.id, "vehicle": vehicle_view(vehicle), "service_type": visit.service_type,
        "completed_at": visit.completed_at,
        "feedback": {
            "invitation": outreach_status(outreach, delivery) if outreach else None,
            "status": "submitted" if survey.submitted_at else "expired" if survey.expires_at <= datetime.now(UTC) else "pending",
            "method": survey.method, "submitted_at": survey.submitted_at, "answers": survey.answers,
        } if survey else None,
    } for visit, vehicle, survey, outreach, delivery in rows], offset, limit)


@router.get("/customers/{customer_id}/maintenance", response_model=Page[MaintenanceSummary])
async def maintenance(customer_id: UUID, tx: EmployeeTransaction, offset: Offset = 0, limit: Limit = 20) -> dict:
    session, employee, _ = tx
    tenant = employee.tenant_id
    rows = await session.execute(select(MaintenanceDue, Vehicle).join(Vehicle, and_(
        Vehicle.tenant_id == tenant, Vehicle.customer_id == customer_id, Vehicle.id == MaintenanceDue.vehicle_id,
    )).where(MaintenanceDue.tenant_id == tenant, MaintenanceDue.customer_id == customer_id)
        .order_by(MaintenanceDue.due_date.desc(), MaintenanceDue.id).offset(offset).limit(limit + 1))
    return page_of([{
        "id": due.id, "vehicle": vehicle_view(vehicle), "service_type": due.service_type,
        "due_date": due.due_date, "completed": due.completed_visit_id is not None,
        "outreach_suppressed_for_former_vehicle": due.completed_visit_id is None and vehicle.ownership_reported_at is not None,
    } for due, vehicle in rows], offset, limit)


@router.get("/outreach", response_model=Page[OutreachSummary])
async def outreach_list(tx: EmployeeTransaction, offset: Offset = 0, limit: Limit = 25) -> dict:
    session, employee, _ = tx
    tenant = employee.tenant_id
    rows = await session.execute(select(Outreach, Customer, Vehicle, SMSDelivery)
        .select_from(Outreach)
        .join(Customer, and_(Customer.tenant_id == tenant, Customer.id == Outreach.customer_id))
        .join(Vehicle, and_(Vehicle.tenant_id == tenant, Vehicle.customer_id == Customer.id, Vehicle.id == Outreach.vehicle_id))
        .outerjoin(SMSDelivery, and_(SMSDelivery.tenant_id == tenant, SMSDelivery.id == Outreach.message_id))
        .where(Outreach.tenant_id == tenant)
        .order_by(Outreach.scheduled_at.desc(), Outreach.id).offset(offset).limit(limit + 1))
    return page_of([{
        "id": job.id, "customer": customer_view(customer), "vehicle": vehicle_view(vehicle), "kind": job.kind,
        "appointment_id": job.appointment_id, "appointment_start": job.appointment_start,
        "conversation_id": job.conversation_id,
        "scheduled_at": job.scheduled_at, "delivered_at": delivery.delivered_at if delivery else None,
        "status": outreach_status(job, delivery),
        "reason": job.reason or (delivery.error_code if delivery else None),
    } for job, customer, vehicle, delivery in rows], offset, limit)


async def appointment_rows(session, tenant, *conditions, offset=0, limit=20, newest=False):
    conversation_id = select(Conversation.id).where(
        Conversation.tenant_id == tenant, Conversation.customer_id == Customer.id,
        or_(Conversation.sender_number.is_(None), Conversation.sender_number == Customer.phone_number),
    ).order_by((Conversation.status == "open").desc(), Conversation.updated_at.desc(), Conversation.id).limit(1).correlate(
        Customer,
    ).scalar_subquery()
    order = Appointment.scheduled_start.desc() if newest else Appointment.scheduled_start.asc()
    rows = await session.execute(select(Appointment, Customer, Vehicle, conversation_id).join(Customer, and_(
        Customer.tenant_id == Appointment.tenant_id, Customer.id == Appointment.customer_id,
    )).join(Vehicle, and_(
        Vehicle.tenant_id == Appointment.tenant_id, Vehicle.customer_id == Appointment.customer_id,
        Vehicle.id == Appointment.vehicle_id,
    )).where(Appointment.tenant_id == tenant, *conditions).order_by(order, Appointment.id).offset(offset).limit(limit))
    return [
        AppointmentResponse.model_validate(appointment).model_dump()
        | {"customer": customer_view(customer), "vehicle": vehicle_view(vehicle), "conversation_id": thread}
        for appointment, customer, vehicle, thread in rows
    ]


@router.get("/appointments")
async def appointments(
    tx: EmployeeTransaction, day: date | None = None, days: Annotated[int, Query(ge=1, le=31)] = 1,
    customer_id: UUID | None = None, status: Literal["scheduled", "completed", "cancelled"] | None = None,
    period: Literal["upcoming", "history"] | None = None, offset: Offset = 0, limit: Limit = 25,
) -> dict:
    session, employee, _ = tx
    conditions = []
    if day is not None:
        if not date(1900, 1, 1) <= day <= date(9998, 12, 31):
            raise HTTPException(422, "Date outside supported range")
        dealer = await session.get_one(Tenant, employee.tenant_id)
        start, end = bounds(day, days, dealer.timezone)
        conditions.extend((Appointment.scheduled_start >= start, Appointment.scheduled_start < end))
    if customer_id is not None:
        conditions.append(Appointment.customer_id == customer_id)
    if status is not None:
        conditions.append(Appointment.status == status)
    if period is not None:
        now = datetime.now(UTC)
        if period == "upcoming":
            conditions.extend((Appointment.scheduled_start >= now, Appointment.status == "scheduled"))
        else:
            conditions.append(or_(Appointment.scheduled_start < now, Appointment.status != "scheduled"))
    rows = await appointment_rows(
        session, employee.tenant_id, *conditions, offset=offset, limit=limit + 1, newest=period == "history",
    )
    return page_of(rows, offset, limit)


@router.get("/overview")
async def overview(tx: EmployeeTransaction) -> dict:
    session, employee, _ = tx
    tenant = employee.tenant_id
    dealer = await session.get_one(Tenant, tenant)
    now = datetime.now(UTC)
    start, end = bounds(now.astimezone(ZoneInfo(dealer.timezone)).date(), 1, dealer.timezone)
    ai, human = (await session.execute(select(
        func.count().filter(Conversation.owner == "ai"), func.count().filter(Conversation.owner == "human"),
    ).where(Conversation.tenant_id == tenant, Conversation.status == "open"))).one()
    open_consultations, attention = (await session.execute(select(
        func.count(), func.count(func.distinct(Consultation.conversation_id)),
    ).where(Consultation.tenant_id == tenant, Consultation.status == "open"))).one()
    today = await session.scalar(select(func.count()).select_from(Appointment).where(
        Appointment.tenant_id == tenant, Appointment.status == "scheduled",
        Appointment.scheduled_start >= start, Appointment.scheduled_start < end,
    ))
    upcoming = await appointment_rows(
        session, tenant, Appointment.scheduled_start >= now, Appointment.status == "scheduled", limit=5,
    )
    return {"ai": ai, "human": human, "open_consultations": open_consultations, "attention": attention,
            "today": today, "upcoming": upcoming}


@router.get("/advisor-activity")
async def advisor_activity(tx: EmployeeTransaction, limit: Limit = 20, offset: Offset = 0) -> dict:
    session, employee, _ = tx
    tenant = employee.tenant_id
    activity = union_all(
        select(
            Message.id, Message.conversation_id, Message.occurred_at.label("at"), literal("sms").label("kind"),
            redact_feedback(Message.body).label("summary"), SMSDelivery.status.label("status"),
        ).join(SMSDelivery, delivery_join()).where(
            Message.tenant_id == tenant, Message.direction == "outbound", Message.employee_id.is_(None),
        ),
        select(
            AppointmentActionResult.id, AppointmentActionResult.conversation_id, AppointmentActionResult.created_at,
            literal("appointment"), func.concat(
                AppointmentActionResult.proposal["service_type"].as_string(), " · ",
                AppointmentActionResult.proposal["kind"].as_string(),
            ), AppointmentActionResult.outcome,
        ).where(AppointmentActionResult.tenant_id == tenant),
    ).subquery()
    rows = (await session.execute(select(activity, Customer.name.label("customer_name")).join(
        Conversation, and_(Conversation.tenant_id == tenant, Conversation.id == activity.c.conversation_id),
    ).outerjoin(Customer, customer_join()).order_by(
        activity.c.at.desc(), activity.c.id.desc(),
    ).offset(offset).limit(limit + 1))).mappings()
    return page_of([dict(row) for row in rows], offset, limit)


@router.get("/consultations")
async def consultation_queue(
    tx: EmployeeTransaction, status: Literal["open", "answered", "resolved", "canceled"] = "open",
    limit: Limit = 25, offset: Offset = 0,
) -> dict:
    session, employee, _ = tx
    query = select(
        Consultation, Conversation.owner, Conversation.status, Customer.name, Conversation.sender_number, redact_feedback(Message.body),
    ).join(Conversation, and_(
        Conversation.tenant_id == Consultation.tenant_id, Conversation.id == Consultation.conversation_id,
    )).outerjoin(Customer, customer_join()).join(Message, and_(
        Message.tenant_id == Consultation.tenant_id, Message.conversation_id == Consultation.conversation_id,
        Message.id == Consultation.inbound_id,
    )).where(Consultation.tenant_id == employee.tenant_id, Consultation.status == status)
    rows = await session.execute(with_followup(query)
        .order_by(Consultation.created_at.desc(), Consultation.id.desc()).offset(offset).limit(limit + 1))
    return page_of([
        consultation_view(item) | {
            "owner": owner, "conversation_status": thread_status,
            "customer_name": name or sender, "customer_request": body,
            "followup_status": followup_status(item, *work),
        } for item, owner, thread_status, name, sender, body, *work in rows
    ], offset, limit)
