"""Создать truck_trips по модели и включить ON DELETE CASCADE у tanks.station_id.

В 0001 внешний ключ резервуара не каскадировал удаление станции, хотя ORM уже
объявляет ondelete=CASCADE. Таблица рейсов была только в модели.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016_truck_trips_and_tank_cascade"
down_revision: Union[str, None] = "0015_fix_constraints_and_audit_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TRIP_STATUS = postgresql.ENUM(
    "loading",
    "in_transit",
    "arrived",
    "unloading",
    "completed",
    "cancelled",
    name="trip_status",
    create_type=False,
)


def upgrade() -> None:
    op.execute(
        """
        DO $$
        DECLARE
            constraint_name text;
        BEGIN
            SELECT c.conname INTO constraint_name
            FROM pg_constraint c
            JOIN pg_class t ON t.oid = c.conrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY (c.conkey)
            WHERE n.nspname = current_schema()
              AND t.relname = 'tanks'
              AND a.attname = 'station_id'
              AND c.contype = 'f';
            IF constraint_name IS NOT NULL THEN
                EXECUTE format('ALTER TABLE tanks DROP CONSTRAINT %I', constraint_name);
            END IF;
        END $$;
        """
    )
    op.create_foreign_key(
        "tanks_station_id_fkey",
        "tanks",
        "stations",
        ["station_id"],
        ["id"],
        ondelete="CASCADE",
    )

    _TRIP_STATUS.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "truck_trips",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "truck_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("trucks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("batches.id")),
        sa.Column("origin_factory_id", postgresql.UUID(as_uuid=True)),
        sa.Column(
            "destination_station_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("stations.id"),
        ),
        sa.Column("loaded_volume_liters", sa.Float()),
        sa.Column("loaded_mass_kg", sa.Float()),
        sa.Column("status", _TRIP_STATUS, nullable=False, server_default="loading"),
        sa.Column("departed_at", sa.DateTime(timezone=True)),
        sa.Column("arrived_at", sa.DateTime(timezone=True)),
        sa.Column("route_geojson", sa.Text()),
        sa.Column("notes", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_truck_trips_truck_status", "truck_trips", ["truck_id", "status"])


def downgrade() -> None:
    op.drop_index("ix_truck_trips_truck_status", table_name="truck_trips")
    op.drop_table("truck_trips")
    _TRIP_STATUS.drop(op.get_bind(), checkfirst=True)

    op.drop_constraint("tanks_station_id_fkey", "tanks", type_="foreignkey")
    op.create_foreign_key(
        "tanks_station_id_fkey",
        "tanks",
        "stations",
        ["station_id"],
        ["id"],
    )
