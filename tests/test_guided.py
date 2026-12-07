import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import dialect

from servicepilot.agent import execution
from servicepilot.agent.advisor import AdvisorOutput, ModelReply
from servicepilot.agent.models import AgentExecution
from servicepilot.agent.tools import (
    ask_dealership_staff, interpret_appointment_reply, propose_booking, propose_cancellation, propose_reschedule,
)
from servicepilot.appointments.service import AppointmentService
from servicepilot.config import SIMULATED_RECIPIENT, Settings
from servicepilot.conversations.models import Conversation, Message
from servicepilot.customers.models import Customer
from servicepilot.db.session import build_session_factory
from servicepilot.guided.cleanup import cleanup, maintenance_status
from servicepilot.guided.models import APPOINTMENT_STAGES, DemoAppointmentJourney, DemoReferralOpening, DemoRun, DemoVisit
from servicepilot.guided.report import human, inspect, recent, redact
from servicepilot.guided.scenarios import SCENARIOS, future_slot
from servicepilot.guided.session import cookie_name, credential_digest, require_idle, work_allowed
from servicepilot.integrations.mock_dms import MockDMSAdapter
from servicepilot.lifecycle.customer import report_former_vehicle, report_relationship
from servicepilot.lifecycle.feedback import DEFINITIONS, submit
from servicepilot.lifecycle.models import Outreach, Survey
from servicepilot.lifecycle.outreach import discover, queue_due
from servicepilot.main import create_app
from servicepilot.sms.delivery import deliver_next
from servicepilot.sms.ingest import sms_control
from servicepilot.sms.models import SMSConsent
from servicepilot.sms.transport import SendError, SimulationTransport
from servicepilot.staff.models import Consultation
from servicepilot.tenancy.models import Tenant
from test_agent import invoke

ORIGIN = "http://127.0.0.1:5173"
STAFF = {"X-ServicePilot-Workspace": "guided"}
SCENARIO = "/guided/scenarios/"
REMINDERS = {"appointment-reminder", "maintenance-reminder"}
WALKTHROUGH = "?walkthrough=1"


def config(**overrides):
    return Settings(_env_file=None, **({
        "database_url": "postgresql+asyncpg://localhost/test",
        "staff_browser_origin": ORIGIN, "feedback_origin": ORIGIN,
        "enable_guided_demo": True, "enable_sms_simulation": True, "openai_api_key": "synthetic",
    } | overrides))


def test_guided_mode_refuses_carrier_and_unsafe_public_defaults():
    with pytest.raises(ValidationError, match="requires simulation"):
        config(sms_transport="twilio")
    with pytest.raises(ValidationError, match="requires guided demo, OpenAI, HTTPS"):
        config(public_demo=True)
    safe = config(public_demo=True, staff_browser_origin="https://example.com",
                  feedback_origin="https://example.com")
    assert cookie_name(safe).startswith("__Host-")


@pytest.mark.parametrize(("body", "suppressed", "command"), [
    ("Cancel", False, "STOP"),
    (" STOP ", False, "STOP"),
    ("Can you cancel my appointment?", False, None),
    ("START", True, "START"),
    ("UNSTOP", True, "START"),
    ("YES", True, "START"),
    ("YES", False, None),
])
def test_shared_consent_classification_keeps_control_and_appointment_sms_distinct(body, suppressed, command):
    assert sms_control(body, suppressed=suppressed) == command


def test_demo_work_filter_correlates_to_source_tenant():
    sql = str(select(AgentExecution.id).where(work_allowed(AgentExecution.tenant_id)).compile(dialect=dialect()))
    assert sql.count("demo_runs.tenant_id = agent_executions.tenant_id") == 2
    assert "FROM demo_runs, agent_executions" not in sql


@pytest.mark.parametrize("busy", [False, True])
async def test_require_idle_compiles_visit_scoped_execution_query(busy):
    visit = DemoVisit(id=uuid4())
    session = AsyncMock()
    session.scalar.return_value = busy
    if busy:
        with pytest.raises(HTTPException) as error:
            await require_idle(session, visit)
        assert error.value.status_code == 409
    else:
        await require_idle(session, visit)

    session.scalar.assert_awaited_once()
    statement = session.scalar.await_args.args[0].compile(dialect=dialect())
    sql = str(statement)
    assert "SELECT EXISTS (SELECT agent_executions.id" in sql
    assert "FROM agent_executions JOIN demo_runs ON demo_runs.tenant_id = agent_executions.tenant_id" in sql
    assert "conversations.tenant_id = agent_executions.tenant_id" in sql
    assert "conversations.id = agent_executions.conversation_id" in sql
    assert "demo_runs.visit_id =" in sql and visit.id in statement.params.values()
    assert "conversations.owner =" in sql and "ai" in statement.params.values()
    assert "demo_runs.retired_at IS NULL" in sql
    assert "agent_executions.status IN" in sql
    assert any(isinstance(value, (tuple, list)) and list(value) == ["pending", "running"]
               for value in statement.params.values())
    assert "agent_executions.status =" in sql and "running" in statement.params.values()
    assert "agent_executions.next_attempt_at IS NOT NULL" in sql
    assert "agent_executions.lease_expires_at > clock_timestamp()" in sql


async def test_public_api_blocks_development_routes_and_untrusted_origin():
    settings = config(public_demo=True, staff_browser_origin="https://demo.example.com",
                      feedback_origin="https://demo.example.com")
    app = create_app(settings)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url=settings.feedback_origin) as browser:
        for path in ("/docs", "/simulations/sms", "/staff/demo/customers", "/staff/browser-session",
                     "/webhooks/twilio", "/staff/sessions"):
            assert (await browser.get(path)).status_code == 404
        result = await browser.post("/guided/session", headers={"Origin": "https://other.example.com"}, json={})
        assert result.status_code == 403
        result = await browser.post("/guided/opening", headers={"Origin": settings.feedback_origin},
                                    json={"referral": "person@example.com"})
        assert result.status_code == 422 and "person@example.com" not in result.text
        result = await browser.post("/guided/opening", headers={"Origin": settings.feedback_origin},
                                    json={"referral": "demo01"})
        assert result.status_code == 204
        assert (await browser.get("/staff/me")).status_code == 401


