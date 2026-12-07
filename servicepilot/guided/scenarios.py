from dataclasses import asdict, dataclass
from datetime import timedelta
from uuid import uuid4, uuid5
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, select

from servicepilot.appointments.models import Appointment
from servicepilot.appointments.service import _daily_slots
from servicepilot.config import SIMULATED_RECIPIENT
from servicepilot.conversations.models import Conversation, Message
from servicepilot.conversations.pending import pending_proposal
from servicepilot.conversations.schemas import InboundSMS
from servicepilot.customers.models import Customer
from servicepilot.guided.models import APPOINTMENT_JOURNEY, DemoAppointmentJourney, DemoRun
from servicepilot.lifecycle.demo import reminder_slot
from servicepilot.lifecycle.models import MaintenanceDue, Outreach, ServiceVisit, Survey
from servicepilot.lifecycle.outreach import discover
from servicepilot.lifecycle.service import complete_appointment
from servicepilot.seed import DEMO_POLICIES, DEMO_SERVICES
from servicepilot.sms.ingest import ingest_sms
from servicepilot.sms.models import SMSDelivery
from servicepilot.sms.policy import consent_for
from servicepilot.staff.consultations import followup_status, with_followup
from servicepilot.staff.models import Consultation, Employee, OwnershipEvent
from servicepilot.tenancy.models import Tenant
from servicepilot.vehicles.models import Vehicle


@dataclass(frozen=True)
class Scenario:
    id: str
    category: str
    title: str
    instruction: str
    suggestion: str | None = None
    destination: str = "/inbox"

    def view(self):
        return asdict(self)


SCENARIOS = {scenario.id: scenario for scenario in (
    Scenario("maintenance-reminder", "Service appointments", "Receive a maintenance reminder",
             "Watch for a reminder that your Ford Escape is due for a tire rotation. Reply if you'd like to arrange a visit.",
             "Can I bring it in next week?", "/outreach"),
    Scenario("book", "Service appointments", "Book an appointment",
             "Your Ford Escape needs an oil change. Find a time and confirm the appointment.",
             "Can I bring my Ford Escape in for an oil change next week?", "/appointments"),
    Scenario("reschedule", "Service appointments", "Reschedule an appointment",
             "Move your upcoming oil change to another time.",
             "Can we move my oil change to Friday afternoon?", "/appointments"),
    Scenario("appointment-reminder", "Service appointments", "Receive an appointment reminder",
             "Watch for your appointment reminder. Reply if you want to confirm or change your plans.",
             "Thanks, that time still works for me.", "/outreach"),
    Scenario("cancel", "Service appointments", "Cancel an appointment",
             "You can no longer make your oil change. Cancel it by text.",
             "I need to cancel my upcoming oil change.", "/appointments"),
    Scenario("sold-vehicle", "Customer relationships", "Report a sold vehicle",
             "You no longer own the Ford Escape. Let the dealership know.",
             "I sold that car a couple months ago.", "/customers"),
    Scenario("relocation", "Customer relationships", "Report relocation",
             "You moved away and no longer use this dealership for routine service.",
             "I moved to California permanently, so I won't be coming in anymore.", "/customers"),
    Scenario("web-feedback", "Customer feedback", "Submit online feedback",
             "Open the feedback link in the dealership’s text and complete the form.", destination="/customers"),
    Scenario("sms-feedback", "Customer feedback", "Submit feedback by SMS",
             "Describe your service visit over text. Include an overall rating when you’re ready.",
             "Everyone was helpful, but I waited almost two hours.", "/customers"),
    Scenario("consultation", "Employee collaboration", "Answer a staff request",
             "Ask whether a loaner is available. When the advisor requests help, open the employee workspace and answer.",
             "Do you have a loaner available on Friday while my car is in the shop?"),
    Scenario("takeover", "Employee collaboration", "Take over a conversation",
             "The customer asks for a front brake pad quote that needs service team input. Take over, reply directly, then return the conversation to AI."),
)}

