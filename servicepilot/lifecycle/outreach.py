from datetime import UTC, datetime, time, timedelta
from functools import partial
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from servicepilot.appointments.models import Appointment
from servicepilot.config import SIMULATED_RECIPIENT, Settings
from servicepilot.conversations.models import Conversation, Message
from servicepilot.conversations.service import resolve_customer
from servicepilot.customers.models import Customer
from servicepilot.guided.models import APPOINTMENT_JOURNEY, DemoRun
from servicepilot.guided.session import work_allowed
from servicepilot.lifecycle.feedback import issue_link
from servicepilot.lifecycle.models import MaintenanceDue, Outreach, ServiceVisit, Survey
from servicepilot.sms.models import SMSConsent
from servicepilot.sms.policy import consent_for, is_suppressed
from servicepilot.staff.consultations import unfinished_customer_turn
from servicepilot.tenancy.models import Tenant
from servicepilot.vehicles.models import Vehicle

BATCH = 20
PREFERENCES = {
    "appointment": Customer.appointment_reminders,
    "maintenance": Customer.maintenance_reminders,
    "feedback": Customer.feedback_requests,
}


def window(now: datetime, dealer: Tenant, settings: Settings) -> tuple[datetime, datetime]:
    zone = ZoneInfo(dealer.timezone)
    day = now.astimezone(zone).date()
    return (
        datetime.combine(day, time(settings.outreach_start_hour), zone).astimezone(UTC),
        datetime.combine(day, time(settings.outreach_end_hour), zone).astimezone(UTC),
    )


def scheduled_time(kind: str, when: datetime, dealer: Tenant, settings: Settings) -> datetime:
    start, end = window(when, dealer, settings)
    if when >= end:
        if kind == "appointment":
            return end - timedelta(minutes=15)
        return window(when + timedelta(days=1), dealer, settings)[0]
    return max(start, when)


def source_filter(model, column, kind, *conditions):
    return select(model, Tenant).join(Tenant, Tenant.id == model.tenant_id).join(Customer, and_(
        Customer.tenant_id == model.tenant_id, Customer.id == model.customer_id,
    )).where(
        Tenant.proactive_outreach, PREFERENCES[kind], work_allowed(model.tenant_id), *conditions,
        ~exists(select(Outreach.id).where(
            Outreach.tenant_id == model.tenant_id, column == model.id,
            *([Outreach.appointment_start == Appointment.scheduled_start,
               Outreach.dedupe_key == func.concat("appointment:", Appointment.id, ":", func.extract("epoch", Appointment.updated_at))]
              if kind == "appointment" else []),
        )),
    ).order_by(model.id).limit(BATCH)


