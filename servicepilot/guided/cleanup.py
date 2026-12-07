"""Purge bounded batches of expired or reset guided data during a maintenance window."""

import asyncio
import logging
from argparse import ArgumentParser
from datetime import timedelta

from sqlalchemy import delete, func, select

from servicepilot.config import Settings
from servicepilot.db import models
from servicepilot.db.session import build_engine, build_session_factory
from servicepilot.guided.models import DemoRun, DemoVisit

logger = logging.getLogger(__name__)


async def cleanup(session, settings, batch):
    now = await session.scalar(select(func.clock_timestamp()))
    cutoff = now - timedelta(hours=settings.demo_retention_hours)
    finished = func.coalesce(DemoVisit.ended_at, DemoVisit.expires_at)
    targets = select(DemoRun.tenant_id).join(DemoVisit, DemoVisit.id == DemoRun.visit_id).where(
        (DemoRun.retired_at <= cutoff) | (finished <= cutoff),
    ).order_by(finished, DemoRun.id).limit(batch)
    tenants = list(await session.scalars(targets))
    if tenants:
        # One statement per table also removes self-referencing notes together.
        for table in reversed(models.Tenant.metadata.sorted_tables):
            if "tenant_id" in table.c:
                await session.execute(delete(table).where(table.c.tenant_id.in_(tenants)))
        await session.execute(delete(models.Tenant).where(models.Tenant.id.in_(tenants)))
    unreferenced = select(DemoVisit.id).where(
        finished <= cutoff, ~select(DemoRun.id).where(DemoRun.visit_id == DemoVisit.id).exists(),
    ).order_by(finished).limit(batch)
    result = await session.execute(delete(DemoVisit).where(DemoVisit.id.in_(unreferenced)))
    return len(tenants), result.rowcount


async def main(batch):
    settings = Settings()
    engine = build_engine(settings)
    try:
        async with build_session_factory(engine).begin() as session:
            tenants, visits = await cleanup(session, settings, batch)
        logger.info("Removed %d guided dealerships and %d guided visits", tenants, visits)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--services-stopped", action="store_true", required=True,
                        help="Confirm the API and worker are stopped before running cleanup.")
    parser.add_argument("--batch", type=int, default=100, choices=range(1, 501), metavar="1-500")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main(args.batch))
