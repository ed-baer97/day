"""PostgreSQL-адаптер калибровки, приёма телеметрии и серий уровней."""

from __future__ import annotations

import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.domain.balance import as_utc, infer_receipt_liters, sensor_band_liters
from app.domain.errors import ConflictError, NotFoundError
from app.domain.policy import SENSOR_POLL_SECONDS as DEFAULT_SENSOR_POLL_SECONDS
from app.domain.tank_book import (
    apply_calibration_update,
    apply_dispense_volume,
    apply_level_reading,
    apply_receipt_volume,
    build_ingest_ack,
    take_sensor_alert,
)
from app.models.dispenser import DispenseRecord, ReceiptRecord
from app.models.event import DiscrepancyEvent
from app.models.station import LevelReading, LevelSource, Station, Tank
from app.schemas.ingest import (
    CalibrationIn,
    DispenseBatchAck,
    DispenseIngest,
    IngestAck,
    LevelBatchAck,
    LevelIngest,
    ReceiptIngest,
    TankIngestState,
)
from app.schemas.station import (
    DispenseReadingOut,
    LevelBucketOut,
    StationLevelSeriesOut,
    TankLevelSeriesOut,
)
from app.services.account_helpers import (
    ack_to_schema,
    batch_counts,
    build_dispense_out,
    dispense_event_key,
    level_event_key,
    receipt_event_key,
    require_calibration_points,
    require_station_and_tank,
)
from app.services.pg.catalog import _calibration, _state
from app.services.pg.common import session


def _resolve_facade_fn(name: str, default_fn: Any) -> Any:
    pa = sys.modules.get("app.services.postgres_account")
    if pa is not None:
        candidate = getattr(pa, name, None)
        if candidate is not None and candidate is not default_fn:
            return candidate
    return default_fn


def _lock_tanks_in_order(db: Session, tank_ids: list[UUID | None]) -> None:
    ordered = sorted({tid for tid in tank_ids if tid is not None})
    if ordered and hasattr(db, "scalars"):
        db.scalars(select(Tank).where(Tank.id.in_(ordered)).order_by(Tank.id).with_for_update()).all()


def has_calibration(station_id: UUID, tank_id: UUID) -> bool:
    with session() as db:
        row = db.get(Tank, tank_id)
        return row is not None and row.station_id == station_id and _calibration(row) is not None


def set_calibration(body: CalibrationIn) -> TankIngestState:
    station_id, tank_id = require_station_and_tank(body.station_id, body.tank_id, "укажите резервуар")
    require_calibration_points(body.low_volts, body.high_volts, body.low_percent, body.high_percent)
    with session() as db:
        row = db.scalar(select(Tank).where(Tank.id == tank_id).with_for_update())
        if row is None or row.station_id != station_id:
            raise NotFoundError("резервуар не найден")
        row.cal_low_volts = body.low_volts
        row.cal_low_percent = body.low_percent
        row.cal_high_volts = body.high_volts
        row.cal_high_percent = body.high_percent
        if body.capacity_liters is not None:
            row.capacity_liters = body.capacity_liters
        cal = _calibration(row)
        if cal is not None:
            apply_calibration_update(row, cal)
        db.commit()
        db.refresh(row)
        return _state(row)


def tank_remainder(tank_id: UUID) -> tuple[float | None, datetime | None]:
    with session() as db:
        row = db.get(Tank, tank_id)
        if row is None:
            return None, None
        return row.actual_remainder_liters, row.last_measured_at


def tank_state(tank_id: UUID) -> TankIngestState:
    with session() as db:
        row = db.get(Tank, tank_id)
        if row is None:
            raise NotFoundError("резервуар ещё не присылал данные")
        return _state(row)


def _insert_once(db: Session, row: object, existing):
    """Вставляет строку в savepoint. Гонка уникального ключа не отменяет внешнюю транзакцию."""
    nested = db.begin_nested()
    try:
        db.add(row)
        db.flush()
    except IntegrityError:
        nested.rollback()
        found = db.scalar(existing)
        if found is None:
            raise
        return found
    nested.commit()
    return None


