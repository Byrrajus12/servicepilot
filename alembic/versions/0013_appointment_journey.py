"""Persist connected guided appointment journeys."""

from alembic import op

from servicepilot.guided.models import DemoAppointmentJourney

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade():
    DemoAppointmentJourney.__table__.create(op.get_bind())


def downgrade():
    DemoAppointmentJourney.__table__.drop(op.get_bind())
