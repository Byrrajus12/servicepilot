from datetime import datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from servicepilot.guided.models import DemoRun
from servicepilot.guided.session import expired, find_visit, require_origin
from servicepilot.lifecycle.models import LifecycleEvent, ServiceVisit, Survey
from servicepilot.lifecycle.schemas import FeedbackForm, FeedbackResult
from servicepilot.tenancy.models import Tenant

router = APIRouter(prefix="/feedback")


RATING_MIN = 1
RATING_MAX = 5
COMMENT_LIMIT = 2000


class SurveyAnswers(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overall: Annotated[int, Field(strict=True, ge=RATING_MIN, le=RATING_MAX)] | None = Field(
        default=None, description="Explicit score for the overall service experience.",
    )
    staff: Annotated[int, Field(strict=True, ge=RATING_MIN, le=RATING_MAX)] | None = Field(
        default=None, description="Explicit staff score only. Staff praise or criticism belongs in comments.",
    )
    recommend: StrictBool | None = Field(
        default=None, description="Explicit answer about recommending the dealership. Omit if unanswered.",
    )
    comments: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=COMMENT_LIMIT)] | None = Field(
        default=None, description="Feedback in the customer's own words, including both praise and complaints.",
    )

    @field_validator("comments")
    @classmethod
    def valid_comments(cls, value: str | None) -> str | None:
        if value is not None and "\x00" in value:
            raise ValueError("Invalid comment")
        return value


QUESTION_TEXT = {
    "overall": ("rating", "How was your overall service experience?", True),
    "staff": ("rating", "How was your experience with our staff?", False),
    "recommend": ("boolean", "Would you recommend this dealership?", False),
    "comments": ("text", "Is there anything else you’d like us to know?", False),
}
DEFINITIONS = {
    1: [{"key": key, "kind": kind, "label": label, "required": required, **(
        {"min": RATING_MIN, "max": RATING_MAX} if kind == "rating" else {"max_length": COMMENT_LIMIT} if kind == "text" else {}
    )} for key, (kind, label, required) in QUESTION_TEXT.items()],
}


def survey_view(survey: Survey, visit: ServiceVisit) -> dict:
    return {
        "id": str(survey.id), "service_type": visit.service_type,
        "completed_at": visit.completed_at.isoformat(), "expires_at": survey.expires_at.isoformat(),
        "submitted": survey.submitted_at is not None, "questions": DEFINITIONS[survey.version],
    }


def issue_link(survey: Survey, origin: str) -> str:
    token = token_urlsafe(32)
    survey.token_digest = sha256(token.encode()).hexdigest()
    return f"{origin}/feedback#{token}"


async def create_survey(session: AsyncSession, visit: ServiceVisit) -> Survey:
    survey = Survey(
        tenant_id=visit.tenant_id, customer_id=visit.customer_id, visit_id=visit.id,
        expires_at=visit.completed_at + timedelta(days=30),
    )
    session.add(survey)
    await session.flush()
    return survey


def answer_patch(survey: Survey, patch: SurveyAnswers) -> dict:
    answers = survey.draft | patch.model_dump(exclude_unset=True)
    return {key: value for key, value in answers.items() if value is not None}


async def submit(
    session: AsyncSession, survey: Survey, answers: dict, method: str, now: datetime,
    *, conversation_id: UUID | None = None, message_id: UUID | None = None,
) -> str:
    # Callers hold the survey row lock. The first final submission wins.
    if survey.submitted_at is not None:
        return "already_submitted"
    if survey.expires_at <= now:
        return "expired"
    if any(question["required"] and answers.get(question["key"]) is None for question in DEFINITIONS[survey.version]):
        return "missing_required"
    survey.answers = SurveyAnswers.model_validate(answers).model_dump(exclude_none=True)
    survey.submitted_at = now
    survey.method = method
    survey.draft = {}
    session.add(LifecycleEvent(
        tenant_id=survey.tenant_id, customer_id=survey.customer_id, conversation_id=conversation_id,
        message_id=message_id, kind="survey_submitted", subject_id=survey.id, details={"method": method},
    ))
    return "submitted"


def token_digest(authorization: str | None) -> str:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or len(token) != 43 or not token.isascii() or not all(
        char.isalnum() or char in "-_" for char in token
    ):
        raise HTTPException(404, "This survey link is invalid.")
    return sha256(token.encode()).hexdigest()


async def public_survey(session: AsyncSession, authorization: str | None, *, lock: bool = False,
                        request: Request | None = None) -> Survey:
    query = select(Survey).where(Survey.token_digest == token_digest(authorization))
    survey = await session.scalar(query)
    if survey is None:
        raise HTTPException(404, "This survey link is invalid.")
    run = await session.scalar(select(DemoRun).where(DemoRun.tenant_id == survey.tenant_id))
    if run is None and request is not None and request.app.state.settings.public_demo:
        raise HTTPException(404, "This survey link is invalid.")
    if run is not None:
        if request is None or not request.app.state.settings.enable_guided_demo:
            raise HTTPException(404, "This survey link is invalid.")
        if lock:
            require_origin(request)
        visit = await find_visit(session, request, lock=lock)
        if visit is None or run.visit_id != visit.id:
            raise HTTPException(404, "This survey link is invalid.")
        await session.refresh(run)
        if run.retired_at is not None:
            raise HTTPException(404, "This survey link is invalid.")
        now = await session.scalar(select(func.clock_timestamp()))
        if expired(visit, now):
            raise HTTPException(410, "This demo session has expired.")
    if lock:
        survey = await session.scalar(query.with_for_update().execution_options(populate_existing=True))
        if survey is None:
            raise HTTPException(404, "This survey link is invalid.")
    return survey


@router.get("", response_model=FeedbackForm, response_model_exclude_none=True)
async def form(request: Request, authorization: Annotated[str | None, Header()] = None) -> dict:
    async with request.app.state.session_factory() as session:
        survey = await public_survey(session, authorization, request=request)
        now = await session.scalar(select(func.clock_timestamp()))
        if survey.submitted_at is None and survey.expires_at <= now:
            raise HTTPException(410, "This survey link has expired.")
        dealer = await session.get_one(Tenant, survey.tenant_id)
        visit = await session.get_one(ServiceVisit, survey.visit_id)
        view = survey_view(survey, visit)
        return {key: view[key] for key in ("service_type", "completed_at", "submitted", "questions")} | {
            "dealership": dealer.name,
            "completed_on": visit.completed_at.astimezone(ZoneInfo(dealer.timezone)).date().isoformat(),
            "draft": survey.draft if survey.submitted_at is None else {},
        }


@router.post("", response_model=FeedbackResult)
async def submit_form(
    request: Request, patch: SurveyAnswers, authorization: Annotated[str | None, Header()] = None,
) -> dict:
    async with request.app.state.session_factory.begin() as session:
        survey = await public_survey(session, authorization, lock=True, request=request)
        now = await session.scalar(select(func.clock_timestamp()))
        outcome = await submit(session, survey, answer_patch(survey, patch), "web", now)
        if outcome == "expired":
            raise HTTPException(410, "This survey link has expired.")
        if outcome == "missing_required":
            raise HTTPException(422, "Please rate your overall service experience.")
        return {"submitted": True, "already_submitted": outcome == "already_submitted"}