@pytest.mark.parametrize("immediate", [False, True])
async def test_journey_outreach_scope_compiles(immediate):
    session = AsyncMock()
    session.execute.return_value = Mock(**{"all.return_value": []})
    appointment, customer = uuid4(), uuid4()
    options = {"journey_appointment_id": appointment, "simulation_customer_id": customer} if immediate else {}
    assert not await discover(session, config(), datetime.now(UTC), **options)
    query = session.execute.await_args_list[0].args[0].compile(dialect=dialect())
    sql = str(query)
    assert "demo_runs.tenant_id = appointments.tenant_id" in sql
    assert "appointment-journey" in query.params.values()
    if immediate:
        assert appointment in query.params.values() and customer in query.params.values()
        assert "agent_executions AS" in sql and ".conversation_id = conversations.id" in sql
        assert "appointments.scheduled_start <=" not in sql
        assert session.execute.await_count == 1
    else:
        assert "appointments.scheduled_start <=" in sql


@pytest.fixture
def guided(isolated_migrated_database):
    settings = config()
    app = create_app(settings)
    # Requests and workers commit across connections. Keep their data scoped to this test.
    sessions = build_session_factory(isolated_migrated_database)
    app.state.session_factory = sessions

    @asynccontextmanager
    async def client():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                     headers={"Origin": ORIGIN}) as browser:
            yield browser

    return settings, sessions, client


async def visit(browser):
    catalog = (await browser.get("/guided/catalog")).json()
    assert len(catalog["scenarios"]) == 11
    response = await browser.post("/guided/session", json={})
    assert response.status_code == 200, response.text


async def begin(browser, scenario):
    response = await browser.post(SCENARIO + scenario + "/start")
    assert response.status_code == 200, response.text
    return response.json()["generation"]


async def view(browser, scenario, status="started"):
    result = await browser.get(SCENARIO + scenario)
    assert result.status_code == 200, result.text
    assert result.json()["session"]["progress"][scenario] == status
    return result.json()["records"]


async def send(browser, scenario, generation, text, **extra):
    return await browser.post(f"{SCENARIO}{scenario}/{generation}/messages",
                              json={"request_id": str(uuid4()), "body": text} | extra)


async def deliver(sessions, settings):
    assert await deliver_next(sessions, settings, {"simulation": SimulationTransport()})


async def queue_outreach(sessions, settings, run_id):
    async with sessions.begin() as session:
        run = await session.get_one(DemoRun, UUID(run_id))
        now = await session.scalar(select(func.clock_timestamp()))
        assert await queue_due(session, settings, now, customer_id=run.customer_id)


async def drain_outreach(sessions, settings, run_id):
    await queue_outreach(sessions, settings, run_id)
    await deliver(sessions, settings)


