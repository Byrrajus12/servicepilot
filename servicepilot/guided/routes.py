import logging
from datetime import timedelta
from hmac import compare_digest
from secrets import token_urlsafe
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import and_, func, or_, select, update

from servicepilot.config import SIMULATED_RECIPIENT
from servicepilot.conversations.models import Conversation, Message
from servicepilot.conversations.schemas import InboundSMS
from servicepilot.customers.models import Customer
from servicepilot.guided.journey import current_journey, journey_state, owner_key
from servicepilot.guided.models import APPOINTMENT_JOURNEY, DemoAppointmentJourney, DemoRun, DemoVisit
from servicepilot.guided.referrals import REFERRAL_PATTERN, record_opening, visitor_sms
from servicepilot.guided.scenarios import JOURNEY_COPY, SCENARIOS, provision, state
from servicepilot.guided.session import (
    Transaction, authorized_visit, browser_token, credential_digest, current_run_query,
    delete_cookie, expired, find_visit, require_idle, require_origin, set_cookie, take_turn, take_write,
)
from servicepilot.sms.ingest import ingest_sms, sms_control
from servicepilot.sms.policy import consent_for
from servicepilot.staff.auth import new_session
from servicepilot.staff.demo import DemoMessage, message_page
from servicepilot.staff.models import Consultation, Employee, EmployeeSession
from servicepilot.staff.routes import StaffRoute
from servicepilot.tenancy.models import Tenant

router = APIRouter(prefix="/guided", tags=["guided demo"], route_class=StaffRoute)
logger = logging.getLogger(__name__)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Start(Input):
    invite: str = Field(default="", max_length=256)


class Opening(Input):
    referral: str = Field(min_length=1, max_length=32, pattern=REFERRAL_PATTERN)


class Generation(Input):
    generation: UUID


def scenario_key(key):
    if key not in SCENARIOS:
        raise HTTPException(404, "Scenario not found.")
    return key


async def get_run(session, visit, key, generation=None, *, walkthrough=False):
    run = await session.scalar(current_run_query(visit, owner_key(scenario_key(key), walkthrough)))
    if run is None:
        raise HTTPException(404, "Start this scenario to continue.")
    if generation is not None and generation != run.id:
        raise HTTPException(409, "This scenario was reset. Reload its current run.")
    return run


async def summary(session, visit):
    runs = (await session.scalars(select(DemoRun).where(
        DemoRun.visit_id == visit.id, DemoRun.retired_at.is_(None),
    ))).all()
    journey_run = next((run for run in runs if run.scenario == APPOINTMENT_JOURNEY), None)
    journey = await session.get_one(DemoAppointmentJourney, journey_run.tenant_id) if journey_run else None
    return {"active": None if visit.active_scenario == APPOINTMENT_JOURNEY else visit.active_scenario,
            "walkthrough": {"stage": journey.stage, "progress": journey.progress} if journey else None,
            "expires_at": visit.expires_at, "progress": {
        run.scenario: "completed" if run.completed_at else "skipped" if run.skipped_at else "started" for run in runs
        if run is not journey_run
    }}


@router.get("/catalog")
async def catalog(session: Transaction, request: Request, response: Response):
    settings = request.app.state.settings
    if browser_token(request) is None:
        set_cookie(response, settings, token_urlsafe(32))
    visit = await find_visit(session, request)
    now = await session.scalar(select(func.clock_timestamp())) if visit else None
    return {
        "scenarios": [item.view() | {"journey_copy": JOURNEY_COPY.get(item.id)} for item in SCENARIOS.values()],
        "invite_required": bool(settings.demo_invite_code), "public": settings.public_demo,
        "session": await summary(session, visit) if visit and not expired(visit, now) else None,
        "expired": bool(visit and expired(visit, now)),
    }


