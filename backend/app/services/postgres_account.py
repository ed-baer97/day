"""Учёт станций, резервуаров, газовозов и телеметрии в PostgreSQL.

Включается ACCOUNT_STORE=postgres. Поддерживает:
- пакетную выборку станций с резервуарами за 1 SQL-запрос (selectinload, без N+1);
- строковую блокировку (SELECT ... FOR UPDATE) резервуаров при параллельном приёме пакетов;
- персистентную идемпотентность отпусков (dispense_records) и приёмок (receipt_records) в БД.
"""

from __future__ import annotations

import secrets
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.domain.balance import (
    as_utc,
    infer_receipt_liters,
    sensor_band_liters,
)
from app.domain.calibration import LevelCalibration
from app.domain.entities import (
    StationCard,
    TankDevice,
    TruckCard,
)
from app.domain.errors import ConflictError, NotFoundError
from app.domain.policy import SENSOR_POLL_SECONDS as DEFAULT_SENSOR_POLL_SECONDS
from app.domain.tank_book import (
    apply_calibration_update,
    apply_dispense_volume,
    apply_level_reading,
    apply_receipt_volume,
    build_ingest_ack,
    build_tank_ingest_state,
    recompute_tank_book,
    take_sensor_alert,
)
from app.models.dispenser import DispenseRecord, ReceiptRecord
from app.models.event import DiscrepancyEvent
from app.models.station import LevelReading, LevelSource, Station, Tank
from app.models.truck import Truck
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
from app.schemas.station import DispenseReadingOut, LevelBucketOut, StationLevelSeriesOut, TankLevelSeriesOut, TankOut
from app.services.account_helpers import (
    ack_to_schema,
    batch_counts,
    build_dispense_out,
    build_tank_out,
    clean_optional_text,
    dispense_event_key,
    level_event_key,
    receipt_event_key,
    require_calibration_points,
    require_columns_count,
    require_columns_mode,
    require_non_empty,
    require_station_and_tank,
    require_truck_status,
    state_to_schema,
)
from app.services.pg.balance import (  # noqa: F401
    get_discrepancy_event,
    list_balance_snapshots,
    list_discrepancy_events,
    record_reconcile,
    resolve_discrepancy_event,
)
from app.services.pg.batches import (  # noqa: F401
    add_batch_event,
    create_batch,
    get_batch_by_code,
    get_batch_by_id,
    import_batches_snapshot,
    list_batches,
    update_batch_status,
)
from app.services.pg.common import commit_or_conflict as _commit_or_conflict, session
from app.services.pg.shifts import (  # noqa: F401
    close_shift,
    get_open_shift,
    get_shift,
    list_shifts,
    open_shift,
)
from app.services.pg.snapshot import import_memory_snapshot  # noqa: F401
from app.services.pg.users import (  # noqa: F401
    authenticate_station_user,
    create_owner_account,
    create_station_cashier,
    create_station_user,
    delete_owner_account,
    delete_station_cashier,
    detach_station_user,
    has_owner,
    list_all_owners,
    list_cashiers_for_stations,
    list_station_cashiers,
    list_station_users,
    update_owner_account,
    update_station_cashier,
)


def _lock_tanks_in_order(db: Session, tank_ids: list[UUID | None]) -> None:
    ordered = sorted({tid for tid in tank_ids if tid is not None})
    if ordered and hasattr(db, "scalars"):
        db.scalars(select(Tank).where(Tank.id.in_(ordered)).order_by(Tank.id).with_for_update()).all()


def _card(row: Station) -> StationCard:
    return StationCard(
        id=row.id,
        code=row.code,
        name=row.name,
        address=row.address,
        lat=row.lat,
        lon=row.lon,
        is_active=row.is_active,
        columns_mode=getattr(row, "columns_mode", None) or "none",
        columns_count=getattr(row, "columns_count", None) if getattr(row, "columns_count", None) is not None else 2,
    )


def _truck_card(row: Truck) -> TruckCard:
    return TruckCard(
        id=row.id,
        plate_number=row.plate_number,
        capacity_liters=row.capacity_liters,
        carrier_name=row.carrier_name,
        status=row.status,
        lat=row.lat,
        lon=row.lon,
    )


def _device(row: Tank) -> TankDevice:
    return TankDevice(
        station_id=row.station_id,
        tank_id=row.id,
        code=row.code,
        capacity_liters=row.capacity_liters,
        token=row.ingest_token or "",
    )