@pytest.mark.parametrize("scenario", SCENARIOS)
async def test_scenario_initial_records_and_authoritative_completion(guided, scenario, monkeypatch):
    settings, sessions, client = guided
    async with client() as browser:
        await visit(browser)
        generation = await begin(browser, scenario)
        records = await view(browser, scenario)
        assert records["vehicles"][0]["make"] == "Ford"
        if scenario in {"appointment-reminder", "maintenance-reminder", "sold-vehicle", "relocation",
                        "web-feedback", "sms-feedback"}:
            assert records["outreach"]["status"] == "scheduled"
            await queue_outreach(sessions, settings, generation)
            assert (await view(browser, scenario))["outreach"]["status"] == "pending"
            await deliver(sessions, settings)
            records = await view(browser, scenario, "completed" if scenario in REMINDERS else "started")
            assert records["outreach"]["status"] == "delivered"
        if scenario in {"book", "reschedule", "cancel"}:
            async with sessions.begin() as session:
                run = await session.get_one(DemoRun, UUID(generation))
                dealer = await session.get_one(Tenant, run.tenant_id)
                service = AppointmentService(MockDMSAdapter(session, run.tenant_id))
                ford = uuid5(run.id, "ford")
                original = uuid5(run.id, "appointment")
                now = await session.scalar(select(func.clock_timestamp()))
                start = future_slot(dealer, now).start + timedelta(days=1)
                if scenario == "book":
                    await service.book(run.customer_id, ford, start, "Brake inspection")
                elif scenario == "reschedule":
                    assert records["original_start"]
                else:
                    assert records["appointments"][0]["status"] == "scheduled"
            await view(browser, scenario)
            async with sessions.begin() as session:
                service = AppointmentService(MockDMSAdapter(session, run.tenant_id))
                if scenario == "book":
                    await service.book(run.customer_id, ford, start + timedelta(hours=2), "Oil change")
                elif scenario == "reschedule":
                    await service.reschedule(original, start)
                else:
                    await service.cancel(original)
        elif scenario in REMINDERS | {"consultation"}:
            async def advisor(_, context, _input):
                if scenario in REMINDERS:
                    return ModelReply("Thanks for letting us know.", 1, 1)
                if context.staff_fact:
                    return ModelReply(context.staff_fact, 1, 1, staff_answer_verified=True)
                result = await invoke(ask_dealership_staff, context, question="Is a loaner available on Friday?")
                assert result["status"] == "consultation_prepared"
                return ModelReply("I'll check with our service team.", 1, 1)

            monkeypatch.setattr(execution, "run_advisor", advisor)
            inbound = await send(browser, scenario, generation, {
                "appointment-reminder": "Thanks, that works!",
                "maintenance-reminder": "No thanks.",
                "consultation": "Is a loaner available on Friday?",
            }[scenario])
            assert inbound.status_code == 201
            assert await execution.process_next(sessions, settings)
            await view(browser, scenario, "completed" if scenario in REMINDERS else "started")
            await deliver(sessions, settings)
            if scenario in REMINDERS:
                async with sessions.begin() as session:
                    run = await session.get_one(DemoRun, UUID(generation))
                    dealer = await session.get_one(Tenant, run.tenant_id)
                    now = await session.scalar(select(func.clock_timestamp()))
                    start = future_slot(dealer, now).start
                    service = AppointmentService(MockDMSAdapter(session, run.tenant_id))
                    if scenario == "appointment-reminder":
                        await service.reschedule(uuid5(run.id, "appointment"), start)
                    else:
                        await service.book(run.customer_id, uuid5(run.id, "ford"), start, "Tire rotation")
                records = await view(browser, scenario, "completed")
                assert records["appointments"][0]["status"] == "scheduled"
                if scenario == "appointment-reminder":
                    assert records["appointments"][0]["scheduled_start"] != records["original_start"]
                    async with sessions.begin() as session:
                        service = AppointmentService(MockDMSAdapter(session, run.tenant_id))
                        await service.cancel(uuid5(run.id, "appointment"))
                    assert (await view(browser, scenario, "completed"))["appointments"][0]["status"] == "cancelled"
                else:
                    assert records["appointments"][0]["service_type"] == "Tire rotation"
            if scenario == "consultation":
                records = await view(browser, scenario)
                assert records["consultations"][0]["status"] == "open"
                assert (await browser.post(f"{SCENARIO}{scenario}/workspace", json={"generation": generation})).is_success
                async with sessions() as session:
                    consultation = await session.scalar(select(Consultation).where(
                        Consultation.conversation_id == UUID(records["conversation_id"])))
                response = await browser.put(f"/staff/conversations/{consultation.conversation_id}/consultations/"
                                             f"{consultation.id}/answer", headers=STAFF,
                                             json={"public_fact": "A loaner is available on Friday."})
                assert response.is_success, response.text
                await view(browser, scenario)
                assert await execution.process_next(sessions, settings)
                await view(browser, scenario)
                await deliver(sessions, settings)
        elif scenario in {"sold-vehicle", "relocation"}:
            response = await send(browser, scenario, generation, "I sold it." if scenario == "sold-vehicle" else "I moved.")
            assert response.status_code == 201
            async with sessions.begin() as session:
                run = await session.get_one(DemoRun, UUID(generation))
                thread = await session.get_one(Conversation, UUID(response.json()["conversation_id"]))
                message = UUID(response.json()["message_id"])
                now = await session.scalar(select(func.clock_timestamp()))
                if scenario == "sold-vehicle":
                    assert await report_former_vehicle(session, thread, message, uuid5(run.id, "ford"), None, now) == "updated"
                else:
                    assert await report_relationship(session, thread, message, "relocated") == "updated"
        elif scenario in {"web-feedback", "sms-feedback"}:
            if scenario == "web-feedback":
                messages = await browser.get(f"{SCENARIO}{scenario}/{generation}/messages")
                token = messages.json()["items"][0]["body"].split("/feedback#")[1].split()[0]
                headers = {"Authorization": "Bearer " + token}
                form = await browser.get("/feedback", headers=headers)
                assert form.is_success and form.json()["questions"] == DEFINITIONS[1]
                answers = {"overall": 4, "recommend": False, "comments": "The staff were helpful."}
                assert (await browser.post("/feedback", headers=headers, json=answers)).is_success
                survey = (await view(browser, scenario, "completed"))["survey"]
                assert survey["method"] == "web" and survey["answers"] == answers
                async with client() as visitor:
                    missing = await visitor.get("/feedback", headers=headers)
                    assert missing.status_code == 404
                    assert missing.json()["detail"] == "This survey link is invalid."
                    assert (await visitor.post("/feedback", headers=headers, json=answers)).status_code == 404
                    await visit(visitor)
                    assert (await visitor.get("/feedback", headers=headers)).status_code == 404
                    assert (await visitor.post("/feedback", headers=headers, json=answers)).status_code == 404
                new = await browser.post(f"{SCENARIO}{scenario}/reset", json={"generation": generation})
                assert new.is_success
                assert (await browser.get("/feedback", headers=headers)).status_code == 404
                assert (await browser.post("/feedback", headers=headers, json=answers)).status_code == 404
                generation = new.json()["generation"]
                await drain_outreach(sessions, settings, generation)
                messages = await browser.get(f"{SCENARIO}{scenario}/{generation}/messages")
                token = messages.json()["items"][0]["body"].split("/feedback#")[1].split()[0]
                assert (await browser.post("/feedback", headers={"Authorization": "Bearer " + token},
                                           json={"overall": 4})).is_success
            else:
                async with sessions.begin() as session:
                    run = await session.get_one(DemoRun, UUID(generation))
                    survey = await session.scalar(select(Survey).where(Survey.tenant_id == run.tenant_id))
                    survey.draft = {"comments": "Helpful staff, long wait."}
                assert (await view(browser, scenario))["survey"]["answers"] is None
                async with sessions.begin() as session:
                    survey = await session.get_one(Survey, survey.id)
                    now = await session.scalar(select(func.clock_timestamp()))
                    assert await submit(session, survey, survey.draft | {"overall": 3}, "sms", now) == "submitted"
        else:
            assert scenario == "takeover"
            question = "How much for front brake pads on my SUV?"
            acknowledgment = "I'll check with our service team."
            employee_reply = "Front pads are $189 installed."

            async def advisor(_, context, model_input):
                assert json.loads(model_input)["current_inbound_sms"] == question
                result = await invoke(ask_dealership_staff, context, question="What is the front brake pad price for this Ford Escape?")
                assert result["status"] == "consultation_prepared"
                return ModelReply(acknowledgment, 1, 1, AdvisorOutput(sms=acknowledgment, staff_commitment="new_request"))

            monkeypatch.setattr(execution, "run_advisor", advisor)
            message_path = f"{SCENARIO}takeover/{generation}/messages"
            initial = (await browser.get(message_path)).json()
            assert initial["advisor_pending"]
            assert [(item["direction"], item["body"]) for item in initial["items"]] == [("inbound", question)]
            assert await execution.process_next(sessions, settings)
            await deliver(sessions, settings)
            request, = (await view(browser, scenario))["consultations"]
            assert request["status"] == "open" and request["public_fact"] is None
            assert acknowledgment in [item["body"] for item in (await browser.get(message_path)).json()["items"]]
            assert (await browser.post(f"{SCENARIO}{scenario}/workspace", json={"generation": generation})).is_success
            thread = "/staff/conversations/" + records["conversation_id"]
            takeover = await browser.put(thread + "/ownership/human", json={"expected_version": 0}, headers=STAFF)
            assert takeover.is_success, takeover.text
            assert not (await browser.get(message_path)).json()["advisor_pending"]
            assert not any(item["status"] == "open" for item in (await view(browser, scenario))["consultations"])
            reply = await browser.post(thread + "/replies", headers=STAFF,
                                       json={"request_id": str(uuid4()), "body": employee_reply})
            assert reply.is_success, reply.text
            rejected = await browser.put(thread + "/ownership/ai", json={"expected_version": 1}, headers=STAFF)
            assert rejected.status_code == 409
            assert (await view(browser, scenario))["employee_sms_status"] == "pending"
            await deliver(sessions, settings)
            assert (await view(browser, scenario))["employee_sms_status"] == "delivered"
            returned = await browser.put(thread + "/ownership/ai", json={"expected_version": 1}, headers=STAFF)
            assert returned.is_success, returned.text
            assert employee_reply in [item["body"] for item in (await browser.get(message_path)).json()["items"]]
        final = await view(browser, scenario, "completed")
        if scenario in {"sold-vehicle", "relocation"}:
            assert not final["eligible"] and not final["sms_opt_out"] and final["visits"]
        assert (await browser.delete("/guided/session")).status_code == 204


