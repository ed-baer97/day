"""PostgreSQL-репозиторий снимков баланса и инцидентов расхождений."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import select

from app.domain.balance import (
    as_utc,
    calculate_remainder,
    classify_discrepancy,
    classify_sensor_watch,
)
from app.domain.errors import NotFoundError
from app.models.balance import BalanceSnapshot
from app.models.event import DiscrepancyEvent
from app.models.station import Tank
from app.services.pg.common import session


def _snapshot_to_dict(row: BalanceSnapshot) -> dict:
    return {
        "id": row.id,
        "station_id": row.station_id,
        "tank_id": row.tank_id,
        "period_start": row.period_start,
        "period_end": row.period_end,
        "previous_remainder_liters": row.previous_remainder_liters,
        "receipts_liters": row.receipts_liters,
        "dispense_liters": row.dispense_liters,
        "calculated_remainder_liters": row.calculated_remainder_liters,
        "actual_remainder_liters": row.actual_remainder_liters,
        "delta_liters": row.delta_liters,
        "status": row.status,
        "created_at": row.created_at,
    }


def _event_to_dict(row: DiscrepancyEvent) -> dict:
    return {
        "id": row.id,
        "station_id": row.station_id,
        "tank_id": row.tank_id,
        "balance_snapshot_id": row.balance_snapshot_id,
        "event_type": row.event_type.value if hasattr(row.event_type, "value") else str(row.event_type),
        "severity": row.severity.value if hasattr(row.severity, "value") else str(row.severity),
        "delta_liters": row.delta_liters,
        "title": row.title,
        "description": row.description,
        "is_resolved": row.is_resolved,
        "detected_at": row.detected_at,
        "resolved_at": row.resolved_at,
    }


def record_reconcile(
    *,
    station_id: UUID,
    tank_id: UUID,
    period_start: datetime,
    period_end: datetime,
    previous_remainder_liters: float,
    receipts_liters: float,
    dispense_liters: float,
    actual_remainder_liters: float | None,
) -> dict:
    with session() as db:
        tank = db.get(Tank, tank_id)
        if tank is None or tank.station_id != station_id:
            raise NotFoundError("резервуар не найден")
        calculated = calculate_remainder(previous_remainder_liters, receipts_liters, dispense_liters)
        result = classify_discrepancy(
            calculated,
            actual_remainder_liters,
            capacity_liters=tank.capacity_liters,
        )
        alert = None
        if actual_remainder_liters is not None:
            elapsed = as_utc(period_end) - as_utc(period_start)
            if elapsed.total_seconds() < 0:
                elapsed = timedelta(0)
            alert = classify_sensor_watch(
                previous_liters=previous_remainder_liters,
                current_liters=actual_remainder_liters,
                elapsed=elapsed,
                receipts_liters=receipts_liters,
                dispense_liters=dispense_liters,
                capacity_liters=tank.capacity_liters,
            )
        now = datetime.now(timezone.utc)
        snap = BalanceSnapshot(
            id=uuid4(),
            station_id=station_id,
            tank_id=tank_id,
            period_start=as_utc(period_start),
            period_end=as_utc(period_end),
            previous_remainder_liters=previous_remainder_liters,
            receipts_liters=receipts_liters,
            dispense_liters=dispense_liters,
            calculated_remainder_liters=result.calculated_remainder_liters,
            actual_remainder_liters=actual_remainder_liters,
            delta_liters=result.delta_liters,
            status=result.status,
            created_at=now,
        )
        db.add(snap)
        if alert is not None:
            db.add(
                DiscrepancyEvent(
                    id=uuid4(),
                    station_id=station_id,
                    tank_id=tank_id,
                    balance_snapshot_id=snap.id,
                    event_type=alert.event_type,
                    severity=alert.severity,
                    delta_liters=alert.delta_liters,
                    title=alert.title,
                    description=alert.description,
                    is_resolved=False,
                    detected_at=now,
                    resolved_at=None,
                )
            )
        db.flush()
        out = _snapshot_to_dict(snap)
        db.commit()
        return out


def list_balance_snapshots(station_id: UUID, limit: int = 1000) -> list[dict]:
    with session() as db:
        rows = db.scalars(
            select(BalanceSnapshot)
            .where(BalanceSnapshot.station_id == station_id)
            .order_by(BalanceSnapshot.created_at)
            .limit(limit)
        ).all()
        return [_snapshot_to_dict(row) for row in rows]


def list_discrepancy_events(
    station_id: UUID | None = None,
    unresolved_only: bool = False,
    limit: int = 1000,
) -> list[dict]:
    with session() as db:
        query = select(DiscrepancyEvent)
        if station_id is not None:
            query = query.where(DiscrepancyEvent.station_id == station_id)
        if unresolved_only:
            query = query.where(DiscrepancyEvent.is_resolved.is_(False))
        rows = db.scalars(query.order_by(DiscrepancyEvent.detected_at).limit(limit)).all()
        return [_event_to_dict(row) for row in rows]


def get_discrepancy_event(event_id: UUID) -> dict | None:
    with session() as db:
        row = db.get(DiscrepancyEvent, event_id)
        return None if row is None else _event_to_dict(row)


def resolve_discrepancy_event(event_id: UUID, note: str | None) -> dict | None:
    with session() as db:
        row = db.get(DiscrepancyEvent, event_id)
        if row is None:
            return None
        row.is_resolved = True
        row.resolved_at = datetime.now(timezone.utc)
        if note:
            row.description = (row.description or "") + f" | resolved: {note}"
        db.commit()
        db.refresh(row)
        return _event_to_dict(row)
