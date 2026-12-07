"""Staff-only browser access to isolated development SMS identities."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import AwareDatetime, StringConstraints
from sqlalchemy import String, and_, case, cast, exists, func, or_, select, tuple_

from servicepilot.agent.models import AgentExecution
from servicepilot.config import SIMULATED_RECIPIENT
from servicepilot.conversations.models import Conversation, Message
from servicepilot.conversations.schemas import InboundResult, InboundSMS, SMSContent
from servicepilot.conversations.service import resolve_customer
from servicepilot.customers.models import Customer
from servicepilot.lifecycle.models import Outreach
from servicepilot.seed import create_simulation_customer
from servicepilot.sms.ingest import ingest_sms
from servicepilot.sms.models import SMSConsent, SMSDelivery
from servicepilot.sms.policy import consent_for
from servicepilot.staff.auth import EmployeeTransaction
from servicepilot.staff.hub import Limit, Offset, customer_view, delivery_join, demo_enabled, page_of
from servicepilot.staff.routes import Input, StaffRoute
from servicepilot.tenancy.models import Tenant
from servicepilot.vehicles.models import Vehicle

router = APIRouter(prefix="/staff/demo", tags=["staff SMS demo"], route_class=StaffRoute)


class DemoMessage(Input):
    body: Annotated[str, StringConstraints(min_length=1, max_length=1600, pattern=r"^[^\x00]+$")]
    request_id: UUID


async def demo_dealership(tx: EmployeeTransaction, request: Request) -> Tenant:
    session, employee, _ = tx
    dealer = await session.get_one(Tenant, employee.tenant_id)
    if not demo_enabled(request, dealer):
        raise HTTPException(404, "Browser SMS demo is disabled")
    return dealer


def synthetic_customers(tenant_id: UUID):
    synthetic_vin = func.concat("SPSIM", func.upper(func.substr(func.replace(cast(Customer.id, String), "-", ""), 1, 12)))
    return select(Customer).where(
        Customer.tenant_id == tenant_id, Customer.phone_number.op("~")(r"^\+142555501[0-9]{2}$"),
        exists().where(Vehicle.tenant_id == Customer.tenant_id, Vehicle.customer_id == Customer.id,
                       Vehicle.vin == synthetic_vin),
    )


async def demo_identity(tx: EmployeeTransaction, request: Request, customer_id: UUID):
    dealer = await demo_dealership(tx, request)
    session, _, _ = tx
    customer = await session.scalar(synthetic_customers(dealer.id).where(Customer.id == customer_id))
    if customer is None:
        raise HTTPException(404, "Synthetic customer not found")
    _, resolved = await resolve_customer(session, dealer.id, customer.phone_number)
    if resolved is None or resolved.id != customer.id:
        raise HTTPException(409, "Synthetic phone number is no longer unique")
    return dealer, customer


def simulation_threads(customer: Customer):
    return (
        Conversation.tenant_id == customer.tenant_id, Conversation.customer_id == customer.id,
        Conversation.sender_number == customer.phone_number, Conversation.recipient_number == SIMULATED_RECIPIENT,
    )


@router.get("/customers")
async def list_identities(tx: EmployeeTransaction, request: Request, limit: Limit = 30, offset: Offset = 0) -> dict:
    dealer = await demo_dealership(tx, request)
    session, _, _ = tx
    rows = await session.scalars(synthetic_customers(dealer.id).order_by(
        Customer.created_at.desc(), Customer.id.desc(),
    ).offset(offset).limit(limit + 1))
    return page_of([customer_view(customer) for customer in rows], offset, limit)


@router.post("/customers", status_code=201)
async def provision_identity(tx: EmployeeTransaction, request: Request) -> dict:
    dealer = await demo_dealership(tx, request)
    session, _, _ = tx
    try:
        phone = await create_simulation_customer(session, dealer.slug)
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
    customer = (await session.scalars(synthetic_customers(dealer.id).where(Customer.phone_number == phone))).one()
    return customer_view(customer)


@router.post("/customers/{customer_id}/messages", status_code=201)
async def send_demo_sms(customer_id: UUID, body: DemoMessage, tx: EmployeeTransaction, request: Request) -> InboundResult:
    dealer, customer = await demo_identity(tx, request, customer_id)
    session, _, _ = tx
    if not body.body.strip():
        raise HTTPException(422, "SMS must contain text")
    # Reuse the normal simulation input and ingestion contracts.
    sms = SMSContent(sender_phone=customer.phone_number, body=body.body,
                     external_message_id=f"staff-demo:{customer.id}:{body.request_id}")
    result = await ingest_sms(session, request.app.state.settings, dealer.id, InboundSMS(
        **sms.model_dump(), recipient_phone=SIMULATED_RECIPIENT, provider="simulation",
    ))
    thread = await session.scalar(select(Conversation.id).where(
        *simulation_threads(customer), Conversation.id == result.conversation_id,
    ))
    if thread is None:
        raise HTTPException(409, "The conversation identity changed")
    if result.status == "duplicate":
        message = await session.get_one(Message, result.message_id)
        if message.body != sms.body:
            raise HTTPException(409, "Request ID already used for a different message")
    return result


@router.get("/customers/{customer_id}/messages")
async def demo_messages(
    customer_id: UUID, tx: EmployeeTransaction, request: Request, limit: Limit = 40,
    before_at: AwareDatetime | None = None, before_id: UUID | None = None,
) -> dict:
    dealer, customer = await demo_identity(tx, request, customer_id)
    session, _, _ = tx
    return await message_page(session, dealer, customer, limit, before_at, before_id)


async def message_page(session, dealer, customer, limit, before_at=None, before_id=None):
    receipt = and_(SMSDelivery.provider == "simulation", SMSDelivery.status == "delivered")
    inbound = Message.direction == "inbound"
    visible_at = case((receipt, SMSDelivery.delivered_at), else_=Message.occurred_at)
    work_pending = or_(AgentExecution.status.in_(("pending", "running")), AgentExecution.next_attempt_at.is_not(None))
    rows = select(
        Message.id, visible_at.label("at"), Message.direction, Outreach.kind.label("outreach_kind"),
        case((or_(inbound, receipt), Message.body), else_=None).label("body"),
        case(
            (inbound & work_pending & (Conversation.owner == "human"), "held"),
            (inbound & work_pending, "processing"),
            (inbound & (AgentExecution.status == "failed") & (
                AgentExecution.error_code.is_distinct_from("addressed_by_employee")
            ), "failed"),
            (inbound, "received"), else_=SMSDelivery.status,
        ).label("status"), SMSDelivery.delivered_at,
    ).select_from(Message).outerjoin(Outreach, and_(
        Outreach.message_id == Message.id, Outreach.tenant_id == Message.tenant_id,
        Outreach.conversation_id == Message.conversation_id,
    )).join(Conversation, and_(
        Conversation.tenant_id == Message.tenant_id, Conversation.id == Message.conversation_id,
    )).outerjoin(SMSDelivery, delivery_join()).outerjoin(AgentExecution, and_(
        inbound, AgentExecution.id == Message.id, AgentExecution.tenant_id == Message.tenant_id,
        AgentExecution.conversation_id == Message.conversation_id,
    )).where(
        Message.tenant_id == dealer.id, Message.provider == "simulation", *simulation_threads(customer),
        or_(inbound, SMSDelivery.provider == "simulation"),
    )
    # These pages keep undelivered outbound body text private while allowing delivery status to update in place.
    if (before_at is None) != (before_id is None):
        raise HTTPException(422, "Provide both message cursor fields")
    if before_at is not None:
        rows = rows.where(tuple_(visible_at, Message.id) < (before_at, before_id))
    results = (await session.execute(rows.order_by(visible_at.desc(), Message.id.desc()).limit(limit + 1))).mappings().all()
    thread = await session.scalar(select(Conversation).where(*simulation_threads(customer)).order_by(
        (Conversation.status == "open").desc(), Conversation.updated_at.desc(), Conversation.id,
    ).limit(1))
    advisor_pending = False
    consent = await consent_for(session, dealer.id, "simulation", customer.phone_number, SIMULATED_RECIPIENT)
    sms_suppressed = bool(consent and consent.suppressed)
    if thread and thread.status == "open" and thread.owner == "ai" and not sms_suppressed:
        suppressed = exists(select(SMSConsent.id).where(
            SMSConsent.tenant_id == dealer.id, SMSConsent.channel == "simulation",
            SMSConsent.sender == thread.sender_number, SMSConsent.recipient == thread.recipient_number,
            or_(SMSConsent.suppressed, SMSConsent.last_opt_out_at >= Message.created_at),
        ))
        advisor_pending = bool(await session.scalar(select(exists(select(AgentExecution.id).join(
            Message, and_(Message.tenant_id == AgentExecution.tenant_id,
                          Message.conversation_id == AgentExecution.conversation_id,
                          Message.id == AgentExecution.source_message_id),
        ).outerjoin(
            SMSDelivery, and_(SMSDelivery.tenant_id == AgentExecution.tenant_id,
                              SMSDelivery.conversation_id == AgentExecution.conversation_id,
                              SMSDelivery.id == AgentExecution.reply_id),
        ).where(
            AgentExecution.tenant_id == dealer.id, AgentExecution.conversation_id == thread.id, ~suppressed,
            or_(work_pending, and_(AgentExecution.status == "completed", SMSDelivery.provider == "simulation",
                                   SMSDelivery.ai_ownership_version == thread.ownership_version,
                                   SMSDelivery.status.in_(("pending", "sending")))),
        )))))
    return {
        "customer": customer_view(customer), "dealership": dealer.name,
        "conversation_id": thread.id if thread else None, "advisor_pending": advisor_pending,
        "sms_suppressed": sms_suppressed,
        "items": [dict(row) for row in results[:limit]],
        "before": {"before_at": results[limit - 1]["at"], "before_id": results[limit - 1]["id"]}
        if len(results) > limit else None,
    }