def _tank_out(row: Tank) -> TankOut:
    return build_tank_out(
        tank_id=row.id,
        code=row.code,
        capacity_liters=row.capacity_liters,
        actual_remainder_liters=row.actual_remainder_liters,
        calculated_remainder_liters=row.calculated_remainder_liters,
        last_measured_at=row.last_measured_at,
        has_electronic_sensor=row.has_electronic_sensor,
        level_source=row.level_source.value,
    )


def _calibration(row: Tank) -> LevelCalibration | None:
    if None in (row.cal_low_volts, row.cal_low_percent, row.cal_high_volts, row.cal_high_percent):
        return None
    return LevelCalibration(
        capacity_liters=row.capacity_liters,
        low_volts=float(row.cal_low_volts),
        low_percent=float(row.cal_low_percent),
        high_volts=float(row.cal_high_volts),
        high_percent=float(row.cal_high_percent),
    )


def _state(row: Tank) -> TankIngestState:
    cal = _calibration(row)
    return state_to_schema(
        build_tank_ingest_state(
            row,
            station_id=row.station_id,
            tank_id=row.id,
            calibrated=cal is not None,
            calibration=cal,
        )
    )


def list_stations() -> list[StationCard]:
    with session() as db:
        rows = db.scalars(select(Station).order_by(Station.code)).all()
        return [_card(row) for row in rows]


def list_active_stations_with_tanks() -> list[tuple[StationCard, list[TankOut]]]:
    """Пакетно загружает все активные станции вместе с их резервуарами за 1 SQL-запрос (selectinload)."""
    with session() as db:
        stmt = (
            select(Station)
            .where(Station.is_active.is_(True))
            .options(selectinload(Station.tanks))
            .order_by(Station.code)
        )
        stations = db.scalars(stmt).all()
        result: list[tuple[StationCard, list[TankOut]]] = []
        for st in stations:
            sorted_tanks = sorted(st.tanks, key=lambda item: item.code)
            result.append((_card(st), [_tank_out(t) for t in sorted_tanks]))
        return result


def list_all_stations_with_overview() -> list[tuple[StationCard, list[tuple[TankDevice, TankIngestState | None]]]]:
    """Пакетно загружает все АГЗС (включая скрытые) и их резервуары для кабинета администратора."""
    with session() as db:
        stmt = (
            select(Station)
            .options(selectinload(Station.tanks))
            .order_by(Station.code)
        )
        stations = db.scalars(stmt).all()
        result: list[tuple[StationCard, list[tuple[TankDevice, TankIngestState | None]]]] = []
        for st in stations:
            sorted_tanks = sorted(st.tanks, key=lambda item: item.code)
            pairs = [(_device(t), _state(t)) for t in sorted_tanks]
            result.append((_card(st), pairs))
        return result


def get_station(station_id: UUID) -> StationCard:
    with session() as db:
        row = db.get(Station, station_id)
        if row is None:
            raise NotFoundError("Station not found")
        return _card(row)


def create_station(
    *,
    code: str,
    name: str,
    address: str | None,
    lat: float,
    lon: float,
    is_active: bool,
    columns_mode: str = "none",
    columns_count: int = 2,
) -> StationCard:
    cleaned_code = require_non_empty(code, "код заправки")
    cleaned_name = require_non_empty(name, "название заправки")
    valid_mode = require_columns_mode(columns_mode)
    valid_count = require_columns_count(columns_count)
    with session() as db:
        if db.scalar(select(Station).where(Station.code == cleaned_code)):
            raise ConflictError("заправка с таким кодом уже есть")
        row = Station(
            id=uuid4(),
            code=cleaned_code,
            name=cleaned_name,
            address=clean_optional_text(address),
            lat=lat,
            lon=lon,
            is_active=is_active,
            columns_mode=valid_mode,
            columns_count=valid_count,
        )
        db.add(row)
        _commit_or_conflict(db, "заправка с таким кодом уже есть")
        db.refresh(row)
        return _card(row)


