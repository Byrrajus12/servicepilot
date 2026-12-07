from datetime import timedelta

from sqlalchemy import func, select

from servicepilot.conversations.models import Message
from servicepilot.guided.models import DemoReferralOpening
from servicepilot.guided.session import credential_digest

REFERRAL_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,31}$"


def visitor_sms():
    return (
        Message.direction == "inbound",
        Message.provider == "simulation",
        Message.external_message_id.like("guided:%"),
        Message.external_message_id != "guided:initial-thread",
    )


async def record_opening(session, settings, token, referral):
    digest = credential_digest(token)
    identity = (digest, referral)
    if await session.get(DemoReferralOpening, identity):
        return
    # Give referral writes their own budget and lock, independent of visit allocation.
    await session.execute(select(func.pg_advisory_xact_lock(721340909)))
    if await session.get(DemoReferralOpening, identity):
        return
    now = await session.scalar(select(func.clock_timestamp()))
    recent, total = (await session.execute(select(
        func.count().filter(DemoReferralOpening.opened_at > now - timedelta(hours=1)),
        func.count(),
    ))).one()
    if recent < settings.demo_sessions_per_hour and total < settings.demo_retained_runs:
        session.add(DemoReferralOpening(browser_digest=digest, referral=referral, opened_at=now))