JOURNEY_COPY = {
    "book": {"instruction": "Book the recommended tire rotation for your Ford Escape, or ask for another service.",
             "suggestion": "Can I bring my Ford Escape in for a tire rotation next week?"},
    "reschedule": {"instruction": "Move the appointment you booked to another time.",
                   "suggestion": "Can we move my appointment to Friday afternoon?"},
    "cancel": {"instruction": "Cancel the appointment you have been managing by text.",
               "suggestion": "I need to cancel my upcoming appointment."},
}

MAINTENANCE = {"maintenance-reminder", "sold-vehicle", "relocation"}
FEEDBACK = {"web-feedback": "web", "sms-feedback": "sms"}
UPCOMING = {"reschedule", "cancel", "appointment-reminder"}
TIMEZONE = "America/Detroit"
PHONE = "+14255550110"


def future_slot(dealer, now):
    zone = ZoneInfo(dealer.timezone)
    local = now.astimezone(zone)
    for days in range(3, 10):
        slots = _daily_slots(dealer, local.date() + timedelta(days=days), zone, "Oil change")
        if slots:
            return slots[0]
    raise RuntimeError("Demo dealership has no future service slots")


async def provision(session, settings, visit, scenario, now):
    run_id = uuid4()
    journey = scenario == APPOINTMENT_JOURNEY
    dealer = Tenant(
        slug=f"guided-{run_id.hex}", name="Maple Crossing Motors", timezone=TIMEZONE,
        service_days=[0, 1, 2, 3, 4, 5, 6], service_capacity=2,
        service_catalog=DEMO_SERVICES, service_policies=DEMO_POLICIES,
        proactive_outreach=journey or scenario in MAINTENANCE | FEEDBACK.keys() | {"appointment-reminder"},
    )
    session.add(dealer)
    await session.flush()
    customer = Customer(
        tenant_id=dealer.id, name="Maya Chen", phone_number=PHONE,
        appointment_reminders=journey or scenario == "appointment-reminder",
        maintenance_reminders=journey or scenario in MAINTENANCE, feedback_requests=scenario in FEEDBACK,
    )
    employee = Employee(
        tenant_id=dealer.id, username="demo-advisor", display_name="Jordan Reed", role="advisor",
        password_hash="0" * 32 + ":" + "0" * 128,
    )
    session.add_all([customer, employee])
    await session.flush()
    ford = Vehicle(id=uuid5(run_id, "ford"), tenant_id=dealer.id, customer_id=customer.id,
                   vin="SPGUIDED000000001", make="Ford", model="Escape", model_year=2022)
    session.add(ford)
    if scenario == "sold-vehicle":
        session.add(Vehicle(id=uuid5(run_id, "toyota"), tenant_id=dealer.id, customer_id=customer.id,
                            vin="SPGUIDED000000002", make="Toyota", model="Camry", model_year=2023))
    await session.flush()

    run = DemoRun(id=run_id, visit_id=visit.id, tenant_id=dealer.id, customer_id=customer.id,
                  employee_id=employee.id, scenario=scenario)
    session.add(run)
    if scenario in UPCOMING:
        slot = (reminder_slot(dealer, settings, now, "Oil change") if scenario == "appointment-reminder"
                else future_slot(dealer, now))
        run.original_start = slot.start
        session.add(Appointment(
            id=uuid5(run_id, "appointment"), tenant_id=dealer.id, customer_id=customer.id, vehicle_id=ford.id,
            service_type="Oil change", scheduled_start=slot.start, scheduled_end=slot.end,
        ))
    if journey or scenario in MAINTENANCE:
        session.add(MaintenanceDue(
            tenant_id=dealer.id, customer_id=customer.id, vehicle_id=ford.id,
            service_type="Tire rotation", due_date=now.astimezone(ZoneInfo(TIMEZONE)).date(),
        ))
    if scenario in FEEDBACK or scenario in {"sold-vehicle", "relocation"}:
        historic = Appointment(
            tenant_id=dealer.id, customer_id=customer.id, vehicle_id=ford.id, service_type="Brake inspection",
            scheduled_start=now - timedelta(hours=4), scheduled_end=now - timedelta(hours=3),
        )
        session.add(historic)
        await session.flush()
        await complete_appointment(session, dealer.id, historic.id, now - timedelta(hours=3))
    if scenario == "takeover":
        await ingest_sms(session, settings, dealer.id, InboundSMS(
            sender_phone=PHONE, recipient_phone=SIMULATED_RECIPIENT, provider="simulation",
            body="How much for front brake pads on my SUV?",
            external_message_id="guided:initial-thread", occurred_at=now - timedelta(minutes=4),
        ))
    await session.flush()
    if journey:
        session.add(DemoAppointmentJourney(tenant_id=dealer.id, customer_id=customer.id, stage="maintenance-reminder"))
        await session.flush()
    if dealer.proactive_outreach:
        await discover(session, settings, now, simulation_customer_id=customer.id)
    return run