def _accept_level(db: Session, body: LevelIngest) -> IngestAck:
    station_id, tank_id = require_station_and_tank(body.station_id, body.tank_id)
    key = level_event_key(tank_id, body.recorded_at, body.source_event_id)
    row = db.scalar(select(Tank).where(Tank.id == tank_id).with_for_update())
    if row is None or row.station_id != station_id:
        raise NotFoundError("резервуар не найден")
    existing = db.scalar(select(LevelReading).where(LevelReading.source_event_id == key))
    if existing is not None:
        if existing.tank_id != row.id or existing.station_id != row.station_id:
            raise ConflictError("идентификатор события уровня уже занят другим резервуаром")
        return ack_to_schema(
            build_ingest_ack(row, message="duplicate", duplicate=True, entity_id=existing.id)
        )

    calibration = _calibration(row)
    heard_at = datetime.now(timezone.utc)
    configured_poll = get_settings().shelly_poll_seconds
    poll_seconds = None if configured_poll == DEFAULT_SENSOR_POLL_SECONDS else configured_poll
    entity_id = uuid4()
    nested = db.begin_nested()
    try:
        changed, liters, fill = apply_level_reading(
            row,
            body,
            calibration,
            capacity_liters=row.capacity_liters,
            heard_at=heard_at,
            recorded_at=body.recorded_at,
            poll_seconds=poll_seconds,
        )
        alert = take_sensor_alert(row)
        if changed:
            try:
                row.level_source = LevelSource(body.level_source)
            except ValueError:
                row.level_source = LevelSource.electronic
            db.add(
                LevelReading(
                    id=entity_id,
                    tank_id=row.id,
                    station_id=row.station_id,
                    volts=body.volts,
                    remainder_liters=liters,
                    fill_percent=fill,
                    recorded_at=body.recorded_at,
                    source_event_id=key,
                )
            )
        if alert is not None:
            db.add(
                DiscrepancyEvent(
                    id=uuid4(),
                    station_id=station_id,
                    tank_id=tank_id,
                    balance_snapshot_id=None,
                    event_type=alert.event_type,
                    severity=alert.severity,
                    delta_liters=alert.delta_liters,
                    title=alert.title,
                    description=alert.description,
                    is_resolved=False,
                    detected_at=heard_at,
                    resolved_at=None,
                )
            )
        if changed or alert is not None:
            db.flush()
    except IntegrityError:
        nested.rollback()
        duplicate = db.scalar(select(LevelReading).where(LevelReading.source_event_id == key))
        if duplicate is None:
            raise
        if duplicate.tank_id != row.id or duplicate.station_id != row.station_id:
            raise ConflictError("идентификатор события уровня уже занят другим резервуаром") from None
        db.refresh(row)
        return ack_to_schema(
            build_ingest_ack(
                row,
                message="duplicate",
                duplicate=True,
                entity_id=duplicate.id,
            )
        )
    nested.commit()
    if not changed:
        return ack_to_schema(build_ingest_ack(row, message="level unchanged"))
    return ack_to_schema(build_ingest_ack(row, message="level accepted", entity_id=entity_id))


def _accept_dispense(db: Session, body: DispenseIngest) -> IngestAck:
    key = dispense_event_key(body.dispenser_id, body.started_at, body.external_txn_id)
    existing = db.scalar(select(DispenseRecord).where(DispenseRecord.external_txn_id == key))
    if existing is not None and existing.station_id != body.station_id:
        raise ConflictError("идентификатор транзакции уже занят другой заправкой")
    if body.tank_id is None:
        if existing is not None:
            return IngestAck(accepted=True, message="duplicate", duplicate=True, entity_id=existing.id)
        if db.get(Station, body.station_id) is None:
            raise NotFoundError("Station not found")
        entity_id = uuid4()
        duplicate = _insert_once(
            db,
            DispenseRecord(
                id=entity_id,
                station_id=body.station_id,
                tank_id=None,
                dispenser_id=body.dispenser_id,
                batch_id=body.batch_id,
                volume_liters=body.volume_liters,
                started_at=body.started_at,
                finished_at=body.finished_at,
                external_txn_id=key,
                raw_payload=body.raw_payload,
            ),
            select(DispenseRecord).where(DispenseRecord.external_txn_id == key),
        )
        if duplicate is not None:
            if duplicate.station_id != body.station_id:
                raise ConflictError("идентификатор транзакции уже занят другой заправкой")
            return IngestAck(
                accepted=True,
                message="duplicate",
                duplicate=True,
                entity_id=duplicate.id,
            )
        return IngestAck(accepted=True, message="dispense accepted", entity_id=entity_id)

    row = db.scalar(select(Tank).where(Tank.id == body.tank_id).with_for_update())
    if row is None or row.station_id != body.station_id:
        raise NotFoundError("резервуар не найден")
    if existing is not None:
        if existing.tank_id is not None and existing.tank_id != row.id:
            raise ConflictError("идентификатор транзакции уже занят другим резервуаром")
        return ack_to_schema(
            build_ingest_ack(row, message="duplicate", duplicate=True, entity_id=existing.id)
        )

    entity_id = uuid4()
    nested = db.begin_nested()
    try:
        apply_dispense_volume(row, body.volume_liters, at=body.started_at)
        db.add(
            DispenseRecord(
                id=entity_id,
                station_id=row.station_id,
                tank_id=row.id,
                dispenser_id=body.dispenser_id,
                batch_id=body.batch_id,
                volume_liters=body.volume_liters,
                started_at=body.started_at,
                finished_at=body.finished_at,
                external_txn_id=key,
                raw_payload=body.raw_payload,
            )
        )
        db.flush()
    except IntegrityError:
        nested.rollback()
        duplicate = db.scalar(select(DispenseRecord).where(DispenseRecord.external_txn_id == key))
        if duplicate is None:
            raise
        if duplicate.station_id != row.station_id:
            raise ConflictError("идентификатор транзакции уже занят другой заправкой") from None
        if duplicate.tank_id is not None and duplicate.tank_id != row.id:
            raise ConflictError("идентификатор транзакции уже занят другим резервуаром") from None
        db.refresh(row)
        return ack_to_schema(
            build_ingest_ack(
                row,
                message="duplicate",
                duplicate=True,
                entity_id=duplicate.id,
            )
        )
    nested.commit()
    return ack_to_schema(build_ingest_ack(row, message="dispense accepted", entity_id=entity_id))


