from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from hashlib import sha256, scrypt
from hmac import compare_digest
from secrets import token_bytes, token_urlsafe
from typing import Annotated

from anyio import CapacityLimiter, to_thread
from fastapi import Depends, HTTPException, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import and_, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from servicepilot.guided.models import DemoRun
from servicepilot.guided.session import active_employee, cookie_name, take_write
from servicepilot.staff.models import Employee, EmployeeSession

SESSION_TTL = timedelta(hours=12)
password_jobs = CapacityLimiter(4)
bearer = HTTPBearer(auto_error=False)


def browser_cookie(origin: str) -> str:
    return "__Host-servicepilot_staff" if origin.startswith("https://") else "servicepilot_staff_local"


def require_browser_origin(request: Request) -> str:
    origin = request.app.state.settings.staff_browser_origin
    if origin is None or request.headers.get("origin") != origin:
        raise HTTPException(403, "Untrusted browser origin")
    return origin


def _derive(password: str, salt: bytes) -> bytes:
    return scrypt(password.encode(), salt=salt, n=2 ** 15, r=8, p=3, maxmem=64 * 1024 ** 2)


def hash_password(password: str) -> str:
    salt = token_bytes(16)
    return f"{salt.hex()}:{_derive(password, salt).hex()}"


def verify_password(password: str, encoded: str | None) -> bool:
    salt, digest = encoded.split(":") if encoded else ("0" * 32, "0" * 128)
    matches = compare_digest(_derive(password, bytes.fromhex(salt)), bytes.fromhex(digest))
    return matches and encoded is not None


def digest_token(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def unauthorized() -> HTTPException:
    return HTTPException(401, "Invalid employee credentials", headers={"WWW-Authenticate": "Bearer"})


async def new_session(session: AsyncSession, employee: Employee) -> tuple[str, datetime]:
    token = token_urlsafe(32)
    expires_at = datetime.now(UTC) + SESSION_TTL
    session.add(EmployeeSession(
        tenant_id=employee.tenant_id, employee_id=employee.id,
        token_digest=digest_token(token), expires_at=expires_at,
    ))
    return token, expires_at


async def employee_transaction(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(bearer)],
) -> AsyncIterator[tuple[AsyncSession, Employee, EmployeeSession]]:
    origin = request.app.state.settings.staff_browser_origin
    guided = request.headers.get("x-servicepilot-workspace") == "guided"
    if request.app.state.settings.public_demo and not guided:
        raise unauthorized()
    token = credentials.credentials if credentials else None
    if guided:
        token = request.cookies.get(cookie_name(request.app.state.settings, staff=True))
    elif token is None and origin:
        token = request.cookies.get(browser_cookie(origin))
    if token and (guided or credentials is None) and request.method not in ("GET", "HEAD", "OPTIONS"):
        require_browser_origin(request)
    if not token or len(token) > 128:
        raise unauthorized()
    async with request.app.state.session_factory.begin() as session:
        result = (await session.execute(
            select(Employee, EmployeeSession).join(EmployeeSession, and_(
                EmployeeSession.employee_id == Employee.id, EmployeeSession.tenant_id == Employee.tenant_id,
            )).where(
                EmployeeSession.token_digest == digest_token(token),
                EmployeeSession.revoked_at.is_(None), EmployeeSession.expires_at > datetime.now(UTC),
                Employee.disabled.is_(False),
                exists(select(DemoRun.id).where(DemoRun.tenant_id == Employee.tenant_id)) == guided,
            )
        )).one_or_none()
        if result is None:
            raise unauthorized()
        if guided:
            visit, now = await active_employee(session, request, result.Employee.tenant_id)
            request.state.demo_visit = visit
            if request.method not in ("GET", "HEAD"):
                take_write(visit, now)
        expected_employee = request.headers.get("x-servicepilot-employee")
        if credentials is None and expected_employee and expected_employee != str(result.Employee.id):
            raise unauthorized()
        yield session, result.Employee, result.EmployeeSession


EmployeeTransaction = Annotated[
    tuple[AsyncSession, Employee, EmployeeSession], Depends(employee_transaction, scope="function"),
]


async def password_matches(password: str, employee: Employee | None) -> bool:
    return await to_thread.run_sync(
        verify_password, password, employee.password_hash if employee is not None else None, limiter=password_jobs,
    )