@router.post("/session")
async def start_session(body: Start, session: Transaction, request: Request):
    settings = request.app.state.settings
    token = browser_token(request)
    if token is None:
        raise HTTPException(409, "Reload the scenario list to start.")
    # Serialize allocations globally across browser retries and API processes.
    await session.execute(select(func.pg_advisory_xact_lock(721340907)))
    visit = await find_visit(session, request, lock=True)
    now = await session.scalar(select(func.clock_timestamp()))
    if visit is not None:
        if expired(visit, now):
            raise HTTPException(410, "This demo session has expired.")
        return await summary(session, visit)
    if settings.demo_invite_code and not compare_digest(
        body.invite.encode(), settings.demo_invite_code.get_secret_value().encode(),
    ):
        raise HTTPException(403, "Enter a valid demo access code.")
    active, recent, total = (await session.execute(select(
        func.count().filter(DemoVisit.ended_at.is_(None), DemoVisit.expires_at > now),
        func.count().filter(DemoVisit.created_at > now - timedelta(hours=1)), func.count(),
    ))).one()
    if (active >= settings.demo_active_sessions or recent >= settings.demo_sessions_per_hour
            or total >= settings.demo_retained_runs):
        logger.info("Guided demo session allocation limited")
        raise HTTPException(429, "The demo is busy. Try again later.")
    visit = DemoVisit(credential=credential_digest(token), expires_at=now + timedelta(minutes=settings.demo_session_minutes))
    session.add(visit)
    await session.flush()
    logger.info("Guided demo session created")
    return await summary(session, visit)


@router.post("/opening", status_code=204)
async def opening(body: Opening, request: Request):
    settings = require_origin(request)
    token = browser_token(request)
    if token is not None:
        async with request.app.state.session_factory.begin() as session:
            await record_opening(session, settings, token, body.referral)


@router.delete("/session", status_code=204)
async def end_session(session: Transaction, request: Request):
    visit = await find_visit(session, request, lock=True)
    if visit and visit.ended_at is None:
        visit.ended_at = await session.scalar(select(func.clock_timestamp()))
    response = Response(status_code=204)
    delete_cookie(response, request.app.state.settings)
    delete_cookie(response, request.app.state.settings, staff=True)
    return response


async def allocate(session, request, visit, key, now):
    await session.execute(select(func.pg_advisory_xact_lock(721340908)))
    if await session.scalar(select(func.count()).select_from(DemoRun)) >= request.app.state.settings.demo_retained_runs:
        logger.info("Guided demo retained scenario limit reached")
        raise HTTPException(429, "The demo is temporarily at capacity.")
    try:
        return await provision(session, request.app.state.settings, visit, key, now)
    except Exception as exc:
        logger.error("Guided scenario provisioning failed for %s (%s)", key, type(exc).__name__)
        raise


async def activate_scenario(session, request, visit, key, now, *, walkthrough):
    owner = owner_key(key, walkthrough)
    run = await session.scalar(current_run_query(visit, owner))
    if run is None:
        take_write(visit, now)
        run = await allocate(session, request, visit, owner, now)
    if visit.active_scenario != owner:
        take_write(visit, now)
        visit.active_scenario = owner
    if walkthrough:
        journey = await current_journey(session, visit)
        if journey and journey.stage != key:
            take_write(visit, now)
            journey.stage = key
        if owner == APPOINTMENT_JOURNEY:
            await journey_state(session, request.app.state.settings, run, key, now, activate=True)
    return {"generation": run.id}


@router.post("/scenarios/{key}/start")
async def start(key: str, session: Transaction, request: Request, walkthrough: bool = False):
    scenario_key(key)
    visit, now = await authorized_visit(session, request, lock=True)
    return await activate_scenario(session, request, visit, key, now, walkthrough=walkthrough)


