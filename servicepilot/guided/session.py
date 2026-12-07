from datetime import timedelta
from hashlib import sha256
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from servicepilot.guided.models import DemoRun, DemoVisit, live_demo_run


def credential_digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def cookie_name(settings, *, staff=False):
    suffix = "guide_employee" if staff else "guide"
    return f"__Host-servicepilot_{suffix}" if settings.feedback_origin.startswith("https://") else f"servicepilot_{suffix}_local"


def set_cookie(response, settings, token, *, staff=False, max_age=86400):
    response.set_cookie(cookie_name(settings, staff=staff), token, max_age=max_age,
                        secure=settings.feedback_origin.startswith("https://"), httponly=True, samesite="lax")


def delete_cookie(response, settings, *, staff=False):
    response.delete_cookie(cookie_name(settings, staff=staff), secure=settings.feedback_origin.startswith("https://"),
                           httponly=True, samesite="lax")


def enabled(request):
    settings = request.app.state.settings
    if not settings.enable_guided_demo:
        raise HTTPException(404, "Guided demo is disabled.")
    return settings


def require_origin(request):
    settings = enabled(request)
    if request.headers.get("origin") != settings.feedback_origin:
        raise HTTPException(403, "Untrusted browser origin.")
    return settings


def browser_token(request):
    value = request.cookies.get(cookie_name(enabled(request)))
    if not value or len(value) != 43 or not value.isascii():
        return None
    return value


def expired(visit, now):
    return visit.ended_at is not None or visit.expires_at <= now


async def find_visit(session, request, *, lock=False):
    token = browser_token(request)
    if token is None:
        return None
    query = select(DemoVisit).where(DemoVisit.credential == credential_digest(token))
    return await session.scalar(query.with_for_update() if lock else query)


async def authorized_visit(session, request, *, lock=False):
    visit = await find_visit(session, request, lock=lock)
    now = await session.scalar(select(func.clock_timestamp()))
    if visit is None or expired(visit, now):
        raise HTTPException(410, "This demo session has expired.")
    return visit, now


async def transaction(request: Request):
    enabled(request)
    if request.method != "GET":
        require_origin(request)
    async with request.app.state.session_factory.begin() as session:
        yield session


Transaction = Annotated[AsyncSession, Depends(transaction, scope="function")]


def take_write(visit, now):
    if visit.write_window is None or now >= visit.write_window + timedelta(minutes=1):
        visit.write_window, visit.writes = now, 0
    if visit.writes >= 30:
        raise HTTPException(429, "Too many changes. Try again in a minute.")
    visit.writes += 1


def take_turn(visit, settings):
    if visit.turns >= settings.demo_turn_limit:
        raise HTTPException(429, "You’ve reached this session’s message limit.")
    visit.turns += 1


async def require_idle(session, visit):
    from servicepilot.agent.models import AgentExecution
    from servicepilot.conversations.models import Conversation

    in_flight = AgentExecution.status == "running"
    current = DemoRun.retired_at.is_(None)
    executions = (
        select(AgentExecution.id)
        .select_from(AgentExecution)
        .join(DemoRun, DemoRun.tenant_id == AgentExecution.tenant_id)
        .join(Conversation, and_(
            Conversation.tenant_id == AgentExecution.tenant_id,
            Conversation.id == AgentExecution.conversation_id,
        ))
        .where(
            DemoRun.visit_id == visit.id,
            Conversation.owner == "ai",
            or_(
                current & (AgentExecution.status.in_(("pending", "running")) | AgentExecution.next_attempt_at.is_not(None)),
                in_flight & (AgentExecution.lease_expires_at > func.clock_timestamp()),
            ),
        )
    )
    if await session.scalar(select(executions.exists())):
        raise HTTPException(409, "Wait for the current advisor message to finish.")


def current_run_query(visit, scenario):
    return select(DemoRun).where(
        DemoRun.visit_id == visit.id, DemoRun.scenario == scenario, DemoRun.retired_at.is_(None),
    )


async def active_employee(session, request, tenant_id):
    visit, now = await authorized_visit(session, request, lock=request.method not in ("GET", "HEAD"))
    run = await session.scalar(current_run_query(visit, visit.active_scenario).where(DemoRun.tenant_id == tenant_id))
    if run is None:
        raise HTTPException(401, "Open the employee workspace from the current scenario.")
    return visit, now


def work_allowed(tenant_id, *, demo_only=False):
    source, conditions = live_demo_run(tenant_id)
    active = exists(
        select(DemoRun.id).select_from(source).where(*conditions).correlate_except(DemoRun, DemoVisit)
    )
    if demo_only:
        return active
    normal = ~exists(select(DemoRun.id).where(DemoRun.tenant_id == tenant_id).correlate_except(DemoRun))
    return normal | active
