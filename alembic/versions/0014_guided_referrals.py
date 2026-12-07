"""Record referred browser openings and attribute new connected SMS to stages."""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("messages", sa.Column("guided_stage", sa.String(32)))
    op.create_table(
        "demo_referral_openings",
        sa.Column("browser_digest", sa.String(64), primary_key=True),
        sa.Column("referral", sa.String(32), primary_key=True),
        sa.Column("opened_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
    )
    op.create_index("ix_demo_referral_openings_referral", "demo_referral_openings", ["referral"])
    op.create_index("ix_demo_referral_openings_opened_at", "demo_referral_openings", ["opened_at"])


def downgrade():
    op.drop_table("demo_referral_openings")
    op.drop_column("messages", "guided_stage")
