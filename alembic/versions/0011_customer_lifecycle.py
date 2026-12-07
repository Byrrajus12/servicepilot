"""Add proactive outreach, vehicle history and customer feedback."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('tenants', sa.Column('proactive_outreach', sa.Boolean(), server_default='false', nullable=False))
    op.add_column('customers', sa.Column('service_relationship', sa.String(length=24), server_default='active', nullable=False))
    op.add_column('customers', sa.Column('appointment_reminders', sa.Boolean(), server_default='false', nullable=False))
    op.add_column('customers', sa.Column('maintenance_reminders', sa.Boolean(), server_default='false', nullable=False))
    op.add_column('customers', sa.Column('feedback_requests', sa.Boolean(), server_default='false', nullable=False))
    op.add_column('vehicles', sa.Column('ownership_ended_on', sa.Date(), nullable=True))
    op.add_column('vehicles', sa.Column('ownership_reported_at', sa.DateTime(timezone=True), nullable=True))
    op.create_table('service_visits',
    sa.Column('customer_id', sa.Uuid(), nullable=False),
    sa.Column('vehicle_id', sa.Uuid(), nullable=False),
    sa.Column('appointment_id', sa.Uuid(), nullable=True),
    sa.Column('service_type', sa.String(length=120), nullable=False),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('source', sa.String(length=24), server_default='mock_dms', nullable=False),
    sa.Column('tenant_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id', 'appointment_id'], ['appointments.tenant_id', 'appointments.customer_id', 'appointments.id'], name=op.f('fk_service_visits_tenant_id_customer_id_appointment_id')),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id', 'vehicle_id'], ['vehicles.tenant_id', 'vehicles.customer_id', 'vehicles.id'], name=op.f('fk_service_visits_tenant_id_customer_id_vehicle_id')),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_service_visits_tenant_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_service_visits')),
    sa.UniqueConstraint('tenant_id', 'appointment_id', name=op.f('uq_service_visits_tenant_id_appointment_id')),
    sa.UniqueConstraint('tenant_id', 'customer_id', 'id', name=op.f('uq_service_visits_tenant_id_customer_id_id'))
    )
    op.create_index(op.f('ix_service_visits_tenant_id_customer_id_completed_at'), 'service_visits', ['tenant_id', 'customer_id', 'completed_at'], unique=False)
    op.create_table('maintenance_due',
    sa.Column('customer_id', sa.Uuid(), nullable=False),
    sa.Column('vehicle_id', sa.Uuid(), nullable=False),
    sa.Column('source_visit_id', sa.Uuid(), nullable=True),
    sa.Column('completed_visit_id', sa.Uuid(), nullable=True),
    sa.Column('service_type', sa.String(length=120), nullable=False),
    sa.Column('due_date', sa.Date(), nullable=False),
    sa.Column('tenant_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id', 'completed_visit_id'], ['service_visits.tenant_id', 'service_visits.customer_id', 'service_visits.id'], name=op.f('fk_maintenance_due_tenant_id_customer_id_completed_visit_id')),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id', 'source_visit_id'], ['service_visits.tenant_id', 'service_visits.customer_id', 'service_visits.id'], name=op.f('fk_maintenance_due_tenant_id_customer_id_source_visit_id')),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id', 'vehicle_id'], ['vehicles.tenant_id', 'vehicles.customer_id', 'vehicles.id'], name=op.f('fk_maintenance_due_tenant_id_customer_id_vehicle_id')),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_maintenance_due_tenant_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_maintenance_due')),
    sa.UniqueConstraint('tenant_id', 'customer_id', 'id', name=op.f('uq_maintenance_due_tenant_id_customer_id_id')),
    sa.UniqueConstraint('tenant_id', 'vehicle_id', 'service_type', 'due_date', name=op.f('uq_maintenance_due_tenant_id_vehicle_id_service_type_due_date'))
    )
    op.create_index(op.f('ix_maintenance_due_due_date'), 'maintenance_due', ['due_date'], unique=False)
    op.create_table('feedback_surveys',
    sa.Column('customer_id', sa.Uuid(), nullable=False),
    sa.Column('visit_id', sa.Uuid(), nullable=False),
    sa.Column('version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('token_digest', sa.String(length=64), nullable=True),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('draft', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False),
    sa.Column('answers', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
    sa.Column('submitted_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('method', sa.String(length=8), nullable=True),
    sa.Column('tenant_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("method IN ('web', 'sms')", name=op.f('ck_feedback_surveys_method')),
    sa.CheckConstraint('(submitted_at IS NULL) = (method IS NULL) AND (submitted_at IS NULL) = (answers IS NULL)', name=op.f('ck_feedback_surveys_submission')),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id', 'visit_id'], ['service_visits.tenant_id', 'service_visits.customer_id', 'service_visits.id'], name=op.f('fk_feedback_surveys_tenant_id_customer_id_visit_id')),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_feedback_surveys_tenant_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_feedback_surveys')),
    sa.UniqueConstraint('tenant_id', 'customer_id', 'id', name=op.f('uq_feedback_surveys_tenant_id_customer_id_id')),
    sa.UniqueConstraint('tenant_id', 'visit_id', name=op.f('uq_feedback_surveys_tenant_id_visit_id')),
    sa.UniqueConstraint('token_digest', name=op.f('uq_feedback_surveys_token_digest'))
    )
    op.create_index(op.f('ix_feedback_surveys_tenant_id_customer_id_expires_at'), 'feedback_surveys', ['tenant_id', 'customer_id', 'expires_at'], unique=False)
    op.create_table('scheduled_outreach',
    sa.Column('customer_id', sa.Uuid(), nullable=False),
    sa.Column('vehicle_id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('dedupe_key', sa.String(length=120), nullable=False),
    sa.Column('appointment_id', sa.Uuid(), nullable=True),
    sa.Column('appointment_start', sa.DateTime(timezone=True), nullable=True),
    sa.Column('maintenance_id', sa.Uuid(), nullable=True),
    sa.Column('survey_id', sa.Uuid(), nullable=True),
    sa.Column('conversation_id', sa.Uuid(), nullable=True),
    sa.Column('message_id', sa.Uuid(), nullable=True),
    sa.Column('scheduled_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('simulation_immediate', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('processed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('state', sa.String(length=16), server_default='scheduled', nullable=False),
    sa.Column('reason', sa.String(length=48), nullable=True),
    sa.Column('tenant_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("num_nonnulls(appointment_id, maintenance_id, survey_id) = 1 AND ((kind = 'appointment' AND appointment_id IS NOT NULL AND appointment_start IS NOT NULL) OR (kind = 'maintenance' AND maintenance_id IS NOT NULL) OR (kind = 'feedback' AND survey_id IS NOT NULL))", name=op.f('ck_scheduled_outreach_source')),
    sa.CheckConstraint("state IN ('scheduled', 'queued', 'suppressed', 'cancelled')", name=op.f('ck_scheduled_outreach_state')),
    sa.ForeignKeyConstraint(['tenant_id', 'conversation_id', 'message_id'], ['messages.tenant_id', 'messages.conversation_id', 'messages.id'], name=op.f('fk_scheduled_outreach_tenant_id_conversation_id_message_id')),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id', 'appointment_id'], ['appointments.tenant_id', 'appointments.customer_id', 'appointments.id'], name=op.f('fk_scheduled_outreach_tenant_id_customer_id_appointment_id')),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id', 'maintenance_id'], ['maintenance_due.tenant_id', 'maintenance_due.customer_id', 'maintenance_due.id'], name=op.f('fk_scheduled_outreach_tenant_id_customer_id_maintenance_id')),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id', 'survey_id'], ['feedback_surveys.tenant_id', 'feedback_surveys.customer_id', 'feedback_surveys.id'], name=op.f('fk_scheduled_outreach_tenant_id_customer_id_survey_id')),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id', 'vehicle_id'], ['vehicles.tenant_id', 'vehicles.customer_id', 'vehicles.id'], name=op.f('fk_scheduled_outreach_tenant_id_customer_id_vehicle_id')),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_scheduled_outreach_tenant_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_scheduled_outreach')),
    sa.UniqueConstraint('message_id', name=op.f('uq_scheduled_outreach_message_id')),
    sa.UniqueConstraint('tenant_id', 'dedupe_key', name=op.f('uq_scheduled_outreach_tenant_id_dedupe_key'))
    )
    op.create_index(op.f('ix_scheduled_outreach_state_scheduled_at'), 'scheduled_outreach', ['state', 'scheduled_at'], unique=False)
    op.create_table('lifecycle_events',
    sa.Column('customer_id', sa.Uuid(), nullable=False),
    sa.Column('conversation_id', sa.Uuid(), nullable=True),
    sa.Column('message_id', sa.Uuid(), nullable=True),
    sa.Column('kind', sa.String(length=32), nullable=False),
    sa.Column('subject_id', sa.Uuid(), nullable=False),
    sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False),
    sa.Column('tenant_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['tenant_id', 'conversation_id', 'message_id'], ['messages.tenant_id', 'messages.conversation_id', 'messages.id'], name=op.f('fk_lifecycle_events_tenant_id_conversation_id_message_id')),
    sa.ForeignKeyConstraint(['tenant_id', 'conversation_id'], ['conversations.tenant_id', 'conversations.id'], name=op.f('fk_lifecycle_events_tenant_id_conversation_id')),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id'], ['customers.tenant_id', 'customers.id'], name=op.f('fk_lifecycle_events_tenant_id_customer_id')),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_lifecycle_events_tenant_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_lifecycle_events'))
    )
    op.create_index(op.f('ix_lifecycle_events_tenant_id_conversation_id_created_at'), 'lifecycle_events', ['tenant_id', 'conversation_id', 'created_at'], unique=False)
    op.create_index(op.f('ix_lifecycle_events_tenant_id_customer_id_created_at'), 'lifecycle_events', ['tenant_id', 'customer_id', 'created_at'], unique=False)
    op.create_check_constraint(op.f('ck_customers_service_relationship'), 'customers', "service_relationship IN ('active', 'relocated', 'services_elsewhere')")


def downgrade() -> None:
    op.drop_table('lifecycle_events')
    op.drop_table('scheduled_outreach')
    op.drop_table('feedback_surveys')
    op.drop_table('maintenance_due')
    op.drop_table('service_visits')
    op.drop_constraint(op.f('ck_customers_service_relationship'), 'customers', type_='check')
    op.drop_column('vehicles', 'ownership_reported_at')
    op.drop_column('vehicles', 'ownership_ended_on')
    op.drop_column('customers', 'feedback_requests')
    op.drop_column('customers', 'maintenance_reminders')
    op.drop_column('customers', 'appointment_reminders')
    op.drop_column('customers', 'service_relationship')
    op.drop_column('tenants', 'proactive_outreach')
