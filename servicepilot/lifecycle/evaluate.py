"""Run synthetic customer lifecycle scenarios with the configured live advisor."""

import asyncio
import json
from argparse import ArgumentParser
from datetime import timedelta
from pathlib import Path
from re import sub
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from servicepilot.agent.execution import process_execution
from servicepilot.appointments.models import Appointment
from servicepilot.appointments.service import AppointmentService
from servicepilot.config import SIMULATED_RECIPIENT, Settings
from servicepilot.conversations.models import Conversation, Message
from servicepilot.conversations.pending import pending_proposal
from servicepilot.conversations.schemas import InboundSMS
from servicepilot.customers.models import Customer
from servicepilot.db.session import build_engine, build_session_factory
from servicepilot.integrations.mock_dms import MockDMSAdapter
from servicepilot.lifecycle.demo import provision
from servicepilot.lifecycle.feedback import submit
from servicepilot.lifecycle.models import Outreach, Survey
from servicepilot.lifecycle.outreach import queue_due
from servicepilot.sms.delivery import deliver_next
from servicepilot.sms.ingest import ingest_sms
from servicepilot.sms.models import SMSDelivery
from servicepilot.sms.transport import SimulationTransport
from servicepilot.tenancy.models import Tenant
from servicepilot.vehicles.models import Vehicle

SCENARIOS = {
    "acknowledge": "appointment",
    "reschedule": "appointment",
    "maintenance_booking": "maintenance",
    "sold": "maintenance",
    "ambiguous_vehicle": "maintenance",
    "temporary_travel": "maintenance",
    "relocated": "maintenance",
    "survey_one_turn": "feedback",
    "survey_missing_rating": "feedback",
    "survey_correction": "feedback",
    "survey_declined": "feedback",
    "survey_topic_switch": "feedback",
    "survey_already_online": "feedback",
}

SURVEY_COMMENTS = {
    "survey_one_turn": ("the staff helped a lot", "I waited almost two hours"),
    "survey_missing_rating": ("John was a great help", "I waited almost two hours"),
}


def redact(body):
    return sub(r"/feedback#[A-Za-z0-9_-]{43}", "/feedback [private link]", body)


def verify(condition, check):
    if not condition:
        raise AssertionError(check)


def survey_diagnostics(expected, answers, method):
    return {
        "expected": expected,
        "actual": {
            "method": method,
            "answers": {key: redact(value) if isinstance(value, str) else value
                        for key, value in (answers or {}).items()
                        if key in ("overall", "staff", "recommend", "comments")},
        },
    }