async def discover(
    session: AsyncSession, settings: Settings, now: datetime, *, simulation_customer_id: UUID | None = None,
    journey_appointment_id: UUID | None = None,
) -> bool:
    lead = timedelta(hours=settings.appointment_reminder_hours)
    journey = exists(select(DemoRun.id).where(
        DemoRun.tenant_id == Appointment.tenant_id, DemoRun.scenario == APPOINTMENT_JOURNEY,
    ))
    # A confirmation can commit the new appointment time before its execution finishes.
    # Wait for that turn to finish before scheduling the immediate demo reminder.
    customer_turn_pending = exists(select(Conversation.id).where(
        Conversation.tenant_id == Appointment.tenant_id, Conversation.customer_id == Appointment.customer_id,
        Conversation.status == "open", unfinished_customer_turn(Conversation.tenant_id, Conversation.id),
    ))
    appointment_scope = (journey, Appointment.id == journey_appointment_id,
                         Appointment.customer_id == simulation_customer_id, ~customer_turn_pending) if journey_appointment_id else (
        ~journey, Appointment.scheduled_start <= now + lead + timedelta(days=1),
    )
    queries = {
        "appointment": source_filter(
            Appointment, Outreach.appointment_id, "appointment", Appointment.status == "scheduled",
            Appointment.scheduled_start > now + timedelta(hours=1),
            *appointment_scope,
        ).add_columns(func.concat("appointment:", Appointment.id, ":", func.extract("epoch", Appointment.updated_at))),
        "maintenance": source_filter(
            MaintenanceDue, Outreach.maintenance_id, "maintenance",
            MaintenanceDue.due_date.between(now.date() - timedelta(days=7), now.date() + timedelta(days=2)),
            MaintenanceDue.completed_visit_id.is_(None),
        ),
        "feedback": source_filter(
            Survey, Outreach.survey_id, "feedback",
            Survey.expires_at > now, Survey.submitted_at.is_(None),
        ).join(ServiceVisit, and_(ServiceVisit.tenant_id == Survey.tenant_id, ServiceVisit.id == Survey.visit_id))
        .where(ServiceVisit.completed_at > now - timedelta(days=7)).add_columns(ServiceVisit),
    }
    created = False
    for kind, query in queries.items():
        if journey_appointment_id and kind != "appointment":
            continue
        if settings.public_demo:
            query = query.where(work_allowed(Tenant.id, demo_only=True))
        if simulation_customer_id is not None:
            model = {"appointment": Appointment, "maintenance": MaintenanceDue, "feedback": Survey}[kind]
            query = query.where(model.customer_id == simulation_customer_id)
        for record, dealer, *extra in (await session.execute(query)).all():
            vehicle_id = record.vehicle_id if kind != "feedback" else extra[0].vehicle_id
            source = {f"{kind}_id": record.id} if kind != "feedback" else {"survey_id": record.id}
            key = f"{kind}:{record.id}"
            if kind == "appointment":
                key = extra[0]
                when = record.scheduled_start - lead
                source["appointment_start"] = record.scheduled_start
                expires = record.scheduled_start - timedelta(hours=1)
            elif kind == "maintenance":
                when = datetime.combine(record.due_date, time(settings.outreach_start_hour), ZoneInfo(dealer.timezone))
                expires = when + timedelta(days=7)
            else:
                when = extra[0].completed_at + timedelta(hours=2)
                expires = min(record.expires_at, when + timedelta(days=7))
            scheduled = scheduled_time(kind, when, dealer, settings)
            if simulation_customer_id is not None:
                scheduled = now
            if kind == "appointment":
                expires = min(expires, scheduled + timedelta(hours=8))
            row = Outreach(
                tenant_id=dealer.id, customer_id=record.customer_id, vehicle_id=vehicle_id, kind=kind,
                dedupe_key=key, scheduled_at=scheduled, expires_at=expires,
                simulation_immediate=simulation_customer_id is not None, **source,
            )
            reason, _, _, _, _ = await eligibility(session, settings, row, now)
            state = "suppressed" if reason else "scheduled"
            result = await session.execute(insert(Outreach).values(
                tenant_id=row.tenant_id, customer_id=row.customer_id, vehicle_id=row.vehicle_id,
                kind=kind, dedupe_key=key, scheduled_at=scheduled, expires_at=expires,
                simulation_immediate=row.simulation_immediate, **source,
                state=state, reason=reason, processed_at=now if reason else None,
            ).on_conflict_do_nothing(index_elements=[Outreach.tenant_id, Outreach.dedupe_key]))
            created |= bool(result.rowcount)
    return created


