"""Drop legacy batch FKs and create balance_snapshots and discrepancy_events tables."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0015_fix_constraints_and_audit_tables"
down_revision: Union[str, None] = "0014_drop_tank_heel"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE batches DROP CONSTRAINT IF EXISTS batches_supplier_id_fkey")
    op.execute("ALTER TABLE batches DROP CONSTRAINT IF EXISTS batches_factory_id_fkey")

    op.create_table(
        "balance_snapshots",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "station_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("stations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "tank_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tanks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("previous_remainder_liters", sa.Float(), nullable=False),
        sa.Column("receipts_liters", sa.Float(), nullable=False, server_default="0"),
        sa.Column("dispense_liters", sa.Float(), nullable=False, server_default="0"),
        sa.Column("calculated_remainder_liters", sa.Float(), nullable=False),
        sa.Column("actual_remainder_liters", sa.Float()),
        sa.Column("delta_liters", sa.Float()),
        sa.Column("status", sa.String(32), nullable=False, server_default="ok"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_balance_snapshots_station_created",
        "balance_snapshots",
        ["station_id", "created_at"],
    )

    op.create_table(
        "discrepancy_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "station_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("stations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "tank_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tanks.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "balance_snapshot_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("balance_snapshots.id", ondelete="SET NULL"),
        ),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("severity", sa.String(32), nullable=False, server_default="warning"),
        sa.Column("delta_liters", sa.Float()),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("is_resolved", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("detected_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_discrepancy_events_station_resolved",
        "discrepancy_events",
        ["station_id", "is_resolved", "detected_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_discrepancy_events_station_resolved", table_name="discrepancy_events")
    op.drop_table("discrepancy_events")
    op.drop_index("ix_balance_snapshots_station_created", table_name="balance_snapshots")
    op.drop_table("balance_snapshots")