@pytest.mark.parametrize("scenario", sorted(REMINDERS))
async def test_reminder_completion_rejects_unrelated_failed_and_retired_deliveries(guided, scenario, monkeypatch):
    settings, sessions, client = guided
    monkeypatch.setattr(execution, "run_advisor", AsyncMock(return_value=ModelReply("Hello!", 1, 1)))
    async with client() as browser, client() as other:
        await visit(browser)
        await visit(other)
        generation = await begin(browser, scenario)
        other_generation = await begin(other, scenario)
        await drain_outreach(sessions, settings, other_generation)
        await view(other, scenario, "completed")
        assert (await view(browser, scenario))["outreach"]["status"] == "scheduled"

        assert (await send(browser, scenario, generation, "Hello")).status_code == 201
        assert await execution.process_next(sessions, settings)
        await deliver(sessions, settings)
        assert (await view(browser, scenario))["outreach"]["status"] == "scheduled"

        await queue_outreach(sessions, settings, generation)
        failure = AsyncMock(spec=SimulationTransport)
        failure.send.side_effect = SendError("test_failure", "permanent")
        assert await deliver_next(sessions, settings, {"simulation": failure})
        assert (await view(browser, scenario))["outreach"]["status"] == "failed"
        async with sessions.begin() as session:
            run = await session.get_one(DemoRun, UUID(generation))
            service = AppointmentService(MockDMSAdapter(session, run.tenant_id))
            if scenario == "appointment-reminder":
                await service.cancel(uuid5(run.id, "appointment"))
            else:
                dealer = await session.get_one(Tenant, run.tenant_id)
                now = await session.scalar(select(func.clock_timestamp()))
                await service.book(run.customer_id, uuid5(run.id, "ford"), future_slot(dealer, now).start,
                                   "Tire rotation")
        await view(browser, scenario)

        reset = await other.post(f"{SCENARIO}{scenario}/reset", json={"generation": other_generation})
        assert reset.is_success, reset.text
        assert (await view(other, scenario))["outreach"]["status"] == "scheduled"
        assert (await other.get(f"{SCENARIO}{scenario}/{other_generation}/messages")).status_code == 409
        reset = await browser.post(f"{SCENARIO}{scenario}/reset", json={"generation": generation})
        assert reset.is_success, reset.text
        replacement = reset.json()["generation"]
        async with sessions.begin() as session:
            run = await session.get_one(DemoRun, UUID(replacement))
            customer = await session.get_one(Customer, run.customer_id)
            customer.appointment_reminders = customer.maintenance_reminders = False
        await queue_outreach(sessions, settings, replacement)
        assert (await view(browser, scenario))["outreach"]["status"] == "suppressed"
        await browser.delete("/guided/session")
        await other.delete("/guided/session")


async def test_guided_feedback_rejects_expired_visit(guided):
    settings, sessions, client = guided
    async with client() as browser:
        await visit(browser)
        generation = await begin(browser, "web-feedback")
        await drain_outreach(sessions, settings, generation)
        messages = await browser.get(f"{SCENARIO}web-feedback/{generation}/messages")
        token = messages.json()["items"][0]["body"].split("/feedback#")[1].split()[0]
        async with sessions.begin() as session:
            run = await session.get_one(DemoRun, UUID(generation))
            visitor = await session.get_one(DemoVisit, run.visit_id)
            visitor.expires_at = await session.scalar(select(func.now() - timedelta(seconds=1)))
        headers = {"Authorization": "Bearer " + token}
        for result in (await browser.get("/feedback", headers=headers),
                       await browser.post("/feedback", headers=headers, json={"overall": 4})):
            assert result.status_code == 410
            assert result.json()["detail"] == "This demo session has expired."


async def test_concurrent_provisioning_isolation_and_reset(guided):
    settings, sessions, client = guided
    async with client() as first, client() as second:
        assert (await first.post(SCENARIO + "book/start")).status_code == 410
        await first.get("/guided/catalog")
        allocations = await asyncio.gather(*[first.post("/guided/session", json={}) for _ in range(3)])
        assert all(item.is_success for item in allocations)
        ids = await asyncio.gather(*[begin(first, "book") for _ in range(3)])
        generation = ids[0]
        assert len(set(ids)) == 1
        await visit(second)
        second_id = await begin(second, "book")
        assert generation != second_id
        assert (await second.get(f"{SCENARIO}book/{generation}/messages")).status_code == 409
        assert (await second.post(SCENARIO + "book/reset", json={"generation": generation})).status_code == 409
        assert (await first.post(SCENARIO + "unknown/start")).status_code == 404
        assert (await send(first, "book", generation, "Hi", recipient_phone="+12065550111")).status_code == 422
        results = await asyncio.gather(*[send(first, "book", generation, "Hi") for _ in range(2)])
        assert sorted(response.status_code for response in results) == [201, 409]
        assert (await first.post(SCENARIO + "book/workspace", json={"generation": generation})).is_success
        profile = (await first.get("/staff/me", headers=STAFF)).json()
        assert profile["role"] == "advisor"
        assert (await first.get("/staff/me")).status_code == 401
        assert (await second.get("/staff/me", headers=STAFF)).status_code == 401
        async with sessions.begin() as session:
            dealer = Tenant(slug="guided-test-existing", name="Existing dealership")
            session.add(dealer)
            await session.flush()
            development = dealer.id
            legacy = Customer(tenant_id=development, name="Existing Customer", phone_number="+12065550112")
            session.add(legacy)
            await session.flush()
            other_run = await session.get_one(DemoRun, UUID(second_id))
            account = await session.scalar(select(DemoVisit).join(DemoRun).where(DemoRun.id == UUID(generation)))
            account.turns = settings.demo_turn_limit
        assert (await first.get(f"/staff/hub/customers/{legacy.id}", headers=STAFF)).status_code == 404
        assert (await first.get(f"/staff/hub/customers/{other_run.customer_id}", headers=STAFF)).status_code == 404
        reset = await first.post(SCENARIO + "book/reset", json={"generation": generation})
        assert reset.is_success, reset.text
        replacement = reset.json()["generation"]
        assert (await first.get("/staff/me", headers=STAFF)).status_code == 401
        assert (await send(first, "book", generation, "Old run")).status_code == 409
        assert (await send(first, "book", replacement, "New run")).status_code == 429
        assert not await execution.process_next(sessions, settings)
        async with sessions.begin() as session:
            await session.execute(update(DemoVisit).where(DemoVisit.id == account.id)
                                  .values(expires_at=func.now() - timedelta(days=2)))
        assert (await first.post(SCENARIO + "book/start")).status_code == 410
        async with sessions.begin() as session:
            deleted, _, _ = await cleanup(session, settings, 100)
            assert deleted == 2
            assert await session.get(Tenant, development)
            assert await session.get(DemoRun, UUID(second_id))
            assert await session.get(DemoRun, UUID(replacement)) is None
        await second.delete("/guided/session")


