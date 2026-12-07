from sqlalchemy import CheckConstraint, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from servicepilot.db.base import Base, TenantOwned


class Customer(TenantOwned, Base):
    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint("service_relationship IN ('active', 'relocated', 'services_elsewhere')", name="service_relationship"),
        UniqueConstraint("tenant_id", "id"),
        Index(None, "tenant_id", "phone_number"),
    )

    service_relationship: Mapped[str] = mapped_column(String(24), server_default="active")
    appointment_reminders: Mapped[bool] = mapped_column(server_default="false")
    maintenance_reminders: Mapped[bool] = mapped_column(server_default="false")
    feedback_requests: Mapped[bool] = mapped_column(server_default="false")
    name: Mapped[str] = mapped_column(String(200))
    phone_number: Mapped[str] = mapped_column(String(16))
