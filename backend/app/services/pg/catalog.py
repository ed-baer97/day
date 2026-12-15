"""PostgreSQL-адаптер каталога АГЗС, резервуаров и газовозов."""

from __future__ import annotations

import secrets
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.domain.calibration import LevelCalibration
from app.domain.entities import StationCard, TankDevice, TruckCard
from app.domain.errors import ConflictError, NotFoundError
from app.domain.tank_book import build_tank_ingest_state, recompute_tank_book
from app.models.station import LevelSource, Station, Tank
from app.models.truck import Truck
from app.schemas.ingest import TankIngestState
from app.schemas.station import TankOut
from app.services.account_helpers import (
    build_tank_out,
    clean_optional_text,
    require_columns_count,
    require_columns_mode,
    require_non_empty,
    require_truck_status,
    state_to_schema,
)
from app.services.pg.common import commit_or_conflict as _commit_or_conflict, session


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
        columns_count=(
            getattr(row, "columns_count", None) if getattr(row, "columns_count", None) is not None else 2
        ),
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
            tank_code=row.code,
            capacity_liters=row.capacity_liters,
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


def list_all_stations_with_overview() -> list[
    tuple[StationCard, list[tuple[TankDevice, TankIngestState | None]]]
]:
    """Пакетно загружает все АГЗС (включая скрытые) и их резервуары для кабинета администратора."""
    with session() as db:
        stmt = select(Station).options(selectinload(Station.tanks)).order_by(Station.code)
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
            select(Station).where(Station.id == station_id).options(selectinload(Station.tanks))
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