async def stage(browser, key, action="", **kwargs):
    method = browser.post if action else browser.get
    result = await method(SCENARIO + key + action + WALKTHROUGH, **kwargs)
    assert result.is_success, result.text
    return result.json()


async def test_opening_suggestion_uses_accepted_sms_and_connected_stage(guided):
    _, sessions, client = guided
    async with client() as browser:
        await visit(browser)
        takeover = await begin(browser, "takeover")
        seeded = (await browser.get(f"{SCENARIO}takeover/{takeover}/messages")).json()
        assert any(item["direction"] == "inbound" for item in seeded["items"])
        assert seeded["customer_has_texted"] is False
        generation = (await stage(browser, "book", "/start"))["generation"]
        book = f"{SCENARIO}book/{generation}/messages{WALKTHROUGH}"
        reminder = f"{SCENARIO}maintenance-reminder/{generation}/messages{WALKTHROUGH}"
        assert (await browser.get(book)).json()["customer_has_texted"] is False
        assert (await browser.post(book, json={"request_id": str(uuid4()), "body": "  "})).status_code == 422
        assert (await browser.get(book)).json()["customer_has_texted"] is False
        response = await browser.post(book, json={"request_id": str(uuid4()), "body": "STOP"})
        assert response.status_code == 201, response.text
        assert (await browser.get(book)).json()["customer_has_texted"] is True
        await stage(browser, "maintenance-reminder", "/start")
        shared = (await browser.get(reminder)).json()
        assert any(item["body"] == "STOP" for item in shared["items"])
        assert shared["customer_has_texted"] is False
        # Messages migrated from 0013 retain their text and have no stage.
        async with sessions.begin() as session:
            await session.execute(update(Message).where(Message.id == UUID(response.json()["message_id"]))
                                  .values(guided_stage=None))
        assert (await browser.get(reminder)).json()["customer_has_texted"] is True
        replacement = (await stage(browser, "maintenance-reminder", "/reset",
                                   json={"generation": generation}))["generation"]
        fresh = await browser.get(f"{SCENARIO}maintenance-reminder/{replacement}/messages{WALKTHROUGH}")
        assert fresh.json()["customer_has_texted"] is False
        await browser.delete("/guided/session")


async def test_referrals_distinguish_opening_visit_and_interaction(guided):
    settings, sessions, client = guided
    referral = f"demo-{uuid4().hex[:10]}"
    async with client() as browser, client() as ordinary:
        await browser.get("/guided/catalog")
        token = browser.cookies.get(cookie_name(settings))
        opening = {"referral": referral}
        for invalid in ("", "person@example.com", "UpperCase", "a" * 33):
            res = await browser.post("/guided/opening", json={"referral": invalid})
            assert res.status_code == 422
            if invalid:
                assert invalid not in res.text
        assert (await browser.post("/guided/opening", headers={"Origin": "https://other.example.com"}, json=opening)).status_code == 403
        for _ in range(2):
            assert (await browser.post("/guided/opening", json=opening)).status_code == 204
        async with sessions() as session:
            assert await session.scalar(select(func.count()).select_from(DemoVisit)) == 0
            now = await session.scalar(select(func.clock_timestamp()))
            rows = await recent(session, now, referral, 10)
            assert len(rows) == 1 and rows[0]["status"] == "opening only"
            assert rows[0]["interaction"] is None and rows[0]["opened_at"]
        await visit(browser)
        await visit(ordinary)
        async with sessions() as session:
            now = await session.scalar(select(func.clock_timestamp()))
            identified = (await recent(session, now, referral, 10))[0]
            assert identified["status"] == "current" and identified["interaction"] == "none observed"
            normal_id = await session.scalar(select(DemoVisit.id).where(
                DemoVisit.credential == credential_digest(ordinary.cookies.get(cookie_name(settings))),
            ))
            assert (await inspect(session, now, normal_id))["referral"] is None
        generation = await begin(browser, "book")
        secret = "a" * 43
        assert (await send(browser, "book", generation, f"Fictional https://demo.example.com/feedback#{secret}")).is_success
        async with sessions() as session:
            now = await session.scalar(select(func.clock_timestamp()))
            row = await inspect(session, now, identified["visit_id"])
            assert row["interaction"] == "observed" and row["customer_messages"] == 1
            assert row["scenarios_recorded"] == ["book"] and row["last_activity"]
            assert row["runs"][0]["transcript"][0]["speaker"] == "customer"
            assert row["runs"][0]["executions"][0]["status"] == "pending"
            output = human([redact(row, [])], True)
            assert "[redacted]" in output and secret not in output and token not in output
            assert "browser-based" in output
        await browser.delete("/guided/session")
        await ordinary.delete("/guided/session")


async def test_referral_retention_defers_for_active_visits_and_cleans_bounded_batches(session):
    settings = config(demo_retention_hours=168)
    now = await session.scalar(select(func.clock_timestamp()))
    old, current = now - timedelta(days=8), now - timedelta(days=1)
    visit = DemoVisit(credential=credential_digest(str(uuid4())), expires_at=now + timedelta(hours=1))
    session.add(visit)
    orphan = credential_digest(str(uuid4()))
    active = (visit.credential, "active-demo")
    session.add_all([
        DemoReferralOpening(browser_digest=orphan, referral="old-demo", opened_at=old),
        DemoReferralOpening(browser_digest=orphan, referral="recent-demo", opened_at=current),
        DemoReferralOpening(browser_digest=active[0], referral=active[1], opened_at=old),
    ])
    await session.flush()
    assert await maintenance_status(session, settings) == 4
    assert (await cleanup(session, settings, 1))[2] == 1
    assert await session.get(DemoReferralOpening, (orphan, "old-demo")) is None
    assert await session.get(DemoReferralOpening, (orphan, "recent-demo"))
    assert await session.get(DemoReferralOpening, active)
    visit.expires_at = old
    await session.flush()
    assert (await cleanup(session, settings, 1))[2] == 1
    assert await session.get(DemoReferralOpening, active) is None
    assert await session.get(DemoVisit, visit.id) is None