async def eligibility(session: AsyncSession, settings: Settings, row: Outreach, now: datetime):
    dealer = await session.get(Tenant, row.tenant_id)
    customer = await session.scalar(select(Customer).where(
        Customer.tenant_id == row.tenant_id, Customer.id == row.customer_id,
    ))
    vehicle = await session.scalar(select(Vehicle).where(
        Vehicle.tenant_id == row.tenant_id, Vehicle.customer_id == row.customer_id, Vehicle.id == row.vehicle_id,
    ))
    result = partial(_decision, dealer, customer, vehicle)
    if settings.sms_transport != "simulation" or not settings.enable_sms_simulation or dealer is None or not dealer.proactive_outreach:
        return result("outreach_disabled")
    if customer is None or vehicle is None:
        return result("identity_changed")
    if row.expires_at <= now:
        return result("outreach_expired")
    if not getattr(customer, PREFERENCES[row.kind].key):
        return result("outreach_preference")
    resolution, resolved = await resolve_customer(session, row.tenant_id, customer.phone_number)
    if resolution != "resolved" or resolved.id != customer.id:
        return result("identity_changed")
    consent = await consent_for(session, row.tenant_id, "simulation", customer.phone_number, SIMULATED_RECIPIENT)
    if is_suppressed(consent, row.processed_at or now):
        return result("sms_suppressed")
    if row.kind != "feedback" and vehicle.ownership_reported_at is not None:
        return result("former_vehicle")
    if row.kind == "maintenance" and customer.service_relationship != "active":
        return result("service_relationship_changed")
    if row.kind == "appointment":
        source = await session.scalar(select(Appointment).where(
            Appointment.tenant_id == row.tenant_id, Appointment.customer_id == row.customer_id,
            Appointment.id == row.appointment_id, Appointment.vehicle_id == row.vehicle_id,
            func.concat("appointment:", Appointment.id, ":", func.extract("epoch", Appointment.updated_at)) == row.dedupe_key,
        ))
        if source is None or source.status != "scheduled" or source.scheduled_start != row.appointment_start:
            return result("appointment_changed")
    elif row.kind == "maintenance":
        source = await session.scalar(select(MaintenanceDue).where(
            MaintenanceDue.tenant_id == row.tenant_id, MaintenanceDue.customer_id == row.customer_id,
            MaintenanceDue.id == row.maintenance_id, MaintenanceDue.vehicle_id == row.vehicle_id,
        ))
        if source is None or source.completed_visit_id is not None:
            return result("maintenance_completed")
        already_scheduled = await session.scalar(select(exists().where(
            Appointment.tenant_id == row.tenant_id, Appointment.customer_id == row.customer_id,
            Appointment.vehicle_id == row.vehicle_id, Appointment.status == "scheduled",
            Appointment.scheduled_start > now, func.lower(Appointment.service_type) == source.service_type.lower(),
        )))
        if already_scheduled:
            return result("maintenance_already_scheduled")
        recent = await session.scalar(select(exists().where(
            Outreach.tenant_id == row.tenant_id, Outreach.customer_id == row.customer_id,
            Outreach.vehicle_id == row.vehicle_id, Outreach.kind == "maintenance", Outreach.state == "queued",
            Outreach.maintenance_id != source.id, Outreach.processed_at >= now - timedelta(days=30),
        )))
        if recent:
            return result("maintenance_recently_contacted")
    else:
        source = await session.scalar(select(Survey).join(ServiceVisit, and_(
            ServiceVisit.id == Survey.visit_id, ServiceVisit.tenant_id == Survey.tenant_id,
            ServiceVisit.customer_id == Survey.customer_id,
        )).where(
            Survey.tenant_id == row.tenant_id, Survey.customer_id == row.customer_id,
            Survey.id == row.survey_id, ServiceVisit.vehicle_id == row.vehicle_id,
        ))
        if source is None or source.submitted_at is not None or source.expires_at <= now:
            return result("survey_unavailable")
    return result(None, source)


def _decision(dealer, customer, vehicle, reason, source=None):
    return reason, dealer, customer, vehicle, source


async def queue_due(session: AsyncSession, settings: Settings, now: datetime, customer_id: UUID | None = None) -> bool:
    from servicepilot.sms.delivery import enqueue_reply

    stale_appointment = (Outreach.kind == "appointment") & ~exists(select(Appointment.id).where(
        Appointment.tenant_id == Outreach.tenant_id, Appointment.id == Outreach.appointment_id,
        Appointment.status == "scheduled", Appointment.scheduled_start == Outreach.appointment_start,
        func.concat("appointment:", Appointment.id, ":", func.extract("epoch", Appointment.updated_at))
        == Outreach.dedupe_key,
    ))
    changed_vehicle = (Outreach.kind != "feedback") & exists(select(Vehicle.id).where(
        Vehicle.tenant_id == Outreach.tenant_id, Vehicle.customer_id == Outreach.customer_id,
        Vehicle.id == Outreach.vehicle_id, Vehicle.ownership_reported_at.is_not(None),
    ))
    changed_relationship = (Outreach.kind == "maintenance") & exists(select(Customer.id).where(
        Customer.tenant_id == Outreach.tenant_id, Customer.id == Outreach.customer_id,
        Customer.service_relationship != "active",
    ))
    stopped = exists(select(SMSConsent.id).select_from(SMSConsent).join(Customer, and_(
        SMSConsent.tenant_id == Customer.tenant_id, SMSConsent.sender == Customer.phone_number,
    )).where(
        SMSConsent.tenant_id == Outreach.tenant_id, Customer.id == Outreach.customer_id,
        SMSConsent.channel == "simulation", SMSConsent.recipient == SIMULATED_RECIPIENT, SMSConsent.suppressed,
    ))
    due = select(Outreach).where(
        Outreach.state == "scheduled",
        work_allowed(Outreach.tenant_id, demo_only=settings.public_demo),
        or_(Outreach.scheduled_at <= now, stale_appointment, changed_vehicle, changed_relationship, stopped),
    )
    if customer_id is not None:
        due = due.where(Outreach.customer_id == customer_id)
    rows = (await session.scalars(due.order_by(Outreach.scheduled_at, Outreach.id).limit(1)
                                  .with_for_update(skip_locked=True))).all()
    for row in rows:
        # Share the inbound serialization point to create/reuse the same SMS thread and see opt-outs.
        await session.execute(select(func.pg_advisory_xact_lock(
            func.hashtextextended(f"servicepilot:inbound:{row.tenant_id}", 0)
        )))
        reason, dealer, customer, vehicle, source = await eligibility(session, settings, row, now)
        if reason:
            retire(row, reason, now)
            continue
        if row.scheduled_at > now:
            continue
        start, end = window(now, dealer, settings)
        if not row.simulation_immediate and not start <= now < end:
            row.scheduled_at = start if now < start else window(now + timedelta(days=1), dealer, settings)[0]
            if row.scheduled_at >= row.expires_at:
                retire(row, "outreach_expired", now)
            continue
        conversation = await session.scalar(select(Conversation).where(
            Conversation.tenant_id == row.tenant_id, Conversation.status == "open",
            Conversation.sender_number == customer.phone_number, Conversation.recipient_number == SIMULATED_RECIPIENT,
        ).with_for_update())
        if conversation is None:
            conversation = Conversation(
                tenant_id=row.tenant_id, customer_id=customer.id, customer_resolution="resolved",
                sender_number=customer.phone_number, recipient_number=SIMULATED_RECIPIENT,
            )
            session.add(conversation)
            await session.flush()
        elif conversation.customer_id not in (None, customer.id):
            retire(row, "identity_changed", now)
            continue
        row.conversation_id = conversation.id
        if conversation.owner != "ai":
            retire(row, "human_owned", now)
            continue
        if await session.scalar(select(unfinished_customer_turn(row.tenant_id, conversation.id))):
            row.scheduled_at = now + timedelta(minutes=2)
            continue
        conversation.customer_resolution = "resolved"
        conversation.customer_id = customer.id
        body = await outreach_body(session, settings, row, dealer, vehicle, source)
        if body is None:
            retire(row, "survey_unavailable", now)
            continue
        message = Message(
            tenant_id=row.tenant_id, conversation_id=conversation.id, direction="outbound", provider="simulation",
            from_number=SIMULATED_RECIPIENT, to_number=customer.phone_number, body=body, occurred_at=now, created_at=now,
        )
        session.add(message)
        await session.flush()
        enqueue_reply(session, message, ownership_version=conversation.ownership_version)
        row.message_id, row.processed_at, row.state = message.id, now, "queued"
    return bool(rows)


