"""Purge bounded batches of expired or reset guided data during a maintenance window."""

import asyncio
import logging
from argparse import ArgumentParser
from datetime import timedelta

from sqlalchemy import delete, func, or_, select, tuple_

from servicepilot.config import Settings
from servicepilot.db import models
from servicepilot.db.session import build_engine, build_session_factory
from servicepilot.guided.models import DemoReferralOpening, DemoRun, DemoVisit

logger = logging.getLogger(__name__)


def cleanup_targets(now, settings):
    cutoff = now - timedelta(hours=settings.demo_retention_hours)
    finished = func.coalesce(DemoVisit.ended_at, DemoVisit.expires_at)
    targets = select(DemoRun.tenant_id).join(DemoVisit, DemoVisit.id == DemoRun.visit_id).where(
        (DemoRun.retired_at <= cutoff) | (finished <= cutoff),
    ).order_by(finished, DemoRun.id)
    visits = select(DemoVisit.id).where(
        finished <= cutoff, ~select(DemoRun.id).where(DemoRun.visit_id == DemoVisit.id).exists(),
    ).order_by(finished, DemoVisit.id)
    openings = select(DemoReferralOpening.browser_digest, DemoReferralOpening.referral).where(
        DemoReferralOpening.opened_at <= cutoff,
        ~select(DemoVisit.id).where(
            DemoVisit.credential == DemoReferralOpening.browser_digest, finished > cutoff,
        ).exists(),
    ).order_by(DemoReferralOpening.opened_at, DemoReferralOpening.browser_digest, DemoReferralOpening.referral)
    return targets, visits, openings


async def cleanup(session, settings, batch):
    now = await session.scalar(select(func.clock_timestamp()))
    targets, visits, openings = cleanup_targets(now, settings)
    tenants = list(await session.scalars(targets.limit(batch)))
    if tenants:
        # One statement per table also removes self-referencing notes together.
        for table in reversed(models.Tenant.metadata.sorted_tables):
            if "tenant_id" in table.c:
                await session.execute(delete(table).where(table.c.tenant_id.in_(tenants)))
        await session.execute(delete(models.Tenant).where(models.Tenant.id.in_(tenants)))
    removed_openings = await session.execute(delete(DemoReferralOpening).where(
        tuple_(DemoReferralOpening.browser_digest, DemoReferralOpening.referral).in_(openings.limit(batch)),
    ))
    removed_visits = await session.execute(delete(DemoVisit).where(DemoVisit.id.in_(visits.limit(batch))))
    return len(tenants), removed_visits.rowcount, removed_openings.rowcount


async def maintenance_status(session, settings):
    now = await session.scalar(select(func.clock_timestamp()))
    targets = cleanup_targets(now, settings)
    if not await session.scalar(select(or_(*(target.exists() for target in targets)))):
        logger.info("No guided records due for cleanup")
        return 3
    active = await session.scalar(select(func.count()).select_from(DemoVisit).where(
        DemoVisit.ended_at.is_(None), DemoVisit.expires_at > now,
    ))
    if active:
        logger.info("Cleanup deferred with %d active guided visits", active)
        return 4
    return 0


async def main(batch, *, check=False, drain=False):
    settings = Settings()
    engine = build_engine(settings)
    try:
        sessions = build_session_factory(engine)
        if check:
            async with sessions() as session:
                return await maintenance_status(session, settings)
        totals = [0, 0, 0]
        while True:
            async with sessions.begin() as session:
                counts = await cleanup(session, settings, batch)
            totals = [total + count for total, count in zip(totals, counts)]
            if not drain or batch not in counts:
                break
        logger.info("Removed %d guided dealerships, %d guided visits and %d referral openings", *totals)
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--services-stopped", action="store_true",
                      help="Confirm the API and worker are stopped before running cleanup.")
    mode.add_argument("--check", action="store_true", help="Check whether cleanup is due without changing data.")
    parser.add_argument("--batch", type=int, default=100, choices=range(1, 501), metavar="1-500")
    parser.add_argument("--drain", action="store_true", help="Commit each bounded batch and repeat until caught up.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(asyncio.run(main(args.batch, check=args.check, drain=args.drain)))
