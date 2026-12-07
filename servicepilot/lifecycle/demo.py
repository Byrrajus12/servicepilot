"""Provision isolated customer lifecycle records on the simulation transport."""

import asyncio
import json
from argparse import ArgumentParser
from datetime import timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from servicepilot.appointments.models import Appointment
from servicepilot.appointments.service import Slot, _daily_slots
from servicepilot.config import Settings
from servicepilot.customers.models import Customer
from servicepilot.db.session import build_engine, build_session_factory
from servicepilot.lifecycle.models import MaintenanceDue
from servicepilot.lifecycle.outreach import discover
from servicepilot.lifecycle.service import complete_appointment
from servicepilot.seed import create_simulation_customer
from servicepilot.tenancy.models import Tenant
from servicepilot.vehicles.models import Vehicle


def reminder_slot(dealer, settings, now, service_type):
    zone = ZoneInfo(dealer.timezone)
    first = now + timedelta(hours=2)
    # Stay inside the discovery window with time left to queue and deliver the reminder.
    last = now + timedelta(hours=settings.appointment_reminder_hours, days=1)
    first_day, last_day = first.astimezone(zone).date(), last.astimezone(zone).date()
    for offset in range((last_day - first_day).days + 1):
        for slot in _daily_slots(dealer, first_day + timedelta(days=offset), zone, service_type):
            if first <= slot.start <= last:
                return slot
    # A longer closure can leave no business-hours slot in the discovery window.
    start = now + timedelta(hours=6)
    return Slot(start, start + timedelta(hours=1))


async def provision(session, settings, slug, scenario, multiple=False):
    if not settings.enable_sms_simulation or settings.sms_transport != "simulation":
        raise ValueError("Lifecycle scenarios require enabled SMS simulation and the simulation transport.")
    phone = await create_simulation_customer(session, slug)
    dealer = await session.scalar(select(Tenant).where(Tenant.slug == slug))
    dealer.proactive_outreach = True
    customer = (await session.scalars(select(Customer).where(
        Customer.tenant_id == dealer.id, Customer.phone_number == phone,
    ))).one()
    vehicle = (await session.scalars(select(Vehicle).where(
        Vehicle.tenant_id == dealer.id, Vehicle.customer_id == customer.id,
    ))).one()
    if multiple:
        session.add(Vehicle(
            tenant_id=dealer.id, customer_id=customer.id, vin="SPSIX" + uuid4().hex[:12].upper(),
            make="Toyota", model="Camry", model_year=2023,
        ))
    now = await session.scalar(select(func.clock_timestamp()))
    if scenario in ("all", "maintenance"):
        customer.maintenance_reminders = True
        session.add(MaintenanceDue(
            tenant_id=dealer.id, customer_id=customer.id, vehicle_id=vehicle.id,
            due_date=now.astimezone(ZoneInfo(dealer.timezone)).date(), service_type="Tire rotation",
        ))
    if scenario in ("all", "appointment"):
        customer.appointment_reminders = True
        service_type = "Oil change"
        slot = reminder_slot(dealer, settings, now, service_type)
        session.add(Appointment(
            tenant_id=dealer.id, customer_id=customer.id, vehicle_id=vehicle.id,
            service_type=service_type, scheduled_start=slot.start, scheduled_end=slot.end,
        ))
    if scenario in ("all", "feedback"):
        customer.feedback_requests = True
        start = now - timedelta(hours=3)
        appointment = Appointment(
            tenant_id=dealer.id, customer_id=customer.id, vehicle_id=vehicle.id,
            service_type="Brake inspection", scheduled_start=start, scheduled_end=start + timedelta(hours=1),
        )
        session.add(appointment)
        await session.flush()
        await complete_appointment(session, dealer.id, appointment.id, now - timedelta(hours=2))
    await session.flush()
    await discover(session, settings, now, simulation_customer_id=customer.id)
    return {"customer_id": str(customer.id), "vehicle_id": str(vehicle.id), "phone": phone}


def parse_args():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("dealership")
    parser.add_argument("scenario", choices=["appointment", "maintenance", "feedback", "all"])
    parser.add_argument("--multiple-vehicles", action="store_true")
    return parser.parse_args()


async def main(args):
    settings = Settings()
    engine = build_engine(settings)
    try:
        async with build_session_factory(engine).begin() as session:
            result = await provision(session, settings, args.dealership, args.scenario, args.multiple_vehicles)
        print(json.dumps(result))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(parse_args()))