@router.post("/scenarios/{key}/advance")
async def advance(key: str, body: Generation, session: Transaction, request: Request):
    if key not in {"maintenance-reminder", "appointment-reminder"}:
        raise HTTPException(404, "This stage has no connected reminder progression.")
    visit, now = await authorized_visit(session, request, lock=True)
    run = await get_run(session, visit, key, body.generation, walkthrough=True)
    await require_idle(session, visit)
    await journey_state(session, request.app.state.settings, run, key, now)
    journey = await session.get_one(DemoAppointmentJourney, run.tenant_id)
    next_key = "book" if key == "maintenance-reminder" else "cancel"
    index = tuple(SCENARIOS).index(next_key)
    if journey.progress.get(next_key) == "completed":
        index += 1
    destination = tuple(SCENARIOS)[index]
    return {
        **await activate_scenario(session, request, visit, destination, now, walkthrough=True),
        "stage": destination,
    }


@router.post("/scenarios/{key}/reset")
async def reset(key: str, body: Generation, session: Transaction, request: Request, walkthrough: bool = False):
    visit, now = await authorized_visit(session, request, lock=True)
    run = await get_run(session, visit, key, body.generation, walkthrough=walkthrough)
    if visit.resets >= request.app.state.settings.demo_reset_limit:
        logger.info("Guided demo reset limit reached")
        raise HTTPException(429, "You’ve reached this session’s reset limit.")
    take_write(visit, now)
    visit.resets += 1
    visit.active_scenario = run.scenario
    run.retired_at = now
    await session.flush()
    replacement = await allocate(session, request, visit, run.scenario, now)
    if run.scenario == APPOINTMENT_JOURNEY:
        key = "maintenance-reminder"
        await journey_state(session, request.app.state.settings, replacement, key, now, activate=True)
    return {"generation": replacement.id, "stage": key}


async def scenario_state(session, visit, run, now):
    records, completed = await state(session, run, now)
    if completed and not run.completed_at:
        run.completed_at = now
        run.skipped_at = None
    return records


@router.get("/scenarios/{key}")
async def inspect(key: str, session: Transaction, request: Request, walkthrough: bool = False):
    visit, now = await authorized_visit(session, request, lock=True)
    run = await get_run(session, visit, key, walkthrough=walkthrough)
    records = (await journey_state(session, request.app.state.settings, run, key, now)
               if run.scenario == APPOINTMENT_JOURNEY else await scenario_state(session, visit, run, now))
    return {"generation": run.id, "records": records, "session": await summary(session, visit)}


@router.post("/scenarios/{key}/skip")
async def skip(key: str, body: Generation, session: Transaction, request: Request, walkthrough: bool = False):
    visit, now = await authorized_visit(session, request, lock=True)
    run = await get_run(session, visit, key, body.generation, walkthrough=walkthrough)
    take_write(visit, now)
    if run.scenario == APPOINTMENT_JOURNEY:
        await journey_state(session, request.app.state.settings, run, key, now, skip=True)
    else:
        await scenario_state(session, visit, run, now)
        if not run.completed_at and not run.skipped_at:
            run.skipped_at = now
    return await summary(session, visit)


@router.get("/scenarios/{key}/{generation}/messages")
async def messages(key: str, generation: UUID, session: Transaction, request: Request,
                   before_at: AwareDatetime | None = None, before_id: UUID | None = None, walkthrough: bool = False):
    visit, _ = await authorized_visit(session, request)
    run = await get_run(session, visit, key, generation, walkthrough=walkthrough)
    dealer = await session.get_one(Tenant, run.tenant_id)
    customer = await session.get_one(Customer, run.customer_id)
    result = await message_page(session, dealer, customer, 40, before_at, before_id)
    result["customer"] = {"name": customer.name}
    accepted = select(Message.id).where(Message.tenant_id == run.tenant_id, *visitor_sms())
    if run.scenario == APPOINTMENT_JOURNEY:
        # Older messages have no stage. Treat their shared history conservatively.
        accepted = accepted.where(or_(Message.guided_stage == key, Message.guided_stage.is_(None)))
    result["customer_has_texted"] = await session.scalar(select(accepted.exists()))
    return result


