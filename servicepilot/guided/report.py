"""Inspect retained guided demo activity from an operator shell."""

import asyncio
import json
import os
import re
from argparse import ArgumentParser
from uuid import UUID

from sqlalchemy import and_, func, or_, select, text, union_all

from servicepilot.config import Settings
from servicepilot.db import models as m
from servicepilot.db.session import build_engine, build_session_factory
from servicepilot.guided.models import APPOINTMENT_JOURNEY
from servicepilot.guided.referrals import REFERRAL_PATTERN, visitor_sms

ATTRIBUTION = "Referral attribution is browser-based. Previews, automation and forwarded links can produce openings."
TOKEN = re.compile(
    r"(?i)(?<=/feedback#)[^\s<>\"']+|(?<=://)[^\s/@]+:[^\s/@]+(?=@)|"
    r"\b(?:sk-[\w-]+|(?:AKIA|ASIA)[A-Z0-9]{16}|eyJ[\w.-]+)\b|"
    r"(?<![\w-])(?:[A-Za-z0-9_-]{43}|[a-fA-F0-9]{64})(?![\w-])"
)
CREDENTIAL = re.compile(
    r"(?i)\b(password|passcode|api[ _-]?key|access[ _-]?token|secret|cookie|authorization)\b"
    r"\s*(?::|=|\bis\b)\s*(?:bearer\s+)?[^\s,;]+"
)


