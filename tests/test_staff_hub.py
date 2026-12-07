from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select

from servicepilot.config import Settings
from servicepilot.db.models import Appointment, Customer, Employee, EmployeeSession, Message, Tenant, Vehicle
from servicepilot.main import create_app
from servicepilot.seed import DEALERSHIPS, seed_database
from servicepilot.sms.delivery import deliver_next
from servicepilot.sms.transport import SimulationTransport
from servicepilot.staff.auth import digest_token, hash_password
from test_conversations import FOREIGN_HEADERS, UNKNOWN_PHONE, simulate, sms_api, sms_data
from test_staff import PASSWORD, staff

ORIGIN = "http://localhost:5173"
BROWSER = {"Origin": ORIGIN}
HUB = "/staff/hub"
DEMO = "/staff/demo/customers"


@pytest.mark.parametrize("origin", ["http://dealership.example", "https://dealership.example/path", "https://user@localhost"])
def test_browser_session_origin_must_be_exact_and_secure(origin):
    with pytest.raises(ValidationError, match="STAFF_BROWSER_ORIGIN"):
        Settings(database_url="postgresql+asyncpg://localhost/test", staff_browser_origin=origin)


async def test_cross_origin_browser_login_rejected_before_authentication():
    settings = Settings(_env_file=None, database_url="postgresql+asyncpg://localhost/test", staff_browser_origin=ORIGIN)
    app = create_app(settings)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as api:
        for headers in ({}, {"Origin": "http://localhost:5174"}):
            response = await api.post("/staff/browser-session", headers=headers, json={
                "dealership": "example", "username": "advisor", "password": PASSWORD,
            })
            assert response.status_code == 403
            assert response.headers["cache-control"] == "no-store"


async def test_cookie_login_restore_expiry_revocation_and_origin(sms_api, sms_data, staff):
    sessions, tenant, *_ = sms_data
    app = sms_api._transport.app
    app.state.settings.staff_browser_origin = "https://hub.example"
    origin = {"Origin": "https://hub.example"}
    body = {"dealership": tenant.slug, "username": "advisor", "password": PASSWORD}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin["Origin"]) as browser:
        login = await browser.post("/staff/browser-session", headers=origin, json=body)
        assert login.status_code == 204 and login.content == b""
        cookie = login.headers["set-cookie"].lower()
        assert "__host-servicepilot_staff=" in cookie
        assert all(flag in cookie for flag in ("httponly", "secure", "samesite=strict", "path=/"))
        view = await browser.get("/staff/me")
        assert view.json()["id"] == str(staff["advisor"][1].id)
        assert "password_hash" not in view.text
        identity = {"X-ServicePilot-Employee": view.json()["id"]}
        workspace = await browser.get(HUB + "/workspace", headers=identity)
        assert workspace.status_code == 200, workspace.text
        assert workspace.json()["id"] == str(tenant.id)
        inbox = await browser.get(HUB + "/inbox", headers=identity, params={"filter": "all", "offset": 0})
        assert inbox.status_code == 200, inbox.text
        assert inbox.json() == {"items": [], "next_offset": None}
        assert (await browser.get(HUB + "/workspace", headers={"X-ServicePilot-Employee": str(uuid4())})).status_code == 401
        assert (await browser.delete("/staff/sessions/current")).status_code == 403
        assert (await browser.delete("/staff/sessions/current", headers=BROWSER)).status_code == 403
        token = browser.cookies.get("__Host-servicepilot_staff")
        assert (await browser.delete("/staff/sessions/current", headers=origin)).status_code == 204
        assert (await browser.get("/staff/me", headers={"Authorization": f"Bearer {token}"})).status_code == 401

        assert (await browser.post("/staff/browser-session", headers=origin, json=body)).status_code == 204
        token = browser.cookies.get("__Host-servicepilot_staff")
        async with sessions.begin() as session:
            row = await session.scalar(select(EmployeeSession).where(EmployeeSession.token_digest == digest_token(token)))
            row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        assert (await browser.get("/staff/me")).status_code == 401