@pytest.mark.parametrize("during_reminders", [False, True])
async def test_connected_appointment_lifecycle(guided, monkeypatch, during_reminders):
    settings, sessions, client = guided
    async with client() as browser:
        await visit(browser)
        catalog = (await browser.get("/guided/catalog")).json()
        assert tuple(item["id"] for item in catalog["scenarios"][:5]) == APPOINTMENT_STAGES
        generation = (await stage(browser, "maintenance-reminder", "/start"))["generation"]
        async with sessions() as session:
            run = await session.get_one(DemoRun, UUID(generation))
            dealer = await session.get_one(Tenant, run.tenant_id)
            now = await session.scalar(select(func.clock_timestamp()))
            original = future_slot(dealer, now + timedelta(days=6)).start
            moved = future_slot(dealer, now + timedelta(days=8)).start
        await drain_outreach(sessions, settings, generation)
        initial = await stage(browser, "maintenance-reminder")
        thread = initial["records"]["conversation_id"]
        assert initial["records"]["outreach"]["status"] == "delivered"
        assert initial["records"]["maintenance"]["service_type"] == "Tire rotation"
        assert initial["records"]["appointments"] == []
        assert initial["session"]["walkthrough"]["progress"] == {"maintenance-reminder": "completed"}

        inputs = {
            "Please book my tire rotation": (propose_booking, {
                "vehicle_id": str(uuid5(run.id, "ford")), "scheduled_start": original.isoformat(),
                "service_type": "tire rotation",
            }),
        }

        async def advisor(_, context, model_input):
            snapshot = json.loads(model_input)
            text = snapshot["current_inbound_sms"]
            if text == "No thanks, not this week.":
                return ModelReply("Okay, thanks for letting us know.", 1, 1)
            if text == "Yes, please.":
                assert snapshot["active_confirmation_question"]
                assert await invoke(interpret_appointment_reply, context, decision="confirm") == "intent_recorded"
            else:
                tool, arguments = inputs[text]
                assert (await invoke(tool, context, **arguments))["status"] == "proposal_prepared"
            return ModelReply(None, 1, 1)

        monkeypatch.setattr(execution, "run_advisor", advisor)

        async def turn(key, body):
            path = f"{SCENARIO}{key}/{generation}/messages" + WALKTHROUGH
            receipt = await browser.post(path, json={"body": body, "request_id": str(uuid4())})
            assert receipt.status_code == 201, receipt.text
            assert receipt.json()["conversation_id"] == thread
            assert (await browser.get(path)).json()["advisor_pending"] is True
            if during_reminders and key == "maintenance-reminder" and body == "Yes, please.":
                advance_while_pending = await browser.post(
                    SCENARIO + key + "/advance" + WALKTHROUGH, json={"generation": generation},
                )
                assert advance_while_pending.status_code == 409
            result = await execution.process_execution(
                sessions, settings, run.tenant_id, UUID(thread), UUID(receipt.json()["message_id"]),
            )
            assert result.status == "completed"
            assert (await browser.get(path)).json()["advisor_pending"] is True
            await deliver(sessions, settings)
            assert (await browser.get(path)).json()["advisor_pending"] is False

        if not during_reminders:
            await turn("maintenance-reminder", "No thanks, not this week.")
            declined = await stage(browser, "maintenance-reminder")
            assert declined["records"]["appointments"] == []
            assert "book" not in declined["session"]["walkthrough"]["progress"]
            assert await stage(browser, "maintenance-reminder", "/advance", json={"generation": generation}) == {
                "stage": "book", "generation": generation,
            }
        booking_stage = "maintenance-reminder" if during_reminders else "book"
        await turn(booking_stage, "Please book my tire rotation")
        assert (await stage(browser, booking_stage))["records"]["appointments"] == []
        await turn(booking_stage, "Yes, please.")
        booked = await stage(browser, booking_stage)
        appointed = booked["records"]["appointments"][0]
        target = booked["records"]["journey_appointment_id"]
        assert appointed["id"] == target and appointed["service_type"].casefold() == "tire rotation"
        assert datetime.fromisoformat(appointed["scheduled_start"]) == original
        assert booked["session"]["walkthrough"]["progress"]["book"] == "completed"
        assert booked["session"]["walkthrough"]["stage"] == booking_stage

        if during_reminders:
            assert await stage(browser, "maintenance-reminder", "/advance", json={"generation": generation}) == {
                "stage": "reschedule", "generation": generation,
            }
        else:
            assert (await stage(browser, "reschedule", "/start"))["generation"] == generation
        assert (await stage(browser, "reschedule"))["records"]["appointments"] == [appointed]
        inputs["Move my tire rotation"] = (propose_reschedule, {
            "appointment_id": target, "scheduled_start": moved.isoformat(),
        })
        await turn("reschedule", "Move my tire rotation")
        before = await stage(browser, "reschedule")
        assert before["records"]["appointments"] == [appointed]
        assert before["records"]["proposal"]["kind"] == "reschedule"
        assert before["session"]["walkthrough"]["progress"]["reschedule"] == "started"
        await turn("reschedule", "Yes, please.")
        rescheduled = await stage(browser, "reschedule")
        updated = rescheduled["records"]["appointments"][0]
        assert updated["id"] == target
        assert datetime.fromisoformat(updated["scheduled_start"]) == moved
        assert datetime.fromisoformat(rescheduled["records"]["original_start"]) == original
        assert rescheduled["session"]["walkthrough"]["progress"]["reschedule"] == "completed"

        assert (await stage(browser, "appointment-reminder", "/start"))["generation"] == generation
        await queue_outreach(sessions, settings, generation)
        assert (await stage(browser, "appointment-reminder"))["session"]["walkthrough"]["progress"]["appointment-reminder"] == "started"
        await deliver(sessions, settings)
        reminded = await stage(browser, "appointment-reminder")
        assert reminded["session"]["walkthrough"]["progress"]["appointment-reminder"] == "completed"
        assert reminded["records"]["appointments"] == [updated]
        async with sessions() as session:
            reminder = await session.scalar(select(Outreach).where(
                Outreach.tenant_id == run.tenant_id, Outreach.kind == "appointment",
            ))
            assert reminder.appointment_id == UUID(target) and reminder.appointment_start == moved
            assert reminder.simulation_immediate
        history = (await browser.get(f"{SCENARIO}appointment-reminder/{generation}/messages" + WALKTHROUGH)).json()
        reminder_sms = next(item for item in history["items"] if item["outreach_kind"] == "appointment")
        local = moved.astimezone(ZoneInfo(dealer.timezone))
        assert local.strftime("%a, %b %d at %I:%M %p %Z") in reminder_sms["body"]
        assert reminder_sms["status"] == "delivered"

        cancel_stage = "appointment-reminder" if during_reminders else "cancel"
        if not during_reminders:
            assert await stage(browser, "appointment-reminder", "/advance", json={"generation": generation}) == {
                "stage": "cancel", "generation": generation,
            }
        if during_reminders:
            path = f"{SCENARIO}{cancel_stage}/{generation}/messages" + WALKTHROUGH
            for body, expected in (("Cancel", "control"), ("I need to cancel the appointment", "suppressed"),
                                   ("START", "control")):
                control = await browser.post(path, json={"body": body, "request_id": str(uuid4())})
                assert control.status_code == 201 and control.json()["processing"] == expected
                phone = (await browser.get(path)).json()
                assert phone["sms_suppressed"] is (body != "START")
                assert phone["advisor_pending"] is False
                assert any(item["body"] == body and item["status"] == "received" for item in phone["items"])
                async with sessions() as session:
                    inbound_id = UUID(control.json()["message_id"])
                    assert await session.get(AgentExecution, inbound_id) is None
                    if body == "Cancel":
                        consent = await session.scalar(select(SMSConsent).where(SMSConsent.tenant_id == run.tenant_id))
                        assert consent.last_opt_out_at == (await session.get_one(Message, inbound_id)).created_at
                assert (await stage(browser, cancel_stage))["records"]["appointments"] == [updated]
        inputs["Cancel my tire rotation"] = (propose_cancellation, {"appointment_id": target})
        await turn(cancel_stage, "Cancel my tire rotation")
        proposed_cancel = await stage(browser, cancel_stage)
        assert proposed_cancel["records"]["appointments"] == [updated]
        assert proposed_cancel["session"]["walkthrough"]["progress"].get("cancel") != "completed"
        await turn(cancel_stage, "Yes, please.")
        cancelled = await stage(browser, cancel_stage)
        assert cancelled["session"]["walkthrough"]["stage"] == cancel_stage
        assert cancelled["records"]["appointments"] == [updated | {"status": "cancelled"}]
        assert cancelled["session"]["walkthrough"]["progress"] == dict.fromkeys(APPOINTMENT_STAGES, "completed")
        catalog = (await browser.get("/guided/catalog")).json()["session"]
        assert catalog["walkthrough"]["progress"] == dict.fromkeys(APPOINTMENT_STAGES, "completed")
        assert not set(APPOINTMENT_STAGES).intersection(catalog["progress"])
        if during_reminders:
            next_stage = await stage(browser, "appointment-reminder", "/advance", json={"generation": generation})
            assert next_stage["stage"] == "sold-vehicle" and next_stage["generation"] != generation
            assert (await stage(browser, "cancel"))["records"]["appointments"] == cancelled["records"]["appointments"]
        await browser.delete("/guided/session")


