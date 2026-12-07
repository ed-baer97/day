"""PostgreSQL-репозиторий кассовых смен АГЗС."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import select

from app.domain.entities import ShiftColumnSummary, ShiftTankSnapshot, StationShift
from app.domain.errors import ConflictError, NotFoundError
from app.models.shift import StationShiftRecord
from app.models.station import Station
from app.services.account_helpers import (
    clean_optional_text,
    dump_shift_columns,
    dump_shift_tanks,
    load_shift_columns,
    load_shift_tanks,
)
from app.services.pg.common import session


def _to_station_shift(row: StationShiftRecord) -> StationShift:
    return StationShift(
        id=row.id,
        station_id=row.station_id,
        status=row.status,
        opened_by=row.opened_by,
        opened_at=row.opened_at,
        closed_by=row.closed_by,
        closed_at=row.closed_at,
        opening_tank_liters=row.opening_tank_liters,
        closing_tank_liters=row.closing_tank_liters,
        opening_tanks=load_shift_tanks(row.opening_tanks_json),
        closing_tanks=load_shift_tanks(row.closing_tanks_json),
        receipts_liters=float(row.receipts_liters or 0.0),
        dispensed_liters=float(row.dispensed_liters or 0.0),
        dispense_count=int(row.dispense_count or 0),
        total_amount_kzt=row.total_amount_kzt,
        columns=load_shift_columns(row.columns_summary_json),
        tank_delta_liters=row.tank_delta_liters,
        discrepancy_liters=row.discrepancy_liters,
        note=row.note,
    )


def list_shifts(station_id: UUID, *, limit: int = 50) -> list[StationShift]:
    with session() as db:
        if db.get(Station, station_id) is None:
            raise NotFoundError("Station not found")
        rows = list(
            db.scalars(
                select(StationShiftRecord)
                .where(StationShiftRecord.station_id == station_id)
                .order_by(StationShiftRecord.opened_at.desc())
                .limit(max(1, limit))
            ).all()
        )
        return [_to_station_shift(row) for row in rows]


def get_shift(station_id: UUID, shift_id: UUID) -> StationShift:
    with session() as db:
        if db.get(Station, station_id) is None:
            raise NotFoundError("Station not found")
        row = db.scalar(
            select(StationShiftRecord).where(
                StationShiftRecord.id == shift_id,
                StationShiftRecord.station_id == station_id,
            )
        )
        if row is None:
            raise NotFoundError("смена не найдена")
        return _to_station_shift(row)


def get_open_shift(station_id: UUID) -> StationShift | None:
    with session() as db:
        if db.get(Station, station_id) is None:
            raise NotFoundError("Station not found")
        row = db.scalar(
            select(StationShiftRecord)
            .where(
                StationShiftRecord.station_id == station_id,
                StationShiftRecord.status == "open",
            )
            .order_by(StationShiftRecord.opened_at.desc())
        )
        return None if row is None else _to_station_shift(row)


def open_shift(
    station_id: UUID,
    *,
    opened_by: str,
    opened_at: datetime,
    opening_tank_liters: float | None,
    opening_tanks: list[ShiftTankSnapshot],
    note: str | None = None,
) -> StationShift:
    cleaned_note = clean_optional_text(note)
    with session() as db:
        if db.scalar(select(Station).where(Station.id == station_id).with_for_update()) is None:
            raise NotFoundError("Station not found")
        existing = db.scalar(
            select(StationShiftRecord).where(
                StationShiftRecord.station_id == station_id,
                StationShiftRecord.status == "open",
            )
        )
        if existing is not None:
            raise ConflictError("на этой АГЗС уже открыта смена")
        row = StationShiftRecord(
            id=uuid4(),
            station_id=station_id,
            status="open",
            opened_by=opened_by,
            opened_at=opened_at,
            opening_tank_liters=opening_tank_liters,
            opening_tanks_json=dump_shift_tanks(opening_tanks),
            note=cleaned_note,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return _to_station_shift(row)


def close_shift(
    station_id: UUID,
    shift_id: UUID,
    *,
    closed_by: str,
    closed_at: datetime,
    closing_tank_liters: float | None,
    closing_tanks: list[ShiftTankSnapshot],
    receipts_liters: float,
    dispensed_liters: float,
    dispense_count: int,
    total_amount_kzt: float | None,
    columns: list[ShiftColumnSummary],
    tank_delta_liters: float | None,
    discrepancy_liters: float | None,
    note: str | None = None,
) -> StationShift:
    cleaned_note = clean_optional_text(note)
    with session() as db:
        if db.get(Station, station_id) is None:
            raise NotFoundError("Station not found")
        row = db.scalar(
            select(StationShiftRecord)
            .where(
                StationShiftRecord.id == shift_id,
                StationShiftRecord.station_id == station_id,
            )
            .with_for_update()
        )
        if row is None:
            raise NotFoundError("смена не найдена")
        if row.status != "open":
            raise ConflictError("смена уже закрыта")
        row.status = "closed"
        row.closed_by = closed_by
        row.closed_at = closed_at
        row.closing_tank_liters = closing_tank_liters
        row.closing_tanks_json = dump_shift_tanks(closing_tanks)
        row.receipts_liters = receipts_liters
        row.dispensed_liters = dispensed_liters
        row.dispense_count = dispense_count
        row.total_amount_kzt = total_amount_kzt
        row.columns_summary_json = dump_shift_columns(columns)
        row.tank_delta_liters = tank_delta_liters
        row.discrepancy_liters = discrepancy_liters
        if cleaned_note is not None:
            row.note = cleaned_note
        db.commit()
        db.refresh(row)
        return _to_station_shift(row)