def fields(row, *names):
    return {name: getattr(row, name) for name in names} if row is not None else None


async def outreach_state(session, run, customer, *source, latest=False):
    outreach = (await session.execute(select(Outreach, SMSDelivery).outerjoin(SMSDelivery, and_(
        SMSDelivery.tenant_id == Outreach.tenant_id, SMSDelivery.id == Outreach.message_id,
        SMSDelivery.conversation_id == Outreach.conversation_id,
    )).where(
        Outreach.tenant_id == run.tenant_id, Outreach.customer_id == run.customer_id, *source,
    ).order_by(Outreach.created_at.desc() if latest else Outreach.created_at, Outreach.id).limit(1))).first()
    if not outreach:
        return None, False
    job, delivery = outreach
    return {"status": delivery.status if delivery else job.state,
            "delivered_at": delivery.delivered_at if delivery else None, "kind": job.kind}, bool(
        job.state == "queued" and delivery and delivery.provider == "simulation"
        and delivery.status == "delivered" and delivery.delivered_at and delivery.provider_message_id
        and delivery.sender == SIMULATED_RECIPIENT and delivery.recipient == customer.phone_number
    )


async def consultation_state(session, thread):
    rows = (await session.execute(with_followup(select(Consultation), provider="simulation").where(
        Consultation.tenant_id == thread.tenant_id, Consultation.conversation_id == thread.id,
    ).order_by(Consultation.created_at.desc(), Consultation.id.desc()).limit(20))).all()
    projection, completed = [], False
    for consultation, execution_status, retry, delivery_status in rows:
        followup = followup_status(consultation, execution_status, retry, delivery_status)
        completed |= consultation.status == "resolved" and execution_status == "completed" and followup == "delivered"
        projection.append(fields(consultation, "id", "status", "question", "public_fact") | {"followup_status": followup})
    return projection, completed


async def takeover_complete(session, thread, employee_id):
    if thread.owner != "ai":
        return False
    events = (await session.scalars(select(OwnershipEvent).where(
        OwnershipEvent.tenant_id == thread.tenant_id, OwnershipEvent.conversation_id == thread.id,
        OwnershipEvent.employee_id == employee_id, OwnershipEvent.previous_owner != OwnershipEvent.owner,
    ).order_by(OwnershipEvent.ownership_version))).all()
    for before, after in zip(events, events[1:]):
        if before.owner == "human" and after.owner == "ai" and await session.scalar(
            select(Message.id).join(SMSDelivery, and_(SMSDelivery.tenant_id == Message.tenant_id,
                SMSDelivery.conversation_id == Message.conversation_id, SMSDelivery.id == Message.id)).where(
                Message.tenant_id == thread.tenant_id, Message.conversation_id == thread.id,
                Message.employee_id == employee_id, Message.direction == "outbound",
                Message.created_at >= before.created_at, Message.created_at <= after.created_at,
                SMSDelivery.provider == "simulation", SMSDelivery.status == "delivered",
            ).limit(1)
        ):
            return True
    return False