async def test_staff_hub_scopes_search_pages_timeline_and_appointments(sms_api, sms_data, staff):
    sessions, local, _, customer, foreign_customer = sms_data
    advisor, _ = staff["advisor"]
    foreign, _ = staff["foreign"]
    receipt = await simulate(sms_api, body="Can you look up my brake service?")
    conversation = receipt["conversation_id"]
    second = await simulate(sms_api, body="Second inbound message")
    note = await sms_api.post(f"/staff/conversations/{conversation}/notes", headers=advisor, json={"body": "Private staff note"})
    assert note.status_code == 201
    await simulate(sms_api, headers=FOREIGN_HEADERS, body="Foreign customer inquiry")
    inbox = await sms_api.get(HUB + "/inbox", headers=advisor, params={"q": "Local Customer"})
    assert inbox.status_code == 200, inbox.text
    assert inbox.json()["items"][0]["preview"] == "Second inbound message"
    assert (await sms_api.get(HUB + "/inbox", headers=advisor, params={"q": "Foreign Customer"})).json()["items"] == []
    assert (await sms_api.get(HUB + "/customers/" + str(foreign_customer.id), headers=advisor)).status_code == 404

    path = f"{HUB}/conversations/{conversation}/timeline"
    head = await sms_api.get(path, headers=advisor, params={"limit": 1})
    assert head.status_code == 200, head.text
    assert head.json()["items"][0]["kind"] == "note"
    older = await sms_api.get(path, headers=advisor, params=head.json()["before"])
    assert {item["id"] for item in older.json()["items"]} == {receipt["message_id"], second["message_id"]}
    assert (await sms_api.get(path, headers=foreign)).status_code == 404
    assert (await sms_api.get(path, headers=advisor, params={"before_id": str(uuid4())})).status_code == 422

    async with sessions() as session:
        stored = await session.scalar(select(Appointment).where(Appointment.tenant_id == local.id))
    response = await sms_api.get(HUB + "/appointments", headers=advisor, params={"customer_id": str(customer.id)})
    assert response.status_code == 200, response.text
    row, = response.json()["items"]
    assert row["id"] == str(stored.id) and row["conversation_id"] == conversation
    assert row["vehicle"]["model"] == "Escape" and row["customer"]["name"] == "Local Customer"
    assert (await sms_api.get(HUB + "/appointments", headers=foreign, params={"customer_id": str(customer.id)})).json()["items"] == []
    assert (await sms_api.get(HUB + "/overview", headers=advisor)).json()["ai"] == 1
    assert (await sms_api.get(HUB + "/advisor-activity", headers=advisor)).json()["items"] == []
    assert (await sms_api.get(HUB + "/consultations", headers=advisor)).json()["items"] == []

    unknown = await simulate(sms_api, phone=UNKNOWN_PHONE, body="Unknown customer inquiry")
    path = HUB + "/inbox"
    first_page = await sms_api.get(path, headers=advisor, params={"limit": 1})
    assert first_page.status_code == 200, first_page.text
    first = first_page.json()
    assert first["next_offset"] == 1
    next_page = await sms_api.get(path, headers=advisor, params={"limit": 1, "offset": first["next_offset"]})
    assert next_page.status_code == 200, next_page.text
    last = next_page.json()
    assert last["next_offset"] is None
    rows = first["items"] + last["items"]
    assert [(row["id"], row["customer_name"]) for row in rows] == [
        (unknown["conversation_id"], None), (conversation, "Local Customer"),
    ]


async def test_manager_only_service_settings_and_stale_revision(sms_api, staff):
    manager, _ = staff["manager"]
    advisor, _ = staff["advisor"]
    path = "/staff/service-settings"
    assert (await sms_api.get(path, headers=advisor)).status_code == 403
    initial = (await sms_api.get(path, headers=manager)).json()
    revision = initial.pop("revision")
    assert initial["policies"] == {}
    body = initial | {"policies": {"arrival": "Check in at the service desk."}}
    assert (await sms_api.put(path, headers=manager | {"If-Match": revision}, json=body)).status_code == 200
    assert (await sms_api.put(path, headers=manager | {"If-Match": revision}, json=initial)).status_code == 409
    assert (await sms_api.get(path, headers=manager)).json()["policies"] == body["policies"]


