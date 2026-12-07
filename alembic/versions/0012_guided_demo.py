"""Isolated guided demo visits and scenario runs."""

from alembic import op

from servicepilot.guided.models import DemoRun, DemoVisit

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    DemoVisit.__table__.create(op.get_bind())
    DemoRun.__table__.create(op.get_bind())


def downgrade():
    DemoRun.__table__.drop(op.get_bind())
    DemoVisit.__table__.drop(op.get_bind())