async def test_journey_skip_standalone_and_reset_keep_boundaries(guided, monkeypatch):
    settings, sessions, client = guided
    monkeypatch.setattr(execution, "run_advisor", AsyncMock(return_value=ModelReply("Thanks!", 1, 1)))
    async with client() as browser, client() as visitor:
        await visit(browser)
        await visit(visitor)
        generation = (await stage(browser, "maintenance-reminder", "/start"))["generation"]
        other = (await stage(visitor, "maintenance-reminder", "/start"))["generation"]
        old_path = f"{SCENARIO}book/{generation}/messages" + WALKTHROUGH
        assert (await visitor.get(old_path)).status_code == 409
        skipped = await stage(browser, "maintenance-reminder", "/skip", json={"generation": generation})
        assert skipped["walkthrough"]["progress"]["maintenance-reminder"] == "skipped"
        assert (await stage(browser, "reschedule", "/start"))["generation"] == generation
        blocked = await stage(browser, "reschedule")
        assert blocked["records"]["journey_unavailable"]
        assert blocked["session"]["walkthrough"]["progress"]["reschedule"] == "started"
        standalone = await begin(browser, "reschedule")
        separate = (await view(browser, "reschedule"))["appointments"][0]
        assert separate["service_type"] == "Oil change" and standalone != generation
        unrelated = await begin(browser, "web-feedback")
        await stage(browser, "book", "/start")
        assert (await browser.post(old_path, json={"body": "Hello", "request_id": str(uuid4())})).status_code == 201
        async with sessions.begin() as session:
            run = await session.get_one(DemoRun, UUID(generation))
            dealer = await session.get_one(Tenant, run.tenant_id)
            now = await session.scalar(select(func.clock_timestamp()))
            service = AppointmentService(MockDMSAdapter(session, run.tenant_id))
            booking = await service.book(run.customer_id, uuid5(run.id, "ford"), future_slot(dealer, now).start, "Alignment")
            await service.cancel(booking.id)
        early = await stage(browser, "reschedule")
        assert early["records"]["journey_unavailable"] and early["records"]["appointments"][0]["id"] == str(booking.id)
        assert early["session"]["walkthrough"]["progress"]["cancel"] == "completed"
        old_workspace = await stage(browser, "book", "/workspace", json={"generation": generation})
        assert old_workspace["destination"] == "/appointments"
        reset = await stage(browser, "reschedule", "/reset", json={"generation": generation})
        replacement = reset["generation"]
        assert replacement != generation and reset["stage"] == "maintenance-reminder"
        assert (await browser.get("/staff/me", headers=STAFF)).status_code == 401
        assert (await browser.get(old_path)).status_code == 409
        assert (await browser.post(old_path, json={"body": "Old generation", "request_id": str(uuid4())})).status_code == 409
        assert (await stage(browser, "maintenance-reminder"))["records"]["appointments"] == []
        assert (await view(browser, "reschedule"))["appointments"] == [separate]
        assert (await browser.get(SCENARIO + "web-feedback")).json()["generation"] == unrelated
        assert (await stage(visitor, "maintenance-reminder"))["generation"] == other
        assert not await execution.process_next(sessions, settings)
        async with sessions.begin() as session:
            account = await session.get_one(DemoVisit, run.visit_id)
            assert account.turns == 1 and account.resets == 1
            account.turns = settings.demo_turn_limit
            account.resets = settings.demo_reset_limit
            retired = await session.get_one(DemoRun, run.id)
            retired.retired_at = await session.scalar(select(func.now())) - timedelta(hours=settings.demo_retention_hours + 1)
        new_path = f"{SCENARIO}maintenance-reminder/{replacement}/messages" + WALKTHROUGH
        assert (await browser.post(new_path, json={"body": "Limit", "request_id": str(uuid4())})).status_code == 429
        exhausted = await browser.post(SCENARIO + "maintenance-reminder/reset" + WALKTHROUGH,
                                       json={"generation": replacement})
        assert exhausted.status_code == 429
        async with sessions.begin() as session:
            assert (await cleanup(session, settings, 100))[0] == 1
            assert await session.get(DemoAppointmentJourney, run.tenant_id) is None
            assert await session.get(DemoRun, UUID(replacement)) is not None
            assert await session.get(DemoRun, UUID(other)) is not None
        await browser.delete("/guided/session")
        await visitor.delete("/guided/session")