def _commit(db: Session, ack: IngestAck) -> IngestAck:
    db.commit()
    return ack


def accept_level(body: LevelIngest) -> IngestAck:
    apply_fn = _resolve_facade_fn("_accept_level", _accept_level)
    with session() as db:
        try:
            return _commit(db, apply_fn(db, body))
        except Exception:
            db.rollback()
            raise


def accept_dispense(body: DispenseIngest) -> IngestAck:
    apply_fn = _resolve_facade_fn("_accept_dispense", _accept_dispense)
    with session() as db:
        try:
            return _commit(db, apply_fn(db, body))
        except Exception:
            db.rollback()
            raise


def accept_dispenses_batch(items: list[DispenseIngest]) -> DispenseBatchAck:
    """Один commit на пакет. Ошибка посередине откатывает уже принятые строки пакета."""
    apply_fn = _resolve_facade_fn("_accept_dispense", _accept_dispense)
    lock_fn = _resolve_facade_fn("_lock_tanks_in_order", _lock_tanks_in_order)
    with session() as db:
        results: list[IngestAck] = []
        try:
            lock_fn(db, [item.tank_id for item in items])
            for item in items:
                results.append(apply_fn(db, item))
            db.commit()
        except Exception:
            db.rollback()
            raise
    accepted, duplicates, total_volume = batch_counts(results, [item.volume_liters for item in items])
    return DispenseBatchAck(
        accepted_count=accepted,
        duplicates_count=duplicates,
        total_volume_liters=round(total_volume, 3),
        results=results,
    )


def accept_levels_batch(items: list[LevelIngest]) -> LevelBatchAck:
    """Один commit на пакет замеров. Ошибка посередине откатывает весь пакет."""
    apply_fn = _resolve_facade_fn("_accept_level", _accept_level)
    lock_fn = _resolve_facade_fn("_lock_tanks_in_order", _lock_tanks_in_order)
    with session() as db:
        results: list[IngestAck] = []
        try:
            lock_fn(db, [item.tank_id for item in items])
            for item in items:
                results.append(apply_fn(db, item))
            db.commit()
        except Exception:
            db.rollback()
            raise
    accepted, duplicates, _ = batch_counts(results)
    return LevelBatchAck(
        accepted_count=accepted,
        duplicates_count=duplicates,
        results=results,
    )