def redact(value, secrets):
    if isinstance(value, dict):
        return {key: redact(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[redacted]")
        return TOKEN.sub("[redacted]", CREDENTIAL.sub(r"\1=[redacted]", value))
    return value


def fields(row, names):
    return {name: getattr(row, name) for name in names.split()}


def selected_fields(items, names):
    return [{key: item[key] for key in names.split() if key in item} for item in items]


async def retained_runs(session, visit):
    return (await session.scalars(select(m.DemoRun).where(m.DemoRun.visit_id == visit.id)
                                  .order_by(m.DemoRun.created_at, m.DemoRun.id))).all()


async def overview(session, now, visit, opening, runs):
    result = {
        "referral": opening.referral if opening else None,
        "opened_at": opening.opened_at if opening else None,
        "visit_id": visit.id if visit else None,
        "created_at": visit.created_at if visit else None,
        "status": ("opening only" if not visit else "ended" if visit.ended_at else
                   "expired" if visit.expires_at <= now else "current"),
        "interaction": None,
        "last_activity": None,
        "engagement_seconds": None,
        "scenarios_recorded": [],
        "scenarios_completed": [],
        "customer_messages": 0 if visit and not visit.turns else None,
    }
    if not visit:
        return result
    result["interaction"] = "observed" if runs or visit.turns or visit.active_scenario else "none observed"
    if not runs:
        return result
    tenants = [run.tenant_id for run in runs]
    journeys = (await session.scalars(select(m.DemoAppointmentJourney).where(
        m.DemoAppointmentJourney.tenant_id.in_(tenants),
    ))).all()
    stages = {run.scenario for run in runs if run.scenario != APPOINTMENT_JOURNEY}
    completed = {run.scenario for run in runs if run.completed_at}
    for journey in journeys:
        stages.update(journey.progress)
        completed.update(key for key, status in journey.progress.items() if status == "completed")
    result["customer_messages"] = await session.scalar(select(func.count()).select_from(m.Message).where(
        m.Message.tenant_id.in_(tenants), *visitor_sms(),
    ))
    activity = union_all(
        select(m.Message.created_at).where(m.Message.tenant_id.in_(tenants),
            or_(m.Message.employee_id.is_not(None), and_(*visitor_sms()))),
        select(m.OwnershipEvent.created_at).where(m.OwnershipEvent.tenant_id.in_(tenants)),
        select(m.Consultation.answered_at).where(m.Consultation.tenant_id.in_(tenants)),
        select(m.Survey.submitted_at).where(m.Survey.tenant_id.in_(tenants)),
    ).subquery()
    latest_event = await session.scalar(select(func.max(activity.c[0])))
    first_start = runs[0].created_at
    last = max(at for at in (latest_event, *(run.created_at for run in runs),
                             *(run.skipped_at for run in runs), *(run.retired_at for run in runs)) if at is not None)
    result.update(last_activity=last, engagement_seconds=int((last - first_start).total_seconds()),
                  scenarios_recorded=sorted(stages), scenarios_completed=sorted(completed))
    return result


async def recent(session, now, referral, limit):
    visit, opening = m.DemoVisit, m.DemoReferralOpening
    query = select(visit, opening).select_from(visit).join(
        opening, opening.browser_digest == visit.credential, full=True,
    ).order_by(func.greatest(opening.opened_at, visit.created_at).desc(),
               visit.id, opening.browser_digest, opening.referral).limit(limit)
    if referral is not None:
        query = query.where(opening.referral == referral)
    results = []
    for visit, opening in (await session.execute(query)).all():
        results.append(await overview(session, now, visit, opening, await retained_runs(session, visit) if visit else []))
    return results


async def run_evidence(session, run):
    async def rows(model, names, at="created_at"):
        order = getattr(model, at)
        result = await session.scalars(select(model).where(model.tenant_id == run.tenant_id)
                                       .order_by(order, model.id))
        return [fields(row, "id created_at " + names) for row in result]

    journey = await session.get(m.DemoAppointmentJourney, run.tenant_id)
    outreach = await rows(m.Outreach, "message_id kind state reason scheduled_at processed_at")
    executions = await session.scalars(select(m.AgentExecution).where(m.AgentExecution.tenant_id == run.tenant_id)
                                        .order_by(m.AgentExecution.created_at, m.AgentExecution.id))
    advisor = [fields(row, "id created_at updated_at status attempts source_message_id resume_source_id "
                          "reply_id error_code next_attempt_at") | {
        "tools": selected_fields(row.tool_calls, "name outcome"),
        "advisor_attempts": [
            {"attempt": attempt.get("attempt"), "status": attempt.get("status"), "error_code": attempt.get("error_code"),
             "tools": selected_fields(attempt.get("tools", []), "name outcome")}
            for attempt in row.advisor_attempts
        ],
        "confirmation_attempts": selected_fields(row.confirmation_attempts, "attempt status error_code outcome"),
    } for row in executions]
    replies = {entry["reply_id"] for entry in advisor if entry["reply_id"]}
    notified = {entry["message_id"] for entry in outreach if entry["message_id"]}
    messages = await session.scalars(select(m.Message).where(m.Message.tenant_id == run.tenant_id)
                                       .order_by(m.Message.occurred_at, m.Message.created_at, m.Message.id))
    transcript = [fields(row, "id conversation_id occurred_at body guided_stage") | {
        "speaker": ("seeded customer" if row.external_message_id == "guided:initial-thread"
                    else "customer" if row.direction == "inbound" else "employee" if row.employee_id
                    else "advisor" if row.id in replies else "dealership outreach" if row.id in notified
                    else "dealership"),
    } for row in messages]
    customer = await session.get(m.Customer, run.customer_id)
    surveys = await session.scalars(select(m.Survey).where(m.Survey.tenant_id == run.tenant_id)
                                    .order_by(m.Survey.created_at, m.Survey.id))
    return fields(run, "id scenario created_at retired_at completed_at skipped_at original_start") | {
        "progress": journey.progress if journey else {
            run.scenario: "completed" if run.completed_at else "skipped" if run.skipped_at else "started",
        },
        "journey": fields(journey, "stage appointment_id") if journey else None,
        "transcript": transcript,
        "executions": advisor,
        "deliveries": await rows(m.SMSDelivery, "conversation_id status attempts delivered_at error_code next_attempt_at"),
        "consultations": await rows(m.Consultation, "conversation_id execution_id status question public_fact answered_at resolved_at"),
        "ownership": await rows(m.OwnershipEvent, "conversation_id previous_owner owner ownership_version"),
        "appointments": await rows(m.Appointment, "updated_at service_type scheduled_start scheduled_end status"),
        "appointment_decisions": await rows(m.AppointmentActionResult, "appointment_id decision_message_id outcome"),
        "vehicles": await rows(m.Vehicle, "make model model_year ownership_reported_at ownership_ended_on"),
        "customer": fields(customer, "service_relationship appointment_reminders maintenance_reminders feedback_requests"),
        "maintenance": await rows(m.MaintenanceDue, "service_type due_date completed_visit_id"),
        "service_history": await rows(m.ServiceVisit, "appointment_id service_type completed_at"),
        "lifecycle_events": await rows(m.LifecycleEvent, "kind subject_id message_id"),
        "sms_consent": await rows(m.SMSConsent, "suppressed last_opt_out_at"),
        "outreach": outreach,
        "surveys": [fields(row, "id submitted_at method") | {
            "answers": {key: row.answers[key] for key in ("overall", "staff", "recommend", "comments")
                        if key in row.answers} if row.answers else None,
        } for row in surveys],
    }


async def inspect(session, now, visit_id):
    visit = await session.get(m.DemoVisit, visit_id)
    if visit is None:
        return None
    runs = await retained_runs(session, visit)
    openings = (await session.scalars(select(m.DemoReferralOpening).where(
        m.DemoReferralOpening.browser_digest == visit.credential,
    ).order_by(m.DemoReferralOpening.opened_at, m.DemoReferralOpening.referral))).all()
    return await overview(session, now, visit, openings[0] if openings else None, runs) | {
        "expires_at": visit.expires_at, "ended_at": visit.ended_at,
        "referral_openings": [fields(opening, "referral opened_at") for opening in openings],
        "runs": [await run_evidence(session, run) for run in runs],
    }


def printable(item):
    return json.dumps(item, default=str, ensure_ascii=True)


def human(results, detail):
    lines = [ATTRIBUTION, "Times are UTC. Connected progress can include stages completed through another step."]
    if not results:
        return "\n".join([*lines, "No matching retained records."])
    for row in results:
        lines += [
            f"\n{row['visit_id'] or 'No visit'}  {row['status']}  referral {row['referral'] or 'unavailable'}",
            f"  Opened {row['opened_at'] or 'unavailable'}  |  Visit created {row['created_at'] or 'unavailable'}",
        ]
        if row["visit_id"]:
            duration = row["engagement_seconds"]
            lines += [
                f"  Interaction {row['interaction']}  |  Customer SMS "
                + (str(row["customer_messages"]) if row["customer_messages"] is not None else "unavailable"),
                f"  Last activity {row['last_activity'] or 'unavailable'}  |  Engagement {str(duration) + 's' if duration is not None else 'unavailable'}",
                "  Scenarios started or progressed: " + (", ".join(row["scenarios_recorded"]) or "unavailable"),
                "  Completed: " + (", ".join(row["scenarios_completed"]) or "none recorded"),
            ]
        if detail and not row["runs"]:
            lines.append("  No scenario details retained.")
        if detail and len(row["referral_openings"]) > 1:
            for opening in row["referral_openings"][1:]:
                lines.append(f"  Also opened {opening['referral']} at {opening['opened_at']}")
        for run in row.get("runs", []) if detail else []:
            lines.append(f"\n  {run['scenario']}  {run['id']}" + ("  (reset)" if run["retired_at"] else ""))
            lines.append("    Progress: " + ", ".join(f"{key} {status}" for key, status in run["progress"].items()))
            deliveries = {item["id"]: item for item in run["deliveries"]}
            if not run["transcript"]:
                lines.append("    No SMS retained.")
            for item in run["transcript"]:
                delivery = deliveries.get(item["id"])
                status = (f" [{delivery['status']}, attempts {delivery['attempts']}"
                          + (f", {delivery['error_code']}" if delivery["error_code"] else "") + "]") if delivery else ""
                stage = f" ({item['guided_stage']})" if item["guided_stage"] else ""
                lines.append(f"    {item['occurred_at']}  {item['speaker']}{stage}{status}  {printable(item['body'])}")
            for key in ("consultations", "ownership", "appointments", "appointment_decisions", "lifecycle_events",
                        "vehicles", "customer", "maintenance", "service_history", "sms_consent", "outreach", "surveys",
                        "executions"):
                for item in run[key] if isinstance(run[key], list) else [run[key]]:
                    display = {k: v for k, v in item.items() if v is not None and v != []}
                    lines.append(f"    {key.replace('_', ' ').capitalize()} {printable(display)}")
    return "\n".join(lines)


async def main(args):
    settings = Settings()
    engine = build_engine(settings)
    try:
        async with build_session_factory(engine).begin() as session:
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            now = await session.scalar(select(func.clock_timestamp()))
            if args.visit_id:
                report = await inspect(session, now, args.visit_id)
                if report is None:
                    raise SystemExit("No retained visit with that ID.")
                results = [report]
            else:
                results = await recent(session, now, args.ref, args.limit)
    finally:
        await engine.dispose()
    secrets = {
        value for key, value in os.environ.items() if len(value) >= 4
        and re.search("PASSWORD|API_KEY|AUTH_TOKEN|INVITE_CODE|SECRET", key, re.I)
    }
    for secret in (settings.openai_api_key, settings.demo_invite_code):
        if secret and len(secret.get_secret_value()) >= 4:
            secrets.add(secret.get_secret_value())
    results = redact(results, sorted(secrets, key=len, reverse=True))
    if args.json:
        print(json.dumps({"attribution": ATTRIBUTION, "results": results}, default=str, indent=2))
    else:
        print(human(results, bool(args.visit_id)))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    list_parser = commands.add_parser("list", help="List recent visits and referred browser openings.")
    list_parser.add_argument("--ref", help="Filter by an opaque referral identifier.")
    list_parser.add_argument("--limit", type=int, choices=range(1, 101), default=20, metavar="1-100")
    detail_parser = commands.add_parser("show", help="Inspect one retained guided visit.")
    detail_parser.add_argument("visit_id", type=UUID)
    for subcommand in (list_parser, detail_parser):
        subcommand.add_argument("--json", action="store_true", help="Emit JSON to stdout.")
    args = parser.parse_args()
    if args.command == "list":
        if args.ref is not None and not re.fullmatch(REFERRAL_PATTERN, args.ref):
            parser.error("Invalid referral identifier.")
        args.visit_id = None
    asyncio.run(main(args))
