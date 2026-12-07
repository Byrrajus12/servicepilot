import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import httpx
import pytest
from agents import RunContextWrapper
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.engine import URL

from servicepilot.agent import advisor, execution
from servicepilot.agent.advisor import AdvisorOutput, ModelReply
from servicepilot.agent.tools import AdvisorContext, report_vehicle_sold, save_survey_feedback, update_service_relationship
from servicepilot.appointments.models import Appointment
from servicepilot.config import SIMULATED_RECIPIENT, Settings
from servicepilot.conversations.models import Message
from servicepilot.conversations.schemas import InboundSMS
from servicepilot.customers.models import Customer
from servicepilot.guided.models import DemoRun, DemoVisit
from servicepilot.guided.session import cookie_name
from servicepilot.lifecycle.demo import provision, reminder_slot
from servicepilot.lifecycle.evaluate import survey_diagnostics
from servicepilot.lifecycle.feedback import SurveyAnswers, answer_patch, issue_link, submit, token_digest
from servicepilot.lifecycle.models import LifecycleEvent, MaintenanceDue, Outreach, ServiceVisit, Survey
from servicepilot.lifecycle.outreach import discover, queue_due, scheduled_time, source_filter
from servicepilot.lifecycle.service import complete_appointment
from servicepilot.main import create_app
from servicepilot.seed import seed_database
from servicepilot.sms.delivery import deliver_next
from servicepilot.sms.ingest import ingest_sms
from servicepilot.sms.models import SMSConsent, SMSDelivery
from servicepilot.sms.transport import SimulationTransport
from servicepilot.tenancy.models import Tenant
from servicepilot.vehicles.models import Vehicle
from test_agent import invoke

SLUG = "cedar-ridge-motors"


def configured():
    return Settings(
        _env_file=None, database_url=URL.create("postgresql+asyncpg", database="test").render_as_string(),
        enable_sms_simulation=True, openai_api_key="synthetic",
    )


def test_window_honors_dealership_time_and_outage_cutoff():
    settings = configured()
    dealer = Tenant(timezone="America/Detroit")
    before_dst = datetime(2026, 3, 7, 23, tzinfo=UTC)
    assert scheduled_time("maintenance", before_dst, dealer, settings) == datetime(2026, 3, 8, 13, tzinfo=UTC)
    assert scheduled_time("appointment", before_dst, dealer, settings) == datetime(2026, 3, 7, 22, 45, tzinfo=UTC)


def test_demo_reminder_slot_respects_local_hours_and_closed_dates():
    dealer = Tenant(timezone="America/Detroit", service_days=list(range(5)), closed_dates=[date(2026, 3, 9)],
                    opens_at=time(8), closes_at=time(17), appointment_minutes=30,
                    service_catalog={"oil change": {"minutes": 45}})
    sunday = datetime(2026, 3, 8, 18, tzinfo=UTC)
    slot = reminder_slot(dealer, configured(), sunday, "Oil change")
    assert slot.start == datetime(2026, 3, 10, 12, tzinfo=UTC)
    assert slot.end - slot.start == timedelta(minutes=45)


async def test_lifecycle_instructions_reach_the_main_advisor(monkeypatch):
    async def fake_runner(agent, *, context, **_):
        instructions = " ".join(agent.instructions.split())
        assert "staff and recommend omitted" in instructions
        assert "their new answer was not saved" in instructions
        assert "directly replying to an appointment reminder" in instructions
        assert "save_survey_feedback" not in advisor.CONFIRMATION_INSTRUCTIONS
        schema = save_survey_feedback.params_json_schema["$defs"]["SurveyAnswers"]
        assert "staff" not in schema.get("required", []) and "recommend" not in schema.get("required", [])
        return Mock(final_output=AdvisorOutput(sms="Thanks."), context_wrapper=RunContextWrapper(context))

    monkeypatch.setattr(advisor.Runner, "run", fake_runner)
    context = AdvisorContext(tenant_id=uuid4(), conversation_id=uuid4(), customer_id=uuid4(),
                             sessions=None, inbound_id=uuid4(), attempt=1)
    assert (await advisor.run_advisor(configured(), context, "{}")).body == "Thanks."


