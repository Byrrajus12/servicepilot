from asyncio import timeout
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic, time
from typing import Literal

from asyncpg import InterfaceError, PostgresError
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from servicepilot.appointments.routes import appointment_error, router
from servicepilot.appointments.service import AppointmentError
from servicepilot.config import Settings
from servicepilot.conversations.routes import router as sms_simulation_router
from servicepilot.db.session import build_engine, build_session_factory
from servicepilot.guided.routes import router as guided_router
from servicepilot.lifecycle.feedback import router as feedback_router
from servicepilot.sms.routes import router as twilio_router
from servicepilot.staff.hub import router as hub_router
from servicepilot.staff.demo import router as staff_demo_router
from servicepilot.staff.routes import router as staff_router


class HealthStatus(BaseModel):
    status: Literal["ok", "unavailable"]


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if settings is None:
            app.state.settings = Settings()
        engine = build_engine(app.state.settings)
        app.state.engine = engine
        app.state.session_factory = build_session_factory(engine)
        try:
            yield
        finally:
            await engine.dispose()

    app = FastAPI(title="ServicePilot", lifespan=lifespan)
    if settings is not None:
        app.state.settings = settings
    app.state.request_window = (0, {})
    app.include_router(router)
    app.include_router(feedback_router)
    app.include_router(sms_simulation_router)
    app.include_router(twilio_router)
    app.include_router(staff_router)
    app.include_router(hub_router)
    app.include_router(staff_demo_router)
    app.include_router(guided_router)

    @app.middleware("http")
    async def prevent_staff_caching(request: Request, call_next):
        path = request.url.path
        public_demo = request.app.state.settings.public_demo
        if public_demo and not (
            path in ("/health", "/ready", "/feedback")
            or path.startswith("/guided/")
            or (path.startswith("/staff/") and not path.startswith("/staff/demo/")
                and path not in ("/staff/sessions", "/staff/browser-session"))
        ):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        if public_demo and path.startswith(("/guided/", "/staff/", "/feedback")):
            minute = int(monotonic() // 60)
            epoch, counts = request.app.state.request_window
            if minute != epoch:
                counts = {}
                request.app.state.request_window = minute, counts
            address = request.client.host if request.client else "unknown"
            start = path == "/guided/session" and request.method == "POST"
            key = address, start
            if (len(counts) >= 10000 and key not in counts) or counts.get(key, 0) >= (8 if start else 180):
                return JSONResponse({"detail": "Too many requests. Try again in a minute."}, status_code=429,
                                    headers={"Cache-Control": "no-store", "Retry-After": "60"})
            counts[key] = counts.get(key, 0) + 1
        response = await call_next(request)
        if path.startswith(("/staff/", "/guided/")):
            response.headers["Cache-Control"] = "no-store"
        if path == "/feedback":
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
        return response
    app.add_exception_handler(AppointmentError, appointment_error)

    @app.get("/health")
    async def health() -> HealthStatus:
        return HealthStatus(status="ok")

    @app.get("/ready", responses={503: {"model": HealthStatus}})
    async def ready(request: Request, response: Response) -> HealthStatus:
        try:
            async with timeout(5), request.app.state.engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
                settings = request.app.state.settings
                if settings.public_demo:
                    await connection.execute(text("SELECT 1 FROM demo_visits LIMIT 1"))
                    if settings.worker_heartbeat_file and time() - Path(settings.worker_heartbeat_file).stat().st_mtime >= 180:
                        raise OSError("Worker heartbeat is stale")
        except (SQLAlchemyError, PostgresError, InterfaceError, OSError, TimeoutError):
            response.status_code = 503
            return HealthStatus(status="unavailable")

        return HealthStatus(status="ok")

    return app


app = create_app()