async def employee_sms_status(session, thread, employee_id):
    if thread.owner != "human":
        return None
    taken_at = select(OwnershipEvent.created_at).where(
        OwnershipEvent.tenant_id == thread.tenant_id, OwnershipEvent.conversation_id == thread.id,
        OwnershipEvent.ownership_version <= thread.ownership_version, OwnershipEvent.owner == "human",
        OwnershipEvent.previous_owner == "ai",
    ).order_by(OwnershipEvent.ownership_version.desc()).limit(1).scalar_subquery()
    return await session.scalar(select(SMSDelivery.status).join(Message, and_(
        Message.tenant_id == SMSDelivery.tenant_id, Message.conversation_id == SMSDelivery.conversation_id,
        Message.id == SMSDelivery.id,
    )).where(
        Message.tenant_id == thread.tenant_id, Message.conversation_id == thread.id,
        Message.employee_id == employee_id, Message.direction == "outbound", Message.created_at >= taken_at,
        SMSDelivery.provider == "simulation",
    ).order_by((SMSDelivery.status == "delivered").desc(), Message.created_at.desc(), Message.id).limit(1))


async def state(session, run, now, *, stage=None, appointment=None):
    tenant, customer_id, scenario = run.tenant_id, run.customer_id, stage or run.scenario
    customer = await session.get_one(Customer, customer_id)
    thread = await session.scalar(select(Conversation).where(
        Conversation.tenant_id == tenant, Conversation.customer_id == customer_id,
        Conversation.sender_number == PHONE, Conversation.recipient_number == SIMULATED_RECIPIENT,
    ).order_by(Conversation.updated_at.desc()).limit(1))
    ford_id = uuid5(run.id, "ford")
    vehicles = (await session.scalars(select(Vehicle).where(
        Vehicle.tenant_id == tenant, Vehicle.customer_id == customer_id,
    ).order_by(Vehicle.make))).all()
    appointments = (await session.scalars(select(Appointment).where(
        Appointment.tenant_id == tenant, Appointment.customer_id == customer_id,
        Appointment.status != "completed",
    ).order_by(Appointment.scheduled_start).limit(20))).all()
    original = appointment if stage else (
        await session.get(Appointment, uuid5(run.id, "appointment")) if scenario in UPCOMING else None
    )
    booked_services = {
        item.service_type.casefold() for item in appointments
        if item.vehicle_id == ford_id and item.status == "scheduled" and item.scheduled_start > now
    }
    changed = original is not None and (original.status == "cancelled" or
        (original.status == "scheduled" and original.scheduled_start != run.original_start))
    maintenance = None
    if scenario in MAINTENANCE:
        maintenance = await session.scalar(select(MaintenanceDue).where(
            MaintenanceDue.tenant_id == tenant, MaintenanceDue.customer_id == customer_id,
            MaintenanceDue.vehicle_id == ford_id, MaintenanceDue.service_type == "Tire rotation",
        ).order_by(MaintenanceDue.created_at, MaintenanceDue.id).limit(1))
    eligible, completed = None, False
    projection = {
        "timezone": TIMEZONE, "conversation_id": thread.id if thread else None,
        "vehicles": [fields(v, "make", "model", "model_year", "ownership_reported_at",
                             "ownership_ended_on") for v in vehicles],
        "appointments": [fields(a, "id", "service_type", "scheduled_start", "scheduled_end", "status") |
                         {"vehicle": next((f"{v.make} {v.model}" for v in vehicles if v.id == a.vehicle_id), None)}
                         for a in appointments],
        "original_start": run.original_start,
    }
    if thread and scenario in UPCOMING | {"book", "maintenance-reminder"}:
        proposal = pending_proposal(thread)
        if proposal and thread.pending_action_expires_at > now and await session.scalar(select(SMSDelivery.id).where(
            SMSDelivery.tenant_id == tenant, SMSDelivery.conversation_id == thread.id,
            SMSDelivery.id == proposal.prompt_id, SMSDelivery.status == "delivered",
        )):
            projection["proposal"] = fields(proposal, "kind", "service_type", "scheduled_start")
    if scenario in {"book", "cancel", "reschedule"}:
        completed = {
            "book": original is not None if stage else "oil change" in booked_services,
            "cancel": original is not None and original.status == "cancelled",
            "reschedule": changed and original.status == "scheduled",
        }[scenario]
    if scenario in MAINTENANCE | FEEDBACK.keys() | {"appointment-reminder"}:
        source = ()
        if scenario == "appointment-reminder" and stage:
            source = (Outreach.simulation_immediate, Outreach.kind == "appointment",
                      Outreach.appointment_id == (original.id if original else None),
                      Outreach.appointment_start == (original.scheduled_start if original else None))
            if original and original.status == "scheduled":
                source += (Outreach.dedupe_key == select(func.concat(
                    "appointment:", Appointment.id, ":", func.extract("epoch", Appointment.updated_at),
                )).where(Appointment.id == original.id, Appointment.tenant_id == tenant).scalar_subquery(),)
        elif scenario == "appointment-reminder":
            source = (Outreach.simulation_immediate, Outreach.kind == "appointment",
                      Outreach.appointment_id == uuid5(run.id, "appointment"),
                      Outreach.appointment_start == run.original_start, Outreach.vehicle_id == ford_id)
        elif scenario == "maintenance-reminder":
            source = (Outreach.simulation_immediate, Outreach.kind == "maintenance", Outreach.maintenance_id == maintenance.id,
                      Outreach.vehicle_id == ford_id)
        outreach, delivered = await outreach_state(session, run, customer, *source, latest=bool(stage))
        if outreach:
            projection["outreach"] = outreach
            if source:
                completed = delivered
    if scenario in MAINTENANCE:
        ford = next(v for v in vehicles if v.id == ford_id)
        consent = await consent_for(session, tenant, "simulation", PHONE, SIMULATED_RECIPIENT)
        eligible = (customer.service_relationship == "active" and customer.maintenance_reminders
                    and ford.ownership_reported_at is None and not (consent and consent.suppressed)
                    and maintenance.completed_visit_id is None
                    and maintenance.service_type.casefold() not in booked_services)
        projection.update({
            "maintenance": fields(maintenance, "service_type", "due_date") |
                           {"completed": maintenance.completed_visit_id is not None},
            "eligible": eligible, "relationship": customer.service_relationship,
            "sms_opt_out": bool(consent and consent.suppressed),
        })
        if scenario == "sold-vehicle":
            completed = ford.ownership_reported_at is not None and any(
                v.id == uuid5(run.id, "toyota") and v.ownership_reported_at is None for v in vehicles)
        if scenario == "relocation":
            completed = customer.service_relationship == "relocated" and not eligible
    if scenario in FEEDBACK:
        survey = await session.scalar(select(Survey).where(Survey.tenant_id == tenant, Survey.customer_id == customer_id))
        projection["survey"] = fields(survey, "draft", "answers", "submitted_at", "method")
        completed = survey.submitted_at is not None and survey.method == FEEDBACK[scenario]
    if scenario in FEEDBACK or scenario in {"sold-vehicle", "relocation"}:
        visits = (await session.scalars(select(ServiceVisit).where(
            ServiceVisit.tenant_id == tenant, ServiceVisit.customer_id == customer_id,
        ).order_by(ServiceVisit.completed_at.desc()).limit(5))).all()
        projection["visits"] = [fields(visit, "service_type", "completed_at") for visit in visits]
    if scenario in {"consultation", "takeover"}:
        projection["owner"] = thread.owner if thread else "ai"
        if thread:
            projection["consultations"], consultation_completed = await consultation_state(session, thread)
            if scenario == "consultation":
                completed = consultation_completed
        if thread and scenario == "takeover":
            completed = await takeover_complete(session, thread, run.employee_id)
            projection["employee_sms_status"] = await employee_sms_status(session, thread, run.employee_id)
    return projection, completed