def test_survey_diagnostics_show_answer_values_without_a_link_credential():
    token = "a" * 43
    expected = {"method": "sms", "absent_fields": ["staff", "recommend"]}
    details = survey_diagnostics(expected, {"overall": 4, "staff": 5, "recommend": False,
                                            "comments": f"/feedback#{token}", "token_digest": token}, "sms")
    assert details == {"expected": expected, "actual": {"method": "sms", "answers": {
        "overall": 4, "staff": 5, "recommend": False, "comments": "/feedback [private link]",
    }}}


@pytest.mark.parametrize("value", [0, 6, "4", True, 4.5])
def test_rating_validation(value):
    with pytest.raises(ValidationError):
        SurveyAnswers(overall=value)


def test_token_is_scoped_and_draft_keeps_optional_answers_unset():
    survey = Survey(draft={"overall": 3, "comments": "A long wait."})
    link = issue_link(survey, configured().feedback_origin)
    token = link.partition("#")[2]
    assert len(token) == 43 and survey.token_digest == token_digest("Bearer " + token)
    assert token != survey.token_digest
    assert answer_patch(survey, SurveyAnswers(overall=4, recommend=False)) == {
        "overall": 4, "recommend": False, "comments": "A long wait.",
    }


@pytest.mark.parametrize("first_method", ["web", "sms"])
async def test_survey_finalization_preserves_first_answer_and_audit(first_method):
    now = datetime.now(UTC)
    session = Mock()
    survey = Survey(id=uuid4(), tenant_id=uuid4(), customer_id=uuid4(), version=1, draft={},
                    expires_at=now + timedelta(days=1))
    assert await submit(session, survey, {"comments": "Waited 90 minutes."}, first_method, now) == "missing_required"
    assert await submit(session, survey, {"overall": 4, "recommend": False}, first_method, now) == "submitted"
    assert await submit(session, survey, {"overall": 5}, "sms" if first_method == "web" else "web", now) == "already_submitted"
    assert survey.answers == {"overall": 4, "recommend": False} and survey.method == first_method
    session.add.assert_called_once()
    assert session.add.call_args.args[0].kind == "survey_submitted"


def test_scheduler_sources_compile_with_explicit_tenant_and_customer_join():
    query = source_filter(Survey, Outreach.survey_id, "feedback").join(
        ServiceVisit, (ServiceVisit.id == Survey.visit_id) & (ServiceVisit.tenant_id == Survey.tenant_id),
    )
    statement = str(query.compile(dialect=dialect()))
    assert "NOT (EXISTS" in statement
    assert "customers.tenant_id = feedback_surveys.tenant_id" in statement


@pytest.fixture
def settings():
    return configured()


@pytest.fixture
async def records(committed_tenants):
    sessions, cleanup = committed_tenants
    async with sessions.begin() as session:
        await seed_database(session)
        dealers = (await session.scalars(select(Tenant))).all()
        cleanup.extend(dealer.id for dealer in dealers)
        dealer = next(item for item in dealers if item.slug == SLUG)
    return sessions, dealer


async def provision_case(records, settings, scenario, *, multiple=False):
    sessions, _ = records
    async with sessions.begin() as session:
        case = await provision(session, settings, SLUG, scenario, multiple)
    return UUID(case["customer_id"]), UUID(case["vehicle_id"]), case["phone"]


async def enqueue(records, settings, customer_id):
    sessions, _ = records
    async with sessions.begin() as session:
        now = await session.scalar(select(func.clock_timestamp()))
        return await queue_due(session, settings, now, customer_id)


async def delivery(records, settings, customer_id, *, send=True):
    sessions, dealer = records
    async with sessions() as session:
        row = await session.scalar(select(Outreach).where(
            Outreach.tenant_id == dealer.id, Outreach.customer_id == customer_id,
        ))
    if send:
        assert await deliver_next(sessions, settings, {"simulation": SimulationTransport()}, delivery_id=row.message_id)
    async with sessions() as session:
        return await session.get_one(Outreach, row.id), await session.get(SMSDelivery, row.message_id) if row.message_id else None