async def test_browser_demo_uses_real_ingest_and_delivery_with_private_notes_excluded(database_settings, committed_tenants):
    sessions, cleanup = committed_tenants
    async with sessions.begin() as session:
        await seed_database(session)
        tenants = list(await session.scalars(select(Tenant).where(Tenant.slug.in_([slug for slug, _, _ in DEALERSHIPS]))))
        cleanup.extend(tenant.id for tenant in tenants)
        local = next(tenant for tenant in tenants if tenant.slug == "cedar-ridge-motors")
        foreign = next(tenant for tenant in tenants if tenant.id != local.id)
        for tenant in tenants:
            session.add(Employee(tenant_id=tenant.id, username="demo-advisor", display_name="Demo Advisor",
                                 role="advisor", password_hash=hash_password(PASSWORD)))
        ordinary = await session.scalar(select(Customer).where(Customer.tenant_id == local.id).limit(1))
        other = Customer(id=uuid4(), tenant_id=local.id, name="Real customer", phone_number="+14255550199")
        session.add(other)
        await session.flush()
        session.add(Vehicle(tenant_id=local.id, customer_id=other.id, vin="1" * 17, make="Ford", model="Escape", model_year=2021))

    settings = database_settings.model_copy(update={"staff_browser_origin": ORIGIN, "enable_sms_simulation": True})
    app = create_app()
    app.state.settings, app.state.session_factory = settings, sessions
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as api:
        credentials = {"dealership": local.slug, "username": "demo-advisor", "password": PASSWORD}
        assert (await api.get(DEMO)).status_code == 401
        assert (await api.post("/staff/browser-session", headers=BROWSER, json=credentials)).status_code == 204
        assert (await api.get(DEMO)).status_code == 404
        settings.enable_staff_sms_demo = True
        provision = await api.post(DEMO, headers=BROWSER)
        assert provision.status_code == 201, provision.text
        identity = provision.json()["id"]
        assert [row["id"] for row in (await api.get(DEMO)).json()["items"]] == [identity]
        path = f"{DEMO}/{identity}/messages"
        for rejected in (ordinary, other):
            assert (await api.get(f"{DEMO}/{rejected.id}/messages")).status_code == 404
        assert (await api.post(path, headers=BROWSER, json={
            "request_id": str(uuid4()), "body": "Hello", "sender_phone": ordinary.phone_number,
        })).status_code == 422
        payload = {"body": "May I get help with my car?", "request_id": str(uuid4())}
        first = await api.post(path, headers=BROWSER, json=payload)
        assert first.status_code == 201, first.text
        receipt = first.json()
        duplicate = await api.post(path, headers=BROWSER, json=payload)
        assert duplicate.json()["message_id"] == receipt["message_id"]
        assert (await api.post(path, headers=BROWSER, json=payload | {"body": "Different text"})).status_code == 409
        async with sessions() as session:
            message = await session.get_one(Message, UUID(receipt["message_id"]))
            assert message.tenant_id == local.id and message.provider == "simulation"
        thread = "/staff/conversations/" + receipt["conversation_id"]
        assert (await api.post(thread + "/notes", headers=BROWSER, json={"body": "Never show this private note"})).status_code == 201
        assert (await api.put(thread + "/ownership/human", headers=BROWSER, json={"expected_version": 0})).status_code == 200
        assert (await api.post(thread + "/replies", headers=BROWSER, json={
            "body": "We can help.", "request_id": str(uuid4()),
        })).status_code == 201
        before = await api.get(path)
        assert before.status_code == 200, before.text
        assert "Never show" not in before.text and "We can help." not in before.text
        assert before.json()["items"][0]["status"] == "pending"
        assert await deliver_next(sessions, settings, {"simulation": SimulationTransport()})
        after = (await api.get(path, params={"limit": 1})).json()
        assert after["items"][0]["body"] == "We can help." and after["items"][0]["status"] == "delivered"
        assert (await api.get(path, params=after["before"])).json()["items"][0]["body"] == payload["body"]
        assert (await api.put(thread + "/ownership/ai", headers=BROWSER, json={"expected_version": 1})).status_code == 200

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as other_browser:
            assert (await other_browser.post("/staff/browser-session", headers=BROWSER, json=credentials | {
                "dealership": foreign.slug,
            })).status_code == 204
            assert (await other_browser.get(path)).status_code == 404