def update_station(
    station_id: UUID,
    *,
    code: str | None = None,
    name: str | None = None,
    address: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
    is_active: bool | None = None,
    columns_mode: str | None = None,
    columns_count: int | None = None,
    address_set: bool = False,
) -> StationCard:
    with session() as db:
        row = db.get(Station, station_id)
        if row is None:
            raise NotFoundError("Station not found")
        if code is not None:
            cleaned = require_non_empty(code, "код заправки")
            other = db.scalar(select(Station).where(Station.code == cleaned, Station.id != station_id))
            if other is not None:
                raise ConflictError("заправка с таким кодом уже есть")
            row.code = cleaned
        if name is not None:
            row.name = require_non_empty(name, "название заправки")
        if address_set:
            row.address = clean_optional_text(address)
        if lat is not None:
            row.lat = lat
        if lon is not None:
            row.lon = lon
        if is_active is not None:
            row.is_active = is_active
        if columns_mode is not None:
            row.columns_mode = require_columns_mode(columns_mode)
        if columns_count is not None:
            row.columns_count = require_columns_count(columns_count)
        _commit_or_conflict(db, "заправка с таким кодом уже есть")
        db.refresh(row)
        return _card(row)


def delete_station(station_id: UUID) -> list[UUID]:
    with session() as db:
        row = db.scalar(
            select(Station)
            .where(Station.id == station_id)
            .options(selectinload(Station.tanks))
        )
        if row is None:
            raise NotFoundError("Station not found")
        tank_ids = [tank.id for tank in row.tanks]
        db.delete(row)
        db.commit()
        return tank_ids


def list_trucks() -> list[TruckCard]:
    with session() as db:
        rows = db.scalars(select(Truck).order_by(Truck.plate_number)).all()
        return [_truck_card(row) for row in rows]


def get_truck(truck_id: UUID) -> TruckCard:
    with session() as db:
        row = db.get(Truck, truck_id)
        if row is None:
            raise NotFoundError("Truck not found")
        return _truck_card(row)


def create_truck(
    *,
    plate_number: str,
    capacity_liters: float,
    carrier_name: str | None,
    status: str,
    lat: float | None,
    lon: float | None,
) -> TruckCard:
    plate = require_non_empty(plate_number, "номер газовоза")
    valid_status = require_truck_status(status)
    with session() as db:
        if db.scalar(select(Truck).where(Truck.plate_number == plate)):
            raise ConflictError("газовоз с таким номером уже есть")
        row = Truck(
            id=uuid4(),
            plate_number=plate,
            capacity_liters=capacity_liters,
            carrier_name=clean_optional_text(carrier_name),
            status=valid_status,
            lat=lat,
            lon=lon,
        )
        db.add(row)
        _commit_or_conflict(db, "газовоз с таким номером уже есть")
        db.refresh(row)
        return _truck_card(row)


def update_truck(
    truck_id: UUID,
    *,
    plate_number: str | None = None,
    capacity_liters: float | None = None,
    carrier_name: str | None = None,
    status: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
    carrier_set: bool = False,
    lat_set: bool = False,
    lon_set: bool = False,
) -> TruckCard:
    with session() as db:
        row = db.get(Truck, truck_id)
        if row is None:
            raise NotFoundError("Truck not found")
        if plate_number is not None:
            plate = require_non_empty(plate_number, "номер газовоза")
            other = db.scalar(select(Truck).where(Truck.plate_number == plate, Truck.id != truck_id))
            if other is not None:
                raise ConflictError("газовоз с таким номером уже есть")
            row.plate_number = plate
        if capacity_liters is not None:
            row.capacity_liters = capacity_liters
        if carrier_set:
            row.carrier_name = clean_optional_text(carrier_name)
        if status is not None:
            row.status = require_truck_status(status)
        if lat_set:
            row.lat = lat
        if lon_set:
            row.lon = lon
        _commit_or_conflict(db, "газовоз с таким номером уже есть")
        db.refresh(row)
        return _truck_card(row)


def delete_truck(truck_id: UUID) -> None:
    with session() as db:
        row = db.get(Truck, truck_id)
        if row is None:
            raise NotFoundError("Truck not found")
        db.delete(row)
        db.commit()


def list_tank_devices(station_id: UUID) -> list[TankDevice]:
    with session() as db:
        rows = db.scalars(select(Tank).where(Tank.station_id == station_id).order_by(Tank.code)).all()
        return [_device(row) for row in rows]


def list_station_tanks_out(station_id: UUID) -> list[TankOut]:
    """Возвращает все резервуары станции с фактическим и расчётным остатком за 1 SQL-запрос."""
    with session() as db:
        rows = db.scalars(select(Tank).where(Tank.station_id == station_id).order_by(Tank.code)).all()
        return [_tank_out(row) for row in rows]