async def test_concurrent_scheduler_claims_send_one_authoritative_appointment(records, settings):
    sessions, dealer = records
    customer, vehicle, _ = await provision_case(records, settings, "appointment")
    assert sum(await asyncio.gather(*(enqueue(records, settings, customer) for _ in range(3)))) == 1
    job, receipt = await delivery(records, settings, customer)
    assert job.vehicle_id == vehicle and receipt.status == "delivered"
    assert receipt.confirmation_for_id is None and receipt.expires_at is None
    async with sessions.begin() as session:
        now = await session.scalar(select(func.clock_timestamp()))
        assert not await discover(session, settings, now, simulation_customer_id=customer)
        message = await session.get_one(Message, job.message_id)
        appointment = await session.get_one(Appointment, job.appointment_id)
        assert dealer.name in message.body and appointment.service_type in message.body
        assert await session.scalar(select(func.count(Outreach.id)).where(Outreach.customer_id == customer)) == 1


@pytest.mark.parametrize(("change", "reason"), [
    ("reschedule", "appointment_changed"), ("cancel", "appointment_changed"),
    ("stop", "sms_suppressed"), ("preference", "outreach_preference"),
])
async def test_appointment_invalidated_between_queue_and_send(records, settings, change, reason):
    sessions, dealer = records
    customer, _, phone = await provision_case(records, settings, "appointment")
    assert await enqueue(records, settings, customer)
    async with sessions.begin() as session:
        appointment = await session.scalar(select(Appointment).where(Appointment.customer_id == customer))
        if change == "reschedule":
            appointment.scheduled_start += timedelta(days=1)
            appointment.scheduled_end += timedelta(days=1)
        elif change == "cancel":
            appointment.status = "cancelled"
        elif change == "stop":
            session.add(SMSConsent(
                tenant_id=dealer.id, channel="simulation", sender=phone, recipient=SIMULATED_RECIPIENT, suppressed=True,
            ))
        else:
            (await session.get_one(Customer, customer)).appointment_reminders = False
    job, receipt = await delivery(records, settings, customer)
    assert receipt.status == "failed" and receipt.error_code == reason
    assert job.appointment_id == appointment.id


async def test_queued_outreach_expiration_prevents_transport_submission(records, settings):
    sessions, _ = records
    customer, _, _ = await provision_case(records, settings, "appointment")
    assert await enqueue(records, settings, customer)
    async with sessions.begin() as session:
        job = (await session.scalars(select(Outreach).where(Outreach.customer_id == customer))).one()
        now = await session.scalar(select(func.clock_timestamp()))
        job.expires_at = now - timedelta(seconds=1)

    transport = Mock(spec=SimulationTransport)
    assert await deliver_next(sessions, settings, {"simulation": transport}, delivery_id=job.message_id)
    transport.send.assert_not_called()
    job, receipt = await delivery(records, settings, customer, send=False)
    assert job.state == "suppressed" and job.reason == "outreach_expired"
    assert receipt.status == "failed" and receipt.error_code == "outreach_expired"
    assert not receipt.submission_started


@pytest.mark.parametrize(("change", "reason"), [
    ("former", "former_vehicle"), ("relocated", "service_relationship_changed"),
    ("scheduled", "maintenance_already_scheduled"), ("completed", "maintenance_completed"),
])
async def test_maintenance_eligibility_rechecked(records, settings, change, reason):
    sessions, dealer = records
    customer, vehicle_id, _ = await provision_case(records, settings, "maintenance")
    async with sessions.begin() as session:
        now = await session.scalar(select(func.clock_timestamp()))
        due = await session.scalar(select(MaintenanceDue).where(MaintenanceDue.customer_id == customer))
        if change == "former":
            (await session.get_one(Vehicle, vehicle_id)).ownership_reported_at = now
        elif change == "relocated":
            (await session.get_one(Customer, customer)).service_relationship = "relocated"
        else:
            start = now + (timedelta(hours=2) if change == "scheduled" else timedelta(hours=-2))
            appointment = Appointment(
                tenant_id=dealer.id, customer_id=customer, vehicle_id=vehicle_id, service_type=due.service_type,
                scheduled_start=start, scheduled_end=start + timedelta(hours=1),
            )
            session.add(appointment)
            await session.flush()
            if change == "completed":
                visit = await complete_appointment(session, dealer.id, appointment.id, now)
                assert (await complete_appointment(session, dealer.id, appointment.id, now)).id == visit.id
                await session.refresh(due)
                assert due.completed_visit_id == visit.id
    assert await enqueue(records, settings, customer)
    job, receipt = await delivery(records, settings, customer, send=False)
    assert job.state == "suppressed" and job.reason == reason and job.message_id is None and receipt is None