@router.post("/scenarios/{key}/{generation}/messages", status_code=201)
async def send(key: str, generation: UUID, body: DemoMessage, session: Transaction, request: Request,
               walkthrough: bool = False):
    if not body.body.strip() or len(body.body) > 500:
        raise HTTPException(422, "Enter a message between 1 and 500 characters.")
    visit, now = await authorized_visit(session, request, lock=True)
    run = await get_run(session, visit, key, generation, walkthrough=walkthrough)
    customer = await session.get_one(Customer, run.customer_id)
    external = f"guided:{body.request_id}"
    existing = await session.scalar(select(Message).where(
        Message.tenant_id == run.tenant_id, Message.provider == "simulation", Message.external_message_id == external,
    ))
    if existing:
        if existing.body != body.body:
            raise HTTPException(409, "Request already used for another message.")
        return {"conversation_id": existing.conversation_id, "message_id": existing.id, "status": "duplicate"}
    take_write(visit, now)
    settings = request.app.state.settings
    consent = await consent_for(session, run.tenant_id, "simulation", customer.phone_number, SIMULATED_RECIPIENT)
    suppressed = bool(consent and consent.suppressed)
    command = sms_control(body.body, suppressed=suppressed)
    requires_idle = not suppressed and command not in {"STOP", "START"}
    if requires_idle:
        await require_idle(session, visit)
    if run.scenario == APPOINTMENT_JOURNEY and requires_idle:
        records = await journey_state(session, settings, run, key, now)
        if records["journey_unavailable"]:
            raise HTTPException(409, records.get("journey_problem",
                "This stage needs a current appointment. Restart the journey or open this scenario independently."))
    take_turn(visit, settings)
    receipt = await ingest_sms(session, settings, run.tenant_id, InboundSMS(
        sender_phone=customer.phone_number, recipient_phone=SIMULATED_RECIPIENT,
        body=body.body, provider="simulation", external_message_id=external,
    ))
    if run.scenario == APPOINTMENT_JOURNEY and receipt.status == "persisted":
        message = await session.get_one(Message, receipt.message_id)
        message.guided_stage = key
    return receipt


@router.post("/scenarios/{key}/workspace")
async def workspace(key: str, body: Generation, session: Transaction, request: Request, response: Response,
                    walkthrough: bool = False):
    visit, now = await authorized_visit(session, request, lock=True)
    run = await get_run(session, visit, key, body.generation, walkthrough=walkthrough)
    take_write(visit, now)
    visit.active_scenario = run.scenario
    employee = await session.get_one(Employee, run.employee_id)
    await session.execute(update(EmployeeSession).where(
        EmployeeSession.tenant_id == run.tenant_id, EmployeeSession.employee_id == employee.id,
        EmployeeSession.revoked_at.is_(None),
    ).values(revoked_at=now))
    token, _ = await new_session(session, employee)
    await session.flush()
    credential = await session.scalar(select(EmployeeSession).where(EmployeeSession.token_digest == credential_digest(token)))
    credential.expires_at = visit.expires_at
    set_cookie(response, request.app.state.settings, token, staff=True,
               max_age=max(1, int((visit.expires_at - now).total_seconds())))
    thread = await session.scalar(select(Conversation.id).where(
        Conversation.tenant_id == run.tenant_id, Conversation.customer_id == run.customer_id,
        Conversation.status == "open",
    ).order_by(Conversation.updated_at.desc()).limit(1))
    destination = SCENARIOS[key].destination
    if destination == "/inbox" and thread:
        destination += f"/{thread}"
        if key == "consultation":
            request_id = await session.scalar(select(Consultation.id).join(Conversation, and_(
                Conversation.tenant_id == Consultation.tenant_id, Conversation.id == Consultation.conversation_id,
            )).where(
                Consultation.tenant_id == run.tenant_id, Consultation.conversation_id == thread,
                Consultation.status == "open", Conversation.owner == "ai",
                Consultation.ownership_version == Conversation.ownership_version,
                or_(Consultation.assigned_id.is_(None), Consultation.assigned_id == run.employee_id),
            ).order_by(Consultation.created_at.desc(), Consultation.id).limit(1))
            if request_id:
                destination += f"?answer={request_id}"
    if destination == "/customers":
        destination += f"/{run.customer_id}"
    return {"destination": destination}