def accept_receipt(body: ReceiptIngest) -> IngestAck:
    station_id, tank_id = require_station_and_tank(body.station_id, body.tank_id)
    key = receipt_event_key(tank_id, body.recorded_at, body.source_event_id)
    with session() as db:
        row = db.scalar(select(Tank).where(Tank.id == tank_id).with_for_update())
        if row is None or row.station_id != station_id:
            raise NotFoundError("резервуар не найден")
        existing = db.scalar(select(ReceiptRecord).where(ReceiptRecord.source_event_id == key))
        if existing is not None:
            if existing.tank_id != row.id or existing.station_id != row.station_id:
                raise ConflictError("идентификатор приёмки уже занят другим резервуаром")
            return ack_to_schema(
                build_ingest_ack(row, message="duplicate", duplicate=True, entity_id=existing.id)
            )

        apply_receipt_volume(row, body.volume_liters, at=body.recorded_at)
        entity_id = uuid4()
        db.add(
            ReceiptRecord(
                id=entity_id,
                station_id=row.station_id,
                tank_id=row.id,
                volume_liters=body.volume_liters,
                recorded_at=body.recorded_at,
                source_event_id=key,
            )
        )
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            dup = db.scalar(select(ReceiptRecord).where(ReceiptRecord.source_event_id == key))
            if dup is None:
                raise
            if dup.tank_id != tank_id or dup.station_id != station_id:
                raise ConflictError("идентификатор приёмки уже занят другим резервуаром") from None
            row = db.get(Tank, tank_id)
            if row is None:
                raise NotFoundError("резервуар не найден")
            return ack_to_schema(
                build_ingest_ack(
                    row,
                    message="duplicate",
                    duplicate=True,
                    entity_id=dup.id,
                )
            )
        db.refresh(row)
        return ack_to_schema(build_ingest_ack(row, message="receipt accepted", entity_id=entity_id))


def list_level_readings(
    station_id: UUID,
    tank_id: UUID,
    *,
    since: datetime | None = None,
    limit: int = 50,
    newest_first: bool = True,
) -> list[LevelReading]:
    with session() as db:
        row = db.get(Tank, tank_id)
        if row is None or row.station_id != station_id:
            raise NotFoundError("резервуар не найден")
        query = select(LevelReading).where(LevelReading.tank_id == tank_id)
        if since is not None:
            stamp = since if since.tzinfo is not None else since.replace(tzinfo=timezone.utc)
            query = query.where(LevelReading.recorded_at >= stamp)
        order = LevelReading.recorded_at.desc() if newest_first else LevelReading.recorded_at.asc()
        return list(db.scalars(query.order_by(order).limit(limit)).all())


def local_bucket_to_utc(bucket: datetime, offset_minutes: int) -> datetime:
    """date_trunc в местном времени → начало интервала в UTC."""
    naive = bucket.replace(tzinfo=None)
    return naive.replace(tzinfo=timezone.utc) - timedelta(minutes=offset_minutes)


def _bucket_start_utc(recorded_at: datetime, bucket: str, offset_minutes: int) -> datetime:
    """Округляет UTC-штамп замера вниз до начала часа или дня в местном поясе и возвращает UTC."""
    utc_dt = recorded_at if recorded_at.tzinfo is not None else recorded_at.replace(tzinfo=timezone.utc)
    local_dt = utc_dt.astimezone(timezone.utc) + timedelta(minutes=offset_minutes)
    if bucket == "day":
        truncated = local_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        truncated = local_dt.replace(minute=0, second=0, microsecond=0)
    return local_bucket_to_utc(truncated, offset_minutes)


def _build_station_level_series(
    level_rows: list[tuple[UUID, UUID, datetime, float, float | None]],
    sale_rows: list[tuple[UUID, UUID | None, datetime, float]],
    *,
    bucket: str,
    offset_minutes: int,
) -> list[StationLevelSeriesOut]:
    readings_by_tank: dict[UUID, list[tuple[datetime, float]]] = defaultdict(list)
    capacity_by_tank: dict[UUID, float | None] = {}
    station_of_tank: dict[UUID, UUID] = {}
    for station_id, tank_id, recorded_at, liters, capacity in level_rows:
        readings_by_tank[tank_id].append((recorded_at, float(liters)))
        capacity_by_tank[tank_id] = None if capacity is None else float(capacity)
        station_of_tank[tank_id] = station_id
    sales_by_tank: dict[UUID, list[tuple[datetime, float]]] = defaultdict(list)
    loose_sales: dict[UUID, list[tuple[datetime, float]]] = defaultdict(list)
    for station_id, tank_id, sold_at, volume in sale_rows:
        if tank_id is None:
            loose_sales[station_id].append((sold_at, float(volume)))
        else:
            sales_by_tank[tank_id].append((sold_at, float(volume)))
    tanks_of_station: dict[UUID, list[UUID]] = defaultdict(list)
    for tank_id, station_id in station_of_tank.items():
        tanks_of_station[station_id].append(tank_id)
    for station_id, rows in loose_sales.items():
        tanks = tanks_of_station.get(station_id) or []
        if len(tanks) == 1:
            sales_by_tank[tanks[0]].extend(rows)

    by_station: dict[UUID, StationLevelSeriesOut] = {}
    for tank_id, points in readings_by_tank.items():
        station_id = station_of_tank[tank_id]
        station = by_station.get(station_id)
        if station is None:
            station = StationLevelSeriesOut(station_id=station_id, inflow_liters=0.0)
            by_station[station_id] = station
        inflow = infer_receipt_liters(
            points,
            sales_by_tank.get(tank_id, []),
            noise_liters=sensor_band_liters(capacity_by_tank.get(tank_id)),
        )
        station.inflow_liters = round(station.inflow_liters + inflow, 3)
        bucket_map: dict[datetime, float] = {}
        for recorded_at, liters in points:
            bucket_map[_bucket_start_utc(recorded_at, bucket, offset_minutes)] = liters
        station.tanks.append(
            TankLevelSeriesOut(
                tank_id=tank_id,
                opening_liters=points[0][1],
                closing_liters=points[-1][1],
                buckets=[
                    LevelBucketOut(start=start, liters=liters) for start, liters in bucket_map.items()
                ],
            )
        )
    return list(by_station.values())