async def feedback_setup(records, settings):
    sessions, _ = records
    customer, _, phone = await provision_case(records, settings, "feedback")
    assert await enqueue(records, settings, customer)
    job, receipt = await delivery(records, settings, customer)
    assert receipt.status == "delivered"
    async with sessions() as session:
        text = (await session.get_one(Message, job.message_id)).body
    assert text.startswith("Thanks for visiting")
    token = text.split("/feedback#", 1)[1].split()[0]
    return customer, phone, job, {"Authorization": "Bearer " + token}


def api_client(sessions, settings):
    app = create_app(settings)
    app.state.session_factory = sessions
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.parametrize(("public_demo", "guided_survey", "status"), [
    pytest.param(False, False, 200, id="lifecycle"),
    pytest.param(True, False, 404, id="public-demo-ordinary-survey"),
    pytest.param(True, True, 200, id="public-demo-visit-survey"),
])
async def test_feedback_uses_app_configuration_without_lifespan(public_demo, guided_survey, status):
    origin = "https://demo.example.com"
    settings = Settings(
        _env_file=None, database_url="postgresql+asyncpg://localhost/test", public_demo=public_demo,
        enable_guided_demo=public_demo, enable_sms_simulation=public_demo, openai_api_key="synthetic",
        staff_browser_origin=origin, feedback_origin=origin,
    )
    now = datetime.now(UTC)
    survey = Survey(id=uuid4(), tenant_id=uuid4(), customer_id=uuid4(), visit_id=uuid4(),
                    version=1, draft={}, expires_at=now + timedelta(days=1))
    token = issue_link(survey, settings.feedback_origin).partition("#")[2]
    dealer = Tenant(name="Test Motors", timezone="America/Detroit")
    visit = ServiceVisit(service_type="Oil change", completed_at=now)
    session = Mock(scalar=AsyncMock(), get_one=AsyncMock(side_effect=[dealer, visit]), refresh=AsyncMock())

    @asynccontextmanager
    async def transaction():
        yield session

    sessions = Mock(side_effect=transaction, begin=transaction)
    headers = {"Authorization": f"Bearer {token}", "Origin": origin}
    run = None
    visit_lookup = []
    if guided_survey:
        demo_visit = DemoVisit(id=uuid4(), expires_at=now + timedelta(hours=1))
        run = DemoRun(tenant_id=survey.tenant_id, visit_id=demo_visit.id)
        headers["Cookie"] = f"{cookie_name(settings)}={'v' * 43}"
        visit_lookup = [demo_visit, now]

    lookup = [survey, run, *visit_lookup]
    async with api_client(sessions, settings) as client:
        session.scalar.side_effect = lookup + ([now] if status == 200 else [])
        form = await client.get("/feedback", headers=headers)
        session.scalar.side_effect = lookup + ([survey, now] if status == 200 else [])
        submission = await client.post("/feedback", headers=headers, json={"overall": 4})

    assert form.status_code == submission.status_code == status
    if status == 200:
        assert form.json()["dealership"] == dealer.name
        assert submission.json() == {"submitted": True, "already_submitted": False}
        assert survey.answers == {"overall": 4}
    else:
        session.get_one.assert_not_awaited()
        session.add.assert_not_called()


async def test_web_feedback_is_validated_private_and_final(records, settings):
    sessions, _ = records
    customer, _, job, headers = await feedback_setup(records, settings)
    async with api_client(sessions, settings) as client:
        assert (await client.get("/feedback", headers={"Authorization": "Bearer " + "x"*43})).status_code == 404
        form = await client.get("/feedback", headers=headers)
        assert form.status_code == 200 and form.headers["Cache-Control"] == "no-store"
        assert set(form.json()) == {"service_type", "completed_at", "submitted", "questions", "dealership", "completed_on", "draft"}
        assert (await client.post("/feedback", headers=headers, json={"staff": 5})).status_code == 422
        payload = {"overall": 4, "recommend": False, "comments": "Helpful staff, long wait."}
        assert (await client.post("/feedback", headers=headers, json=payload)).status_code == 200
        already = await client.post("/feedback", headers=headers, json={"overall": 5})
        assert already.json()["already_submitted"]
        assert (await client.get("/feedback", headers=headers)).json()["submitted"]
    async with sessions() as session:
        survey = await session.get_one(Survey, job.survey_id)
        assert survey.answers == payload and survey.method == "web"
        assert await session.scalar(select(func.count(LifecycleEvent.id)).where(
            LifecycleEvent.customer_id == customer, LifecycleEvent.kind == "survey_submitted",
        )) == 1


