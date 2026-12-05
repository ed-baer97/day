"""Discrepancy / anomaly events from balance reconciliation."""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, Float, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.domain.balance import DiscrepancySeverity, DiscrepancyType


class DiscrepancyEvent(Base):
    __tablename__ = "discrepancy_events"
    __table_args__ = (
        Index("ix_discrepancy_events_station_resolved", "station_id", "is_resolved", "detected_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    station_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("stations.id", ondelete="CASCADE"), nullable=False
    )
    tank_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tanks.id", ondelete="SET NULL")
    )
    balance_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("balance_snapshots.id", ondelete="SET NULL")
    )
    event_type: Mapped[DiscrepancyType] = mapped_column(
        Enum(DiscrepancyType, name="discrepancy_type", native_enum=False, length=32), nullable=False
    )
    severity: Mapped[DiscrepancySeverity] = mapped_column(
        Enum(DiscrepancySeverity, name="discrepancy_severity", native_enum=False, length=32),
        default=DiscrepancySeverity.warning,
    )
    delta_liters: Mapped[float | None] = mapped_column(Float)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    is_resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
