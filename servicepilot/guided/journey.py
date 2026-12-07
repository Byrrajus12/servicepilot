from datetime import timedelta
from uuid import uuid5

from sqlalchemy import select

from servicepilot.appointments.models import Appointment
from servicepilot.customers.models import Customer
from servicepilot.guided.models import APPOINTMENT_JOURNEY, APPOINTMENT_STAGES, DemoAppointmentJourney
from servicepilot.guided.scenarios import outreach_state, state
from servicepilot.guided.session import current_run_query
from servicepilot.lifecycle.models import Outreach
from servicepilot.lifecycle.outreach import discover


def owner_key(key, walkthrough):
    return APPOINTMENT_JOURNEY if walkthrough and key in APPOINTMENT_STAGES else key


async def current_journey(session, visit):
    run = await session.scalar(current_run_query(visit, APPOINTMENT_JOURNEY))
    return await session.get_one(DemoAppointmentJourney, run.tenant_id) if run else None


async def journey_appointment(session, run, journey):
    query = select(Appointment).where(
        Appointment.tenant_id == run.tenant_id, Appointment.customer_id == run.customer_id,
        Appointment.vehicle_id == uuid5(run.id, "ford"),
    )
    if journey.appointment_id:
        return await session.scalar(query.where(Appointment.id == journey.appointment_id))
    # Bind the first real booking. Follow its identity even if it was already cancelled.
    appointment = await session.scalar(query.order_by(Appointment.created_at, Appointment.id).limit(1))
    if appointment:
        journey.appointment_id = appointment.id
        run.original_start = appointment.scheduled_start
    return appointment


async def journey_state(session, settings, run, key, now, *, activate=False, skip=False):
    journey = await session.get_one(DemoAppointmentJourney, run.tenant_id)
    appointment = await journey_appointment(session, run, journey)
    progress = dict(journey.progress)
    if activate:
        journey.stage = key
    if (key == "appointment-reminder" and appointment and appointment.status == "scheduled"
            and (activate or journey.stage == key)):
        await discover(session, settings, now, simulation_customer_id=run.customer_id,
                       journey_appointment_id=appointment.id)
    records, completed = await state(session, run, now, stage=key, appointment=appointment)
    if activate or skip:
        progress.setdefault(key, "started")
    if skip and progress.get(key) != "completed":
        progress[key] = "skipped"
    if appointment:
        progress["book"] = "completed"
        if appointment.scheduled_start != run.original_start:
            progress["reschedule"] = "completed"
        if appointment.status == "cancelled":
            progress["cancel"] = "completed"
    if completed:
        progress[key] = "completed"
    elif key == "appointment-reminder" and appointment and appointment.status == "scheduled" and progress.get(key) == "completed":
        progress[key] = "started"
    if key != "maintenance-reminder" and progress.get("maintenance-reminder") != "completed":
        _, delivered = await outreach_state(
            session, run, await session.get_one(Customer, run.customer_id),
            Outreach.simulation_immediate, Outreach.kind == "maintenance", Outreach.vehicle_id == uuid5(run.id, "ford"),
        )
        if delivered:
            progress["maintenance-reminder"] = "completed"
    journey.progress = progress
    records["journey_appointment_id"] = journey.appointment_id
    records["journey_unavailable"] = (
        key in {"reschedule", "appointment-reminder", "cancel"} and progress.get(key) != "completed"
        and (not appointment or appointment.status != "scheduled" or appointment.scheduled_start <= now)
    )
    if key == "appointment-reminder" and appointment and appointment.status == "scheduled" and not completed:
        if appointment.scheduled_start <= now + timedelta(hours=1):
            records["journey_problem"] = "This appointment is too soon for a reminder. Move it to a later time to continue."
        elif (records.get("outreach") or {}).get("status") in {"failed", "suppressed", "undelivered", "uncertain"}:
            records["journey_problem"] = "The reminder could not be delivered. Reset the journey or open this scenario independently."
        if "journey_problem" in records:
            records["journey_unavailable"] = True
    return records