async def test_journey_suppresses_stale_queued_reminder(guided):
    settings, sessions, client = guided
    async with client() as browser:
        await visit(browser)
        generation = (await stage(browser, "maintenance-reminder", "/start"))["generation"]
        await drain_outreach(sessions, settings, generation)
        async with sessions.begin() as session:
            run = await session.get_one(DemoRun, UUID(generation))
            now = await session.scalar(select(func.clock_timestamp()))
            dealer = await session.get_one(Tenant, run.tenant_id)
            service = AppointmentService(MockDMSAdapter(session, run.tenant_id))
            appointment = await service.book(run.customer_id, uuid5(run.id, "ford"), future_slot(dealer, now).start, "Tire rotation")
            await discover(session, settings, now)
            assert await session.scalar(select(Outreach.id).where(
                Outreach.tenant_id == run.tenant_id, Outreach.kind == "appointment",
            )) is None
        await stage(browser, "appointment-reminder", "/start")
        await queue_outreach(sessions, settings, generation)
        async with sessions.begin() as session:
            service = AppointmentService(MockDMSAdapter(session, run.tenant_id))
            moved = future_slot(dealer, now + timedelta(days=3)).start
            await service.reschedule(appointment.id, moved)
        await deliver(sessions, settings)
        pending = await stage(browser, "appointment-reminder")
        assert pending["session"]["walkthrough"]["progress"]["appointment-reminder"] == "started"
        await drain_outreach(sessions, settings, generation)
        assert (await stage(browser, "appointment-reminder"))["session"]["walkthrough"]["progress"]["appointment-reminder"] == "completed"
        async with sessions() as session:
            reminders = (await session.scalars(select(Outreach).where(
                Outreach.tenant_id == run.tenant_id, Outreach.kind == "appointment",
            ).order_by(Outreach.created_at))).all()
            assert len(reminders) == 2 and all(item.appointment_id == appointment.id for item in reminders)
            assert reminders[0].state == "cancelled" and reminders[0].reason == "appointment_changed"
            assert reminders[1].state == "queued" and reminders[1].appointment_start == moved
        await browser.delete("/guided/session")


@pytest.mark.parametrize("question", [
    "Do you guys have loaners?", "Can I get a loaner car?", "Do you offer loaner vehicles?",
    "Could I get a loaner when I drop my car off?",
])
async def test_general_consultation_commits_before_ack_and_delivers_staff_followup(guided, monkeypatch, question):
    settings, sessions, client = guided
    approved = "We offer loaners subject to availability."

    async def advisor(_, context, model_input):
        if context.staff_fact:
            return ModelReply(context.staff_fact, 1, 1, staff_answer_verified=True)
        assert json.loads(model_input)["current_inbound_sms"] == question
        result = await invoke(ask_dealership_staff, context, question="Does the dealership offer loaner vehicles?")
        assert result["status"] == "consultation_prepared"
        text = "I’ll check with the service team and get back to you."
        return ModelReply(text, 1, 1, AdvisorOutput(sms=text, staff_commitment="new_request"))

    monkeypatch.setattr(execution, "run_advisor", advisor)
    async with client() as browser:
        await visit(browser)
        generation = await begin(browser, "consultation")
        inbound = await send(browser, "consultation", generation, question)
        assert inbound.status_code == 201
        assert await execution.process_next(sessions, settings)
        active = await view(browser, "consultation")
        consult, = active["consultations"]
        assert consult["status"] == "open" and consult["public_fact"] is None
        message_path = f"{SCENARIO}consultation/{generation}/messages"
        before_delivery = (await browser.get(message_path)).json()
        assert before_delivery["advisor_pending"] and any(
            item["direction"] == "outbound" and item["body"] is None for item in before_delivery["items"]
        )
        async with sessions() as session:
            attempt = await session.get_one(AgentExecution, UUID(inbound.json()["message_id"]))
            assert attempt.advisor_attempts[-1]["reply_source"] == "consultation_acknowledgment"
            assert attempt.advisor_attempts[-1]["consultation_ids"] == [consult["id"]]
        await deliver(sessions, settings)
        response = await browser.post(SCENARIO + "consultation/workspace", json={"generation": generation})
        assert response.json()["destination"] == f"/inbox/{active['conversation_id']}?answer={consult['id']}"
        answer = await browser.put(f"/staff/conversations/{active['conversation_id']}/consultations/{consult['id']}/answer",
                                   headers=STAFF, json={"public_fact": approved})
        assert answer.is_success and answer.json()["status"] == "answered"
        assert (await browser.get(message_path)).json()["advisor_pending"]
        assert await execution.process_next(sessions, settings)
        await view(browser, "consultation")
        await deliver(sessions, settings)
        final = await view(browser, "consultation", "completed")
        assert final["consultations"] == [consult | {
            "public_fact": approved, "status": "resolved", "followup_status": "delivered",
        }]
        assert not (await browser.get(message_path)).json()["advisor_pending"]
        await browser.delete("/guided/session")


async def test_typing_projection_hides_terminal_and_suppressed_work(guided):
    _, sessions, client = guided
    async with client() as browser:
        await visit(browser)
        generation = await begin(browser, "book")
        path = f"{SCENARIO}book/{generation}/messages"
        receipt = await send(browser, "book", generation, "A message that fails terminally")
        assert receipt.is_success and (await browser.get(path)).json()["advisor_pending"]
        async with sessions.begin() as session:
            execution_row = await session.get_one(AgentExecution, UUID(receipt.json()["message_id"]))
            execution_row.status = "failed"
            execution_row.error_code = "invalid_reply"
        assert not (await browser.get(path)).json()["advisor_pending"]
        another = await send(browser, "book", generation, "A message before opting out")
        assert another.is_success and (await browser.get(path)).json()["advisor_pending"]
        async with sessions.begin() as session:
            run = await session.get_one(DemoRun, UUID(generation))
            customer = await session.get_one(Customer, run.customer_id)
            session.add(SMSConsent(tenant_id=run.tenant_id, channel="simulation",
                                   sender=customer.phone_number, recipient=SIMULATED_RECIPIENT,
                                   suppressed=True, last_opt_out_at=func.clock_timestamp()))
        assert not (await browser.get(path)).json()["advisor_pending"]
        assert (await browser.get(path)).json()["sms_suppressed"]
        await browser.delete("/guided/session")