def list_level_series(
    station_ids: list[UUID],
    *,
    since: datetime,
    until: datetime,
    bucket: str,
    offset_minutes: int,
) -> list[StationLevelSeriesOut]:
    """Последний замер резервуара в каждом часе или дне. Сумму по АГЗС собирает витрина.

    inflow_liters — рост датчика за период плюс отпуск колонки за время этого роста.
    """
    if not station_ids:
        return []
    since_utc = as_utc(since)
    until_utc = as_utc(until)
    with session() as db:
        level_rows = db.execute(
            select(
                LevelReading.station_id,
                LevelReading.tank_id,
                LevelReading.recorded_at,
                LevelReading.remainder_liters,
                Tank.capacity_liters,
            )
            .outerjoin(Tank, Tank.id == LevelReading.tank_id)
            .where(
                LevelReading.station_id.in_(station_ids),
                LevelReading.recorded_at >= since_utc,
                LevelReading.recorded_at < until_utc,
            )
            .order_by(LevelReading.station_id, LevelReading.tank_id, LevelReading.recorded_at)
        ).all()
        sale_rows = db.execute(
            select(
                DispenseRecord.station_id,
                DispenseRecord.tank_id,
                func.coalesce(DispenseRecord.finished_at, DispenseRecord.started_at),
                DispenseRecord.volume_liters,
            )
            .where(
                DispenseRecord.station_id.in_(station_ids),
                DispenseRecord.started_at < until_utc,
                func.coalesce(DispenseRecord.finished_at, DispenseRecord.started_at) >= since_utc,
                func.coalesce(DispenseRecord.finished_at, DispenseRecord.started_at) < until_utc,
            )
            .order_by(DispenseRecord.tank_id)
        ).all()
    return _build_station_level_series(
        level_rows,
        sale_rows,
        bucket=bucket,
        offset_minutes=offset_minutes,
    )


def list_dispense_records(
    station_id: UUID,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = 500,
) -> list[DispenseReadingOut]:
    with session() as db:
        query = select(DispenseRecord).where(DispenseRecord.station_id == station_id)
        effective_at = func.coalesce(DispenseRecord.finished_at, DispenseRecord.started_at)
        if since is not None:
            stamp = since if since.tzinfo is not None else since.replace(tzinfo=timezone.utc)
            query = query.where(effective_at >= stamp)
        if until is not None:
            stamp_until = until if until.tzinfo is not None else until.replace(tzinfo=timezone.utc)
            query = query.where(DispenseRecord.started_at < stamp_until, effective_at < stamp_until)
        rows = list(db.scalars(query.order_by(DispenseRecord.started_at.desc()).limit(limit)).all())
    return [
        build_dispense_out(
            record_id=row.id,
            station_id=row.station_id,
            tank_id=row.tank_id,
            dispenser_id=row.dispenser_id,
            volume_liters=row.volume_liters,
            started_at=row.started_at,
            finished_at=row.finished_at,
            external_txn_id=row.external_txn_id,
            raw_payload=row.raw_payload,
        )
        for row in rows
    ]


def list_receipt_volume(station_id: UUID, *, since: datetime, until: datetime) -> float:
    since_utc = since if since.tzinfo is not None else since.replace(tzinfo=timezone.utc)
    until_utc = until if until.tzinfo is not None else until.replace(tzinfo=timezone.utc)
    with session() as db:
        total = db.scalar(
            select(func.coalesce(func.sum(ReceiptRecord.volume_liters), 0.0)).where(
                ReceiptRecord.station_id == station_id,
                ReceiptRecord.recorded_at >= since_utc,
                ReceiptRecord.recorded_at < until_utc,
            )
        )
    return round(float(total or 0.0), 3)