def retire(row: Outreach, reason: str, now: datetime) -> None:
    row.state = "cancelled" if reason == "appointment_changed" else "suppressed"
    row.reason, row.processed_at = reason, now


async def outreach_body(session, settings, row, dealer, vehicle, source):
    car = f"{vehicle.make} {vehicle.model}"
    if row.kind == "appointment":
        local = source.scheduled_start.astimezone(ZoneInfo(dealer.timezone))
        return (f"{dealer.name} reminder: Your {car} is scheduled for {source.service_type} "
                f"on {local:%a, %b %d at %I:%M %p %Z}. Does that still work for you?")
    if row.kind == "maintenance":
        return (f"{dealer.name}: Our service records show your {car} is due for {source.service_type}. "
                "Would you like to schedule a visit?")
    survey = await session.scalar(select(Survey).where(
        Survey.tenant_id == row.tenant_id, Survey.customer_id == row.customer_id, Survey.id == source.id,
    ).with_for_update().execution_options(populate_existing=True))
    if survey.submitted_at is not None:
        return None
    link = issue_link(survey, settings.feedback_origin)
    return (f"Thanks for visiting {dealer.name}! Tell us about your service visit at {link}\n"
            "If it's easier, reply here with your feedback and I can fill out and submit the form for you.")


async def dispatch_reason(session: AsyncSession, settings: Settings, row: Outreach) -> str | None:
    now = await session.scalar(select(func.clock_timestamp()))
    reason, dealer, _, _, _ = await eligibility(session, settings, row, now)
    if reason is None and row.state != "queued":
        reason = "outreach_suppressed"
    if reason is None:
        start, end = window(now, dealer, settings)
        if not row.simulation_immediate and not start <= now < end:
            reason = "outside_messaging_hours"
    if reason is not None:
        retire(row, reason, now)
    return reason


async def process_outreach(sessions, settings: Settings) -> bool:
    if not settings.enable_sms_simulation or settings.sms_transport != "simulation":
        return False
    async with sessions.begin() as session:
        now = await session.scalar(select(func.clock_timestamp()))
        discovered = await discover(session, settings, now)
    async with sessions.begin() as session:
        now = await session.scalar(select(func.clock_timestamp()))
        queued = await queue_due(session, settings, now)
    return discovered or queued