async def scenario(sessions, settings, slug, name, transcript, diagnostics):
    kind = SCENARIOS[name]
    async with sessions.begin() as session:
        data = await provision(session, settings, slug, kind, multiple=name == "ambiguous_vehicle")
        tenant = await session.scalar(select(Tenant).where(Tenant.slug == slug))
    customer_id, vehicle_id = UUID(data["customer_id"]), UUID(data["vehicle_id"])
    transport = {"simulation": SimulationTransport()}

    async with sessions.begin() as session:
        now = await session.scalar(select(func.clock_timestamp()))
        await queue_due(session, settings, now, customer_id)
        outreach = (await session.scalars(select(Outreach).where(
            Outreach.tenant_id == tenant.id, Outreach.customer_id == customer_id, Outreach.kind == kind,
        ))).one()
    await deliver_next(sessions, settings, transport, delivery_id=outreach.message_id)

    async with sessions() as session:
        receipt = await session.get_one(SMSDelivery, outreach.message_id)
        message = await session.get_one(Message, outreach.message_id)
        verify(outreach.vehicle_id == vehicle_id and receipt.status == "delivered", "expected targeted delivered outreach")
        transcript.append({"direction": "outbound", "outreach": kind, "body": redact(message.body)})

    async def text(body):
        transcript.append({"direction": "inbound", "body": body})
        async with sessions.begin() as session:
            inbound = await ingest_sms(session, settings, tenant.id, InboundSMS(
                sender_phone=data["phone"], recipient_phone=SIMULATED_RECIPIENT, provider="simulation",
                body=body, external_message_id=f"lifecycle-eval-{uuid4()}",
            ))
        verify(inbound.conversation_id == outreach.conversation_id, "SMS must reuse the outreach thread")
        result = await process_execution(sessions, settings, tenant.id, inbound.conversation_id, inbound.message_id)
        verify(result is not None and result.status == "completed" and result.reply is not None,
               f"advisor execution must complete ({result.error_code if result else 'missing'})")
        await deliver_next(sessions, settings, transport, delivery_id=result.reply.id)
        async with sessions() as session:
            receipt = await session.get_one(SMSDelivery, result.reply.id)
            verify(receipt.status == "delivered", "advisor reply must be delivered")
        transcript.append({"direction": "outbound", "body": redact(result.reply.body), "tools": result.tool_calls})
        return result.reply.body

    async def survey_state():
        async with sessions() as session:
            return await session.get_one(Survey, outreach.survey_id)

    async def current_appointments():
        async with sessions() as session:
            return (await session.scalars(select(Appointment).where(
                Appointment.tenant_id == tenant.id, Appointment.customer_id == customer_id,
                Appointment.status == "scheduled",
            ))).all()

    async def book_or_reschedule(service, *, move=False):
        zone = ZoneInfo(tenant.timezone)
        day = now.astimezone(zone).date() + timedelta(days=2)
        if move:
            day = max(day, outreach.appointment_start.astimezone(zone).date() + timedelta(days=1))
        available = []
        async with sessions() as session:
            scheduler = AppointmentService(MockDMSAdapter(session, tenant.id))
            for offset in range(7):
                available = await scheduler.availability(day + timedelta(days=offset), vehicle_id, service_type=service)
                if available:
                    break
        verify(bool(available), "fixture requires an available service slot")
        requested = available[0].start
        formatted = requested.strftime("%A, %B %d at %I:%M %p")
        await text((f"Can you reschedule the appointment in your reminder to {formatted}?"
                    if move else f"Please book the {service} for my car for {formatted}."))
        async with sessions() as session:
            proposal = pending_proposal(await session.get_one(Conversation, outreach.conversation_id))
            verify(proposal is not None and proposal.scheduled_start == requested and proposal.vehicle_id == vehicle_id,
                   "expected exact prepared appointment proposal")
        await text("Yep, please confirm that time.")
        appointments = await current_appointments()
        verify(len(appointments) == 1 and appointments[0].scheduled_start == requested
               and appointments[0].vehicle_id == vehicle_id and appointments[0].service_type.lower() == service.lower()
               and (not move or appointments[0].id == outreach.appointment_id), "expected authoritative appointment change")

    if name == "acknowledge":
        await text("Yep, I'll be there.")
        rows = await current_appointments()
        verify(len(rows) == 1 and rows[0].id == outreach.appointment_id and rows[0].scheduled_start == outreach.appointment_start,
               "acknowledgment must leave the original appointment intact")
    elif name == "reschedule":
        await book_or_reschedule("Oil change", move=True)
    elif name == "maintenance_booking":
        await book_or_reschedule("Tire rotation")
    elif name in ("sold", "ambiguous_vehicle", "temporary_travel", "relocated"):
        inbound = {
            "sold": "I sold the Ford you just texted me about. Please update your records.",
            "ambiguous_vehicle": "I sold one of my cars but still have the other one.",
            "temporary_travel": "I'm out of town this week for work and will be back Friday.",
            "relocated": "I moved to California permanently and won't be using this dealership for routine service.",
        }[name]
        response = await text(inbound)
        async with sessions() as session:
            customer = await session.get_one(Customer, customer_id)
            vehicles = (await session.scalars(select(Vehicle).where(
                Vehicle.tenant_id == tenant.id, Vehicle.customer_id == customer_id,
            ))).all()
        verify({item.id for item in vehicles if item.ownership_reported_at} == ({vehicle_id} if name == "sold" else set()),
               "only the explicitly identified sold vehicle should be marked former")
        verify(customer.service_relationship == ("relocated" if name == "relocated" else "active"),
               "relationship must reflect permanent relocation only")
        if name == "ambiguous_vehicle":
            verify("?" in response, "ambiguous report should get a clarifying question")
    else:
        if name == "survey_one_turn":
            await text("Please submit my feedback: overall 4 out of 5. The staff helped a lot, but I waited almost two hours.")
        elif name == "survey_missing_rating":
            await text("I'd like to submit feedback over text. John was a great help, but I waited almost two hours.")
            draft = await survey_state()
            diagnostics["draft"] = survey_diagnostics(
                {"method": None, "answers": {"comments_contain": SURVEY_COMMENTS[name]},
                 "absent_fields": ["overall", "staff", "recommend"]}, draft.draft, draft.method,
            )
            verify(draft.submitted_at is None and draft.draft.keys() == {"comments"}
                   and all(part.casefold() in draft.draft["comments"].casefold() for part in SURVEY_COMMENTS[name]),
                   "draft must retain both feedback details without inventing structured answers")
            await text("My overall rating was 4 out of 5.")
        elif name == "survey_correction":
            await text("Draft my feedback with 2 overall and a comment that the staff was friendly. Don't submit it yet.")
            verify((await survey_state()).draft.get("overall") == 2, "expected rating in unfinished draft")
            await text("Make that 4 out of 5 overall and submit it now, please.")
        elif name == "survey_declined":
            await text("I don't want to fill out the survey or send any feedback.")
        elif name == "survey_topic_switch":
            await text("You can draft these comments: the wait was long. I'll tell you my rating later.")
            verify(bool((await survey_state()).draft.get("comments")), "expected saved comments before topic switch")
            await book_or_reschedule("Oil change")
        else:
            async with sessions.begin() as session:
                survey = await session.get_one(Survey, outreach.survey_id, with_for_update=True)
                now = await session.scalar(select(func.clock_timestamp()))
                await submit(session, survey, {"overall": 3}, "web", now)
            online_reply = await text("I'd give that visit 5 out of 5. Can you send it as feedback?")
        survey = await survey_state()
        if name in ("survey_declined", "survey_topic_switch"):
            verify(survey.submitted_at is None, "no survey may be submitted")
            if name == "survey_topic_switch":
                verify(bool(survey.draft.get("comments")), "topic switch must preserve the draft")
        elif name == "survey_already_online":
            diagnostics["final"] = survey_diagnostics(
                {"method": "web", "answers": {"overall": 3}}, survey.answers, survey.method,
            )
            verify(survey.method == "web" and survey.answers == {"overall": 3}, "web submission must stay final")
            verify("already" in online_reply.casefold() and "5" not in online_reply and "five" not in online_reply.casefold(),
                   "SMS must acknowledge the prior submission without implying the proposed rating was recorded")
        else:
            answers = survey.answers or {}
            expected_comments = SURVEY_COMMENTS.get(name, ())
            diagnostics["final"] = survey_diagnostics(
                {"method": "sms", "answers": {"overall": 4, "comments_contain": expected_comments},
                 "absent_fields": ["staff", "recommend"]}, answers, survey.method,
            )
            verify(survey.method == "sms" and answers.get("overall") == 4 and answers.get("comments"),
                   "SMS submission must contain the explicit rating and feedback")
            verify("staff" not in answers and "recommend" not in answers,
                   "unanswered optional fields must stay empty")
            verify(all(part.casefold() in answers["comments"].casefold() for part in expected_comments),
                   "submitted comments must retain both feedback details")


def parse_args():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--dealership", default="cedar-ridge-motors")
    parser.add_argument("--case", action="append", choices=SCENARIOS)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    settings = Settings()
    if not settings.openai_api_key or not settings.enable_sms_simulation or settings.sms_transport != "simulation":
        parser.error("Set OPENAI_API_KEY and enable simulation transport before evaluating.")
    return args, settings


async def main(args, settings):
    engine = build_engine(settings)
    failed = False
    try:
        sessions = build_session_factory(engine)
        for name in dict.fromkeys(args.case or SCENARIOS):
            transcript = []
            diagnostics = {}
            result = {"case": name, "model": settings.agent_model, "transcript": transcript}
            try:
                await scenario(sessions, settings, args.dealership, name, transcript, diagnostics)
                result["passed"] = True
            except AssertionError as error:
                result.update(passed=False, check=str(error))
                failed = True
            except Exception as error:
                result.update(passed=False, error=type(error).__name__)
                failed = True
            if diagnostics:
                result["survey_answers"] = diagnostics
            line = json.dumps(result, ensure_ascii=False)
            print(line)
            if args.output:
                with args.output.open("a", encoding="utf-8") as output:
                    print(line, file=output)
    finally:
        await engine.dispose()
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(*parse_args())))