async def sms_turn(records, settings, phone, body, provider_id=None):
    sessions, dealer = records
    sms = InboundSMS(
        sender_phone=phone, recipient_phone=SIMULATED_RECIPIENT, provider="simulation",
        body=body, external_message_id=provider_id or str(uuid4()),
    )
    async with sessions.begin() as session:
        inbound = await ingest_sms(session, settings, dealer.id, sms)
    result = await execution.process_execution(sessions, settings, dealer.id, inbound.conversation_id, inbound.message_id)
    return inbound, result


@pytest.mark.parametrize("turns", [1, 2])
async def test_sms_feedback_omits_unanswered_optional_fields(records, settings, monkeypatch, turns):
    sessions, _ = records
    _, phone, job, _ = await feedback_setup(records, settings)
    comment = "The staff helped a lot, but I waited almost two hours."
    steps = iter([({"overall": 4, "comments": comment}, "submitted")] if turns == 1 else [
        ({"comments": comment}, "missing_required"), ({"overall": 4}, "submitted"),
    ])

    async def model(_, context, model_input):
        patch, status = next(steps)
        result = await invoke(save_survey_feedback, context, survey_id=str(job.survey_id), answers=patch,
                              customer_quote=json.loads(model_input)["current_inbound_sms"], authorized_to_submit=True)
        assert result["status"] == status
        return ModelReply("Thanks for the feedback.", 1, 1)

    monkeypatch.setattr(execution, "run_advisor", model)
    messages = [f"Please submit overall 4 out of 5. {comment}"] if turns == 1 else [
        f"I'd like to submit feedback over text. {comment}", "My overall rating was 4 out of 5.",
    ]
    for message in messages:
        _, result = await sms_turn(records, settings, phone, message)
        assert result.status == "completed"
    async with sessions() as session:
        survey = await session.get_one(Survey, job.survey_id)
        assert survey.method == "sms" and survey.answers == {"overall": 4, "comments": comment}


async def test_sms_draft_and_concurrent_web_submission_finalize_once(records, settings, monkeypatch):
    sessions, _ = records
    customer, phone, job, headers = await feedback_setup(records, settings)
    results = []

    async def model(_, context, model_input):
        text = json.loads(model_input)["current_inbound_sms"]
        assert job.survey_id == UUID(context.lifecycle["surveys"][0]["id"])
        assert headers["Authorization"].split()[-1] not in model_input
        patch = {"comments": "Helpful staff, long wait."} if text == "Helpful staff, long wait." else {"overall": 4}
        response = await invoke(
            save_survey_feedback, context, survey_id=str(job.survey_id), answers=patch,
            customer_quote=text, authorized_to_submit=text != "Helpful staff, long wait.",
        )
        results.append(response)
        return ModelReply("Thanks for the feedback.", 1, 1)

    monkeypatch.setattr(execution, "run_advisor", model)
    _, draft_turn = await sms_turn(records, settings, phone, "Helpful staff, long wait.")
    assert draft_turn.status == "completed"
    async with api_client(sessions, settings) as client:
        assert (await client.get("/feedback", headers=headers)).json()["draft"] == {"comments": "Helpful staff, long wait."}
        assert "draft_saved" in str(results[0])
        (_, sms_result), web = await asyncio.gather(
            sms_turn(records, settings, phone, "I give it a 4. Please submit it."),
            client.post("/feedback", headers=headers, json={"overall": 5}),
        )
        assert sms_result.status == "completed" and web.status_code == 200
    async with sessions() as session:
        survey = await session.get_one(Survey, job.survey_id)
        assert survey.answers == {"overall": 5 if survey.method == "web" else 4, "comments": "Helpful staff, long wait."}
        assert await session.scalar(select(func.count(LifecycleEvent.id)).where(
            LifecycleEvent.customer_id == customer, LifecycleEvent.kind == "survey_submitted",
        )) == 1