def get_tank_device(station_id: UUID, tank_id: UUID) -> TankDevice:
    with session() as db:
        row = db.get(Tank, tank_id)
        if row is None or row.station_id != station_id:
            raise NotFoundError("резервуар не найден")
        return _device(row)


def tank_by_token(token: str | None) -> TankDevice | None:
    if not token:
        return None
    with session() as db:
        row = db.scalar(select(Tank).where(Tank.ingest_token == token))
        return None if row is None else _device(row)


def register_tank(station_id: UUID, code: str, capacity_liters: float) -> TankDevice:
    cleaned = require_non_empty(code, "код резервуара")
    with session() as db:
        if db.get(Station, station_id) is None:
            raise NotFoundError("Station not found")
        exists = db.scalar(select(Tank).where(Tank.station_id == station_id, Tank.code == cleaned))
        if exists is not None:
            raise ConflictError("резервуар с таким кодом уже есть")
        row = Tank(
            id=uuid4(),
            station_id=station_id,
            code=cleaned,
            capacity_liters=capacity_liters,
            has_electronic_sensor=True,
            level_source=LevelSource.electronic,
            ingest_token=secrets.token_urlsafe(24),
            receipts_liters=0.0,
            dispense_liters=0.0,
            pending_dispense_liters=0.0,
            pending_receipt_liters=0.0,
        )
        db.add(row)
        _commit_or_conflict(db, "резервуар с таким кодом уже есть")
        db.refresh(row)
        return _device(row)


def update_tank_device(
    station_id: UUID,
    tank_id: UUID,
    *,
    code: str | None = None,
    capacity_liters: float | None = None,
) -> TankDevice:
    with session() as db:
        row = db.scalar(
            select(Tank).where(Tank.id == tank_id, Tank.station_id == station_id).with_for_update()
        )
        if row is None:
            raise NotFoundError("резервуар не найден")
        if code is not None:
            cleaned = require_non_empty(code, "код резервуара")
            other = db.scalar(
                select(Tank).where(Tank.station_id == station_id, Tank.code == cleaned, Tank.id != tank_id)
            )
            if other is not None:
                raise ConflictError("резервуар с таким кодом уже есть")
            row.code = cleaned
        if capacity_liters is not None:
            row.capacity_liters = capacity_liters
            recompute_tank_book(row, capacity_liters=capacity_liters)
        _commit_or_conflict(db, "резервуар с таким кодом уже есть")
        db.refresh(row)
        return _device(row)


def delete_tank_device(station_id: UUID, tank_id: UUID) -> None:
    with session() as db:
        row = db.get(Tank, tank_id)
        if row is None or row.station_id != station_id:
            raise NotFoundError("резервуар не найден")
        db.delete(row)
        db.commit()


def rotate_tank_token(station_id: UUID, tank_id: UUID) -> TankDevice:
    with session() as db:
        row = db.get(Tank, tank_id)
        if row is None or row.station_id != station_id:
            raise NotFoundError("резервуар не найден")
        row.ingest_token = secrets.token_urlsafe(24)
        db.commit()
        db.refresh(row)
        return _device(row)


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
        return ack_to_schema(build_ingest_ack(row, message="duplicate", duplicate=True, entity_id=existing.id))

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
        return ack_to_schema(build_ingest_ack(row, message="duplicate", duplicate=True, entity_id=existing.id))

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
    with session() as db:
        try:
            return _commit(db, _accept_level(db, body))
        except Exception:
            db.rollback()
            raise


def accept_dispense(body: DispenseIngest) -> IngestAck:
    with session() as db:
        try:
            return _commit(db, _accept_dispense(db, body))
        except Exception:
            db.rollback()
            raise


def accept_dispenses_batch(items: list[DispenseIngest]) -> DispenseBatchAck:
    """Один commit на пакет. Ошибка посередине откатывает уже принятые строки пакета."""
    with session() as db:
        results: list[IngestAck] = []
        try:
            _lock_tanks_in_order(db, [item.tank_id for item in items])
            for item in items:
                results.append(_accept_dispense(db, item))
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
    with session() as db:
        results: list[IngestAck] = []
        try:
            _lock_tanks_in_order(db, [item.tank_id for item in items])
            for item in items:
                results.append(_accept_level(db, item))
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
            return ack_to_schema(build_ingest_ack(row, message="duplicate", duplicate=True, entity_id=existing.id))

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
                buckets=[LevelBucketOut(start=start, liters=liters) for start, liters in bucket_map.items()],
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
