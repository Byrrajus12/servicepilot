"""Load all model declarations for Alembic's metadata discovery."""

from servicepilot.agent.models import AgentExecution
from servicepilot.appointments.models import Appointment
from servicepilot.conversations.models import Conversation, Message
from servicepilot.conversations.pending import AppointmentActionResult
from servicepilot.customers.models import Customer
from servicepilot.guided.models import DemoAppointmentJourney, DemoReferralOpening, DemoRun, DemoVisit
from servicepilot.integrations.models import IntegrationEvent
from servicepilot.lifecycle.models import LifecycleEvent, MaintenanceDue, Outreach, ServiceVisit, Survey
from servicepilot.sms.models import SMSConsent, SMSDelivery
from servicepilot.staff.models import Consultation, Employee, EmployeeSession, OwnershipEvent, StaffNote
from servicepilot.tenancy.models import Tenant
from servicepilot.vehicles.models import Vehicle
from servicepilot.workflows.models import Workflow

__all__ = [
    "AgentExecution",
    "Appointment",
    "AppointmentActionResult",
    "Conversation",
    "Consultation",
    "Customer",
    "DemoAppointmentJourney",
    "DemoReferralOpening",
    "DemoRun",
    "DemoVisit",
    "Employee",
    "EmployeeSession",
    "IntegrationEvent",
    "Message",
    "LifecycleEvent",
    "MaintenanceDue",
    "Outreach",
    "ServiceVisit",
    "Survey",
    "OwnershipEvent",
    "SMSConsent",
    "SMSDelivery",
    "StaffNote",
    "Tenant",
    "Vehicle",
    "Workflow",
]