async def test_lifecycle_tools_preserve_other_vehicles_appointments_and_consent(records, settings, monkeypatch):
    sessions, _ = records
    customer, vehicle, phone = await provision_case(records, settings, "all", multiple=True)
    other_customer, other_vehicle, _ = await provision_case(records, settings, "maintenance")
    seen = []

    async def model(_, context, model_input):
        text = json.loads(model_input)["current_inbound_sms"]
        if text.startswith("I moved"):
            result = await invoke(update_service_relationship, context, status="relocated", customer_quote=text)
        else:
            assert len(context.lifecycle["vehicles"]) == 2
            result = await invoke(
                report_vehicle_sold, context, vehicle_id=str(other_vehicle if text.endswith("elsewhere.") else vehicle),
                customer_quote=text, ended_on=None,
            )
        seen.append(str(result))
        return ModelReply("Thanks for letting me know.", 1, 1)

    monkeypatch.setattr(execution, "run_advisor", model)
    for text in ("I sold a Ford elsewhere.", "I sold the Escape.", "I sold the Escape.", "I moved permanently."):
        _, result = await sms_turn(records, settings, phone, text)
        assert result.status == "completed"
    assert all(word in outcome for word, outcome in zip(("not_found", "updated", "already_updated", "updated"), seen))
    async with sessions() as session:
        vehicles = (await session.scalars(select(Vehicle).where(Vehicle.customer_id == customer))).all()
        assert {item.id for item in vehicles if item.ownership_reported_at} == {vehicle}
        assert all(item.ownership_ended_on is None for item in vehicles)
        assert (await session.get_one(Vehicle, other_vehicle)).customer_id == other_customer
        assert (await session.get_one(Customer, customer)).service_relationship == "relocated"
        assert await session.scalar(select(func.count(Appointment.id)).where(
            Appointment.customer_id == customer, Appointment.status == "scheduled",
        )) == 1
        assert await session.scalar(select(func.count(SMSConsent.id)).where(SMSConsent.sender == phone)) == 0


async def test_expired_feedback_link_and_foreign_customer_cannot_submit(records, settings, monkeypatch):
    sessions, _ = records
    _, _, job, headers = await feedback_setup(records, settings)
    async with sessions.begin() as session:
        foreign = await provision(session, settings, "harbor-point-auto", "feedback")
        now = await session.scalar(select(func.clock_timestamp()))
        (await session.get_one(Survey, job.survey_id)).expires_at = now - timedelta(seconds=1)
        foreign_dealer = await session.scalar(select(Tenant).where(Tenant.slug == "harbor-point-auto"))
    async with api_client(sessions, settings) as client:
        assert (await client.get("/feedback", headers=headers)).status_code == 410
        assert (await client.post("/feedback", headers=headers, json={"overall": 4})).status_code == 410

    async def model(_, context, model_input):
        result = await invoke(
            save_survey_feedback, context, survey_id=str(job.survey_id), answers={"overall": 4},
            customer_quote=json.loads(model_input)["current_inbound_sms"], authorized_to_submit=True,
        )
        assert "not_found" in str(result)
        return ModelReply("I couldn't find that survey.", 1, 1)

    monkeypatch.setattr(execution, "run_advisor", model)
    _, turn = await sms_turn((sessions, foreign_dealer), settings, foreign["phone"], "Submit my feedback as four out of five.")
    assert turn.status == "completed"
    async with sessions() as session:
        assert (await session.get_one(Survey, job.survey_id)).submitted_at is None


async def test_fabricated_lifecycle_commitment_is_not_published(records, settings, monkeypatch):
    _, _, phone = await provision_case(records, settings, "maintenance")

    async def model(*_):
        sms = "I submitted your survey."
        return ModelReply(sms, 1, 1, AdvisorOutput(sms=sms, lifecycle_commitment="survey_submitted"))

    monkeypatch.setattr(execution, "run_advisor", model)
    _, result = await sms_turn(records, settings, phone, "What time do you close?")
    assert result.status == "completed" and result.reply.body == execution.UNVERIFIED_OPERATION_REPLY
