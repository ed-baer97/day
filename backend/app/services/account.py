"""Порт учёта и общая сервисная оркестрация над адаптерами (memory / postgres)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from uuid import UUID

from app.config import get_settings
from app.domain.calibration import remainder_fill_percent
from app.domain.entities import (
    ShiftTankSnapshot,
    StationCard,
    StationOwner,
    StationShift,
    TankDevice,
    TruckCard,
)
from app.domain.errors import ConflictError, NotFoundError, ValidationError
from app.domain.shifts import (
    ShiftDispenseSample,
    compute_shift_balance,
    summarize_shift_columns,
)
from app.schemas.ingest import (
    CalibrationIn,
    DispenseBatchAck,
    DispenseIngest,
    EdgeFleetSummaryOut,
    EdgeHeartbeatAck,
    EdgeHeartbeatIn,
    EdgeReleaseManifest,
    EdgeReleaseOut,
    IngestAck,
    LevelBatchAck,
    LevelIngest,
    ReceiptIngest,
    TankIngestState,
)
from app.schemas.station import DispenseReadingOut, TankOut
from app.services import account_mode
from app.services.account_helpers import (
    clean_optional_text,
    clean_owner_username,
    gps_event_key,
    is_gps_seen,
    parse_iso_utc,
    remember_gps,
    require_calibration_points,
    require_columns_count,
    require_columns_mode,
    require_non_empty,
    require_station_and_tank,
    require_truck_status,
)
from app.services.board_cache import invalidate_public_board_cache
from app.services.session_revocation import invalidate_user_sessions

TankDeletedHook = Callable[[UUID], None]
CalibrationHook = Callable[[UUID], bool]

_TANK_DELETED_HOOKS: list[TankDeletedHook] = []
_CALIBRATION_HOOKS: list[CalibrationHook] = []


def register_tank_deleted_hook(hook: TankDeletedHook) -> None:
    if hook not in _TANK_DELETED_HOOKS:
        _TANK_DELETED_HOOKS.append(hook)


def register_calibration_hook(hook: CalibrationHook) -> None:
    if hook not in _CALIBRATION_HOOKS:
        _CALIBRATION_HOOKS.append(hook)


def _notify_tank_deleted(tank_id: UUID) -> None:
    for hook in _TANK_DELETED_HOOKS:
        hook(tank_id)


def _notify_calibrated(tank_id: UUID) -> bool:
    applied = False
    for hook in _CALIBRATION_HOOKS:
        if hook(tank_id):
            applied = True
    return applied


def backend() -> Any:
    if account_mode.use_postgres():
        from app.services import postgres_account

        return postgres_account
    from app.services import memory_account

    return memory_account


def list_stations() -> list[StationCard]:
    return backend().list_stations()


def get_station(station_id: UUID) -> StationCard:
    return backend().get_station(station_id)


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
    station = backend().create_station(
        code=cleaned_code,
        name=cleaned_name,
        address=clean_optional_text(address),
        lat=lat,
        lon=lon,
        is_active=is_active,
        columns_mode=valid_mode,
        columns_count=valid_count,
    )
    invalidate_public_board_cache()
    return station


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
    cleaned_code = None if code is None else require_non_empty(code, "код заправки")
    cleaned_name = None if name is None else require_non_empty(name, "название заправки")
    valid_mode = None if columns_mode is None else require_columns_mode(columns_mode)
    valid_count = None if columns_count is None else require_columns_count(columns_count)
    station = backend().update_station(
        station_id,
        code=cleaned_code,
        name=cleaned_name,
        address=clean_optional_text(address) if address_set else None,
        lat=lat,
        lon=lon,
        is_active=is_active,
        columns_mode=valid_mode,
        columns_count=valid_count,
        address_set=address_set,
    )
    invalidate_public_board_cache()
    return station


def delete_station(station_id: UUID) -> None:
    affected_users: set[str] = set()
    store = backend()
    try:
        affected_users.update(u.username for u in store.list_station_users(station_id))
    except NotFoundError:
        pass
    try:
        affected_users.update(u.username for u in store.list_station_cashiers(station_id))
    except NotFoundError:
        pass
    deleted_tank_ids = store.delete_station(station_id) or []
    for username in affected_users:
        invalidate_user_sessions(username)
    for tank_id in deleted_tank_ids:
        _notify_tank_deleted(tank_id)
    invalidate_public_board_cache()


def list_trucks() -> list[TruckCard]:
    return backend().list_trucks()


def get_truck(truck_id: UUID) -> TruckCard:
    return backend().get_truck(truck_id)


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
    return backend().create_truck(
        plate_number=plate,
        capacity_liters=capacity_liters,
        carrier_name=clean_optional_text(carrier_name),
        status=valid_status,
        lat=lat,
        lon=lon,
    )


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
    plate = None if plate_number is None else require_non_empty(plate_number, "номер газовоза")
    valid_status = None if status is None else require_truck_status(status)
    return backend().update_truck(
        truck_id,
        plate_number=plate,
        capacity_liters=capacity_liters,
        carrier_name=clean_optional_text(carrier_name) if carrier_set else None,
        status=valid_status,
        lat=lat,
        lon=lon,
        carrier_set=carrier_set,
        lat_set=lat_set,
        lon_set=lon_set,
    )


def delete_truck(truck_id: UUID) -> None:
    backend().delete_truck(truck_id)


def record_truck_position(
    truck_id: UUID,
    *,
    lat: float,
    lon: float,
    recorded_at: datetime,
    source_event_id: str | None,
) -> IngestAck:
    """Пишет координату газовоза. Повтор того же ключа в этом процессе координату не двигает."""
    key = gps_event_key(truck_id, recorded_at, source_event_id)
    if is_gps_seen(key):
        return IngestAck(accepted=True, message="duplicate", duplicate=True, entity_id=truck_id)
    backend().update_truck(truck_id, lat=lat, lon=lon, lat_set=True, lon_set=True)
    remember_gps(key)
    return IngestAck(accepted=True, message="gps accepted", entity_id=truck_id)


def list_active_stations_with_tanks() -> list[tuple[StationCard, list[TankOut]]]:
    return backend().list_active_stations_with_tanks()


def list_all_stations_with_overview() -> list[tuple[StationCard, list[tuple[TankDevice, TankIngestState | None]]]]:
    return backend().list_all_stations_with_overview()


def rotate_tank_token(station_id: UUID, tank_id: UUID) -> TankDevice:
    return backend().rotate_tank_token(station_id, tank_id)


def list_tank_devices(station_id: UUID) -> list[TankDevice]:
    from app.services.demo_live_stations import demo_device

    rows = backend().list_tank_devices(station_id)
    if rows:
        return rows
    device = demo_device(station_id)
    return [device] if device is not None else rows


def list_station_tanks_out(station_id: UUID) -> list[TankOut]:
    from app.services.demo_live_stations import overlay_tank_out

    return overlay_tank_out(station_id, backend().list_station_tanks_out(station_id))


def get_tank_device(station_id: UUID, tank_id: UUID) -> TankDevice:
    from app.services.demo_live_stations import demo_device_by_id

    device = demo_device_by_id(station_id, tank_id)
    if device is not None:
        return device
    return backend().get_tank_device(station_id, tank_id)


def tank_by_token(token: str | None) -> TankDevice | None:
    return backend().tank_by_token(token)


def register_tank(station_id: UUID, code: str, capacity_liters: float) -> TankDevice:
    cleaned = require_non_empty(code, "код резервуара")
    store = backend()
    store.get_station(station_id)
    device = store.register_tank(station_id, cleaned, capacity_liters)
    invalidate_public_board_cache()
    return device


def update_tank_device(station_id: UUID, tank_id: UUID, **kwargs) -> TankDevice:
    if kwargs.get("code") is not None:
        kwargs["code"] = require_non_empty(str(kwargs["code"]), "код резервуара")
    device = backend().update_tank_device(station_id, tank_id, **kwargs)
    invalidate_public_board_cache()
    return device


def delete_tank_device(station_id: UUID, tank_id: UUID) -> None:
    backend().delete_tank_device(station_id, tank_id)
    _notify_tank_deleted(tank_id)
    invalidate_public_board_cache()


def has_calibration(station_id: UUID, tank_id: UUID) -> bool:
    return backend().has_calibration(station_id, tank_id)


def set_calibration(body: CalibrationIn) -> TankIngestState:
    station_id, tank_id = require_station_and_tank(body.station_id, body.tank_id, "укажите резервуар")
    require_calibration_points(body.low_volts, body.high_volts, body.low_percent, body.high_percent)
    store = backend()
    state = store.set_calibration(body.model_copy(update={"station_id": station_id, "tank_id": tank_id}))
    invalidate_public_board_cache()
    if _notify_calibrated(tank_id):
        invalidate_public_board_cache()
        try:
            state = store.tank_state(tank_id)
        except NotFoundError:
            pass
    return state


def tank_remainder(tank_id: UUID) -> tuple[float | None, datetime | None]:
    return backend().tank_remainder(tank_id)


def tank_state(tank_id: UUID) -> TankIngestState:
    return backend().tank_state(tank_id)


def accept_level(body: LevelIngest) -> IngestAck:
    require_station_and_tank(body.station_id, body.tank_id)
    ack = backend().accept_level(body)
    if not ack.duplicate and ack.message != "level unchanged":
        invalidate_public_board_cache()
    return ack


def accept_levels_batch(items: list[LevelIngest]) -> LevelBatchAck:
    for item in items:
        require_station_and_tank(item.station_id, item.tank_id)
    ack = backend().accept_levels_batch(items)
    if any((not r.duplicate and r.message != "level unchanged") for r in ack.results):
        invalidate_public_board_cache()
    return ack


def accept_dispense(body: DispenseIngest) -> IngestAck:
    ack = backend().accept_dispense(body)
    if not ack.duplicate:
        invalidate_public_board_cache()
    return ack


def accept_dispenses_batch(items: list[DispenseIngest]) -> DispenseBatchAck:
    ack = backend().accept_dispenses_batch(items)
    if ack.accepted_count > 0:
        invalidate_public_board_cache()
    return ack


def accept_receipt(body: ReceiptIngest) -> IngestAck:
    require_station_and_tank(body.station_id, body.tank_id)
    ack = backend().accept_receipt(body)
    if not ack.duplicate:
        invalidate_public_board_cache()
    return ack


def bind_calibration(body: CalibrationIn, token: str | None = None) -> CalibrationIn:
    del token
    station_id, tank_id = require_station_and_tank(body.station_id, body.tank_id)
    try:
        card = backend().get_tank_device(station_id, tank_id)
        return body.model_copy(
            update={
                "station_id": card.station_id,
                "tank_id": card.tank_id,
                "capacity_liters": card.capacity_liters,
            }
        )
    except NotFoundError:
        pass
    if body.capacity_liters is None:
        raise ValidationError("укажите объём резервуара на карточке")
    return body


def list_station_users(station_id: UUID) -> list[StationOwner]:
    store = backend()
    store.get_station(station_id)
    return store.list_station_users(station_id)


def create_station_user(station_id: UUID, username: str, password: str) -> StationOwner:
    cleaned = clean_owner_username(
        username,
        get_settings().admin_username,
        empty_detail="укажите логин владельца",
    )
    store = backend()
    store.get_station(station_id)
    return store.create_station_user(station_id, cleaned, password)


def authenticate_station_user(username: str, password: str) -> StationOwner | None:
    return backend().authenticate_station_user(username, password)


def has_owner(username: str) -> bool:
    return backend().has_owner(username)


def list_all_owners() -> list[StationOwner]:
    return backend().list_all_owners()


def create_owner_account(username: str, password: str, station_ids: list[UUID]) -> StationOwner:
    return backend().create_owner_account(username, password, station_ids)


def update_owner_account(
    username: str,
    *,
    station_ids: list[UUID] | None = None,
    password: str | None = None,
) -> StationOwner:
    owner = backend().update_owner_account(username, station_ids=station_ids, password=password)
    invalidate_user_sessions(username)
    return owner


def detach_station_user(station_id: UUID, username: str) -> None:
    backend().detach_station_user(station_id, username)
    invalidate_user_sessions(username)


def delete_owner_account(username: str) -> None:
    backend().delete_owner_account(username)
    invalidate_user_sessions(username)


def list_station_cashiers(station_id: UUID) -> list[StationOwner]:
    store = backend()
    store.get_station(station_id)
    return store.list_station_cashiers(station_id)


def list_cashiers_for_stations(station_ids: list[UUID] | None = None) -> list[StationOwner]:
    return backend().list_cashiers_for_stations(station_ids)


def create_station_cashier(station_id: UUID, username: str, password: str) -> StationOwner:
    store = backend()
    store.get_station(station_id)
    return store.create_station_cashier(station_id, username, password)


def update_station_cashier(
    station_id: UUID,
    username: str,
    *,
    password: str | None = None,
    new_station_id: UUID | None = None,
) -> StationOwner:
    store = backend()
    store.get_station(station_id)
    if new_station_id is not None:
        store.get_station(new_station_id)
    updated = store.update_station_cashier(
        station_id,
        username,
        password=password,
        new_station_id=new_station_id,
    )
    invalidate_user_sessions(username)
    return updated


def delete_station_cashier(station_id: UUID, username: str) -> None:
    store = backend()
    store.get_station(station_id)
    store.delete_station_cashier(station_id, username)
    invalidate_user_sessions(username)


def list_level_readings(station_id: UUID, tank_id: UUID, **kwargs):
    from app.services.demo_live_stations import demo_readings

    demo = demo_readings(station_id, tank_id, **kwargs)
    if demo is not None:
        return demo
    return backend().list_level_readings(station_id, tank_id, **kwargs)


def list_level_series(station_ids: list[UUID], **kwargs):
    from app.services.demo_live_stations import overlay_level_series

    rows = backend().list_level_series(station_ids, **kwargs)
    return overlay_level_series(rows, station_ids, **kwargs)


def list_dispense_records(station_id: UUID, **kwargs):
    return backend().list_dispense_records(station_id, **kwargs)


def list_receipt_volume(station_id: UUID, *, since: datetime, until: datetime) -> float:
    return backend().list_receipt_volume(station_id, since=since, until=until)


def _snapshot_station_tanks(station_id: UUID) -> tuple[list[ShiftTankSnapshot], float | None]:
    tanks = list_station_tanks_out(station_id)
    snapshots = [
        ShiftTankSnapshot(
            tank_id=tank.id,
            code=tank.code,
            capacity_liters=tank.capacity_liters,
            remainder_liters=tank.actual_remainder_liters,
            fill_percent=remainder_fill_percent(tank.actual_remainder_liters, tank.capacity_liters),
            measured_at=tank.last_measured_at,
        )
        for tank in tanks
    ]
    known = [tank.actual_remainder_liters for tank in tanks if tank.actual_remainder_liters is not None]
    total = round(sum(known), 3) if known else None
    return snapshots, total


def _to_dispense_samples(rows: list[DispenseReadingOut], fallback_at: datetime) -> list[ShiftDispenseSample]:
    samples: list[ShiftDispenseSample] = []
    for row in rows:
        occurred = parse_iso_utc(row.finished_at or row.started_at) or fallback_at
        pump_address = row.pump_address if row.pump_address is not None else 1
        samples.append(
            ShiftDispenseSample(
                pump_address=pump_address,
                volume_liters=row.volume_liters,
                price_kzt_per_liter=row.price_kzt_per_liter,
                occurred_at=occurred,
            )
        )
    return samples


def _hydrate_open_shift(
    station: StationCard,
    shift: StationShift,
    now: datetime,
) -> tuple[StationShift, list[DispenseReadingOut]]:
    current_tanks, current_total = _snapshot_station_tanks(station.id)
    dispenses = list_dispense_records(
        station.id,
        since=shift.opened_at,
        until=now,
        limit=5000,
    )
    receipts = list_receipt_volume(station.id, since=shift.opened_at, until=now)
    columns, dispensed_liters, dispense_count, total_amount = summarize_shift_columns(
        _to_dispense_samples(dispenses, now),
        station.columns_count,
    )
    tank_delta, discrepancy = compute_shift_balance(
        shift.opening_tank_liters,
        current_total,
        receipts,
        dispensed_liters,
    )
    hydrated = StationShift(
        id=shift.id,
        station_id=shift.station_id,
        status=shift.status,
        opened_by=shift.opened_by,
        opened_at=shift.opened_at,
        closed_by=shift.closed_by,
        closed_at=shift.closed_at,
        opening_tank_liters=shift.opening_tank_liters,
        closing_tank_liters=current_total,
        opening_tanks=shift.opening_tanks,
        closing_tanks=current_tanks,
        receipts_liters=receipts,
        dispensed_liters=dispensed_liters,
        dispense_count=dispense_count,
        total_amount_kzt=total_amount,
        columns=columns,
        tank_delta_liters=tank_delta,
        discrepancy_liters=discrepancy,
        note=shift.note,
    )
    return hydrated, dispenses


def open_station_shift(
    station_id: UUID,
    *,
    username: str,
    note: str | None = None,
) -> tuple[StationShift, list[DispenseReadingOut]]:
    station = get_station(station_id)
    now = datetime.now(timezone.utc)
    opening_tanks, opening_total = _snapshot_station_tanks(station_id)
    created = backend().open_shift(
        station_id,
        opened_by=username,
        opened_at=now,
        opening_tank_liters=opening_total,
        opening_tanks=opening_tanks,
        note=note,
    )
    return _hydrate_open_shift(station, created, now)


def close_station_shift(
    station_id: UUID,
    shift_id: UUID,
    *,
    username: str,
    note: str | None = None,
) -> tuple[StationShift, list[DispenseReadingOut]]:
    station = get_station(station_id)
    store = backend()
    existing = store.get_shift(station_id, shift_id)
    if existing.status != "open":
        raise ConflictError("смена уже закрыта")
    now = datetime.now(timezone.utc)
    closing_tanks, closing_total = _snapshot_station_tanks(station_id)
    dispenses = list_dispense_records(
        station_id,
        since=existing.opened_at,
        until=now,
        limit=5000,
    )
    receipts = list_receipt_volume(station_id, since=existing.opened_at, until=now)
    columns, dispensed_liters, dispense_count, total_amount = summarize_shift_columns(
        _to_dispense_samples(dispenses, now),
        station.columns_count,
    )
    tank_delta, discrepancy = compute_shift_balance(
        existing.opening_tank_liters,
        closing_total,
        receipts,
        dispensed_liters,
    )
    closed = store.close_shift(
        station_id,
        shift_id,
        closed_by=username,
        closed_at=now,
        closing_tank_liters=closing_total,
        closing_tanks=closing_tanks,
        receipts_liters=receipts,
        dispensed_liters=dispensed_liters,
        dispense_count=dispense_count,
        total_amount_kzt=total_amount,
        columns=columns,
        tank_delta_liters=tank_delta,
        discrepancy_liters=discrepancy,
        note=note,
    )
    return closed, dispenses


def list_station_shifts(station_id: UUID, *, limit: int = 50) -> list[StationShift]:
    station = get_station(station_id)
    rows = backend().list_shifts(station_id, limit=limit)
    now = datetime.now(timezone.utc)
    result: list[StationShift] = []
    for row in rows:
        if row.status == "open":
            hydrated, _dispenses = _hydrate_open_shift(station, row, now)
            result.append(hydrated)
        else:
            result.append(row)
    return result


def get_current_station_shift(
    station_id: UUID,
) -> tuple[StationShift, list[DispenseReadingOut]] | None:
    station = get_station(station_id)
    current = backend().get_open_shift(station_id)
    if current is None:
        return None
    return _hydrate_open_shift(station, current, datetime.now(timezone.utc))


def get_station_shift_detail(
    station_id: UUID,
    shift_id: UUID,
) -> tuple[StationShift, list[DispenseReadingOut]]:
    station = get_station(station_id)
    shift = backend().get_shift(station_id, shift_id)
    if shift.status == "open":
        return _hydrate_open_shift(station, shift, datetime.now(timezone.utc))
    dispenses = list_dispense_records(
        station_id,
        since=shift.opened_at,
        until=shift.closed_at,
        limit=5000,
    )
    return shift, dispenses


def list_batches(limit: int | None = None) -> list[dict]:
    if limit is None:
        return backend().list_batches()
    return backend().list_batches(limit=limit)


def create_batch(
    *,
    trail_code: str,
    supplier_id: UUID | None,
    factory_id: UUID | None,
    product_grade: str | None,
    density_kg_per_liter: float | None,
    volume_liters: float,
    mass_kg: float | None,
    notes: str | None,
) -> dict:
    return backend().create_batch(
        trail_code=trail_code,
        supplier_id=supplier_id,
        factory_id=factory_id,
        product_grade=product_grade,
        density_kg_per_liter=density_kg_per_liter,
        volume_liters=volume_liters,
        mass_kg=mass_kg,
        notes=notes,
    )


def get_batch_by_code(trail_code: str) -> dict | None:
    return backend().get_batch_by_code(trail_code)


def get_batch_by_id(batch_id: UUID) -> dict | None:
    return backend().get_batch_by_id(batch_id)


def add_batch_event(
    batch_id: UUID,
    *,
    node_type: str,
    title: str,
    description: str | None = None,
    ref_entity_type: str | None = None,
    ref_entity_id: UUID | None = None,
    volume_liters: float | None = None,
    status: str | None = None,
) -> dict:
    return backend().add_batch_event(
        batch_id,
        node_type=node_type,
        title=title,
        description=description,
        ref_entity_type=ref_entity_type,
        ref_entity_id=ref_entity_id,
        volume_liters=volume_liters,
        status=status,
    )


def update_batch_status(batch_id: UUID, status: str, note: str | None = None) -> dict:
    return backend().update_batch_status(batch_id, status, note)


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
    return backend().record_reconcile(
        station_id=station_id,
        tank_id=tank_id,
        period_start=period_start,
        period_end=period_end,
        previous_remainder_liters=previous_remainder_liters,
        receipts_liters=receipts_liters,
        dispense_liters=dispense_liters,
        actual_remainder_liters=actual_remainder_liters,
    )


def list_balance_snapshots(station_id: UUID) -> list[dict]:
    return backend().list_balance_snapshots(station_id)


def list_discrepancy_events(station_id: UUID | None = None, unresolved_only: bool = False) -> list[dict]:
    return backend().list_discrepancy_events(station_id=station_id, unresolved_only=unresolved_only)


def get_discrepancy_event(event_id: UUID) -> dict | None:
    return backend().get_discrepancy_event(event_id)


def resolve_discrepancy_event(event_id: UUID, note: str | None) -> dict | None:
    return backend().resolve_discrepancy_event(event_id, note)


def get_release_for_station(
    channel: str = "stable",
    station_code: str | None = None,
    current_version: str | None = None,
    *,
    outbox_pending: int | None = None,
    record_check: bool = False,
    station_id: UUID | None = None,
) -> EdgeReleaseOut:
    return backend().get_release_for_station(
        channel=channel,
        station_code=station_code,
        current_version=current_version,
        outbox_pending=outbox_pending,
        record_check=record_check,
        station_id=station_id,
    )


def publish_release(
    manifest: EdgeReleaseManifest,
    *,
    canary_stations: list[str] | None = None,
    ring1_stations: list[str] | None = None,
) -> EdgeReleaseManifest:
    return backend().publish_release(
        manifest,
        canary_stations=canary_stations,
        ring1_stations=ring1_stations,
    )


def record_heartbeat(hb: EdgeHeartbeatIn) -> EdgeHeartbeatAck:
    return backend().record_heartbeat(hb)


def fleet_summary() -> EdgeFleetSummaryOut:
    return backend().fleet_summary()


def station_consumption_summary(station_id: UUID) -> dict:
    """Агрегирует расход СУГ за сутки/неделю/месяц и последние отпуски по реальным записям."""
    now = datetime.now(timezone.utc)
    month_since = now - timedelta(days=30)
    week_since = now - timedelta(days=7)
    day_since = now - timedelta(days=1)
    records = list_dispense_records(station_id, since=month_since, until=now, limit=5000)

    day_liters = 0.0
    week_liters = 0.0
    month_liters = 0.0
    sales_day_count = 0
    history: list[dict] = []

    for row in records:
        occurred = parse_iso_utc(row.finished_at or row.started_at)
        vol = float(row.volume_liters or 0.0)
        month_liters += vol
        if occurred is not None:
            if occurred >= week_since:
                week_liters += vol
            if occurred >= day_since:
                day_liters += vol
                sales_day_count += 1
        if len(history) < 20:
            history.append(
                {
                    "kind": "dispense",
                    "volume_liters": round(vol, 3),
                    "at": row.finished_at or row.started_at,
                }
            )

    return {
        "station_id": station_id,
        "day_liters": round(day_liters, 3),
        "week_liters": round(week_liters, 3),
        "month_liters": round(month_liters, 3),
        "sales_day_count": sales_day_count,
        "movement_history": history,
    }


__all__ = [
    "accept_dispense",
    "accept_dispenses_batch",
    "accept_level",
    "accept_levels_batch",
    "accept_receipt",
    "add_batch_event",
    "authenticate_station_user",
    "backend",
    "bind_calibration",
    "close_station_shift",
    "create_batch",
    "create_owner_account",
    "create_station",
    "create_station_cashier",
    "create_station_user",
    "create_truck",
    "delete_owner_account",
    "delete_station",
    "delete_station_cashier",
    "delete_tank_device",
    "delete_truck",
    "detach_station_user",
    "fleet_summary",
    "get_batch_by_code",
    "get_batch_by_id",
    "get_current_station_shift",
    "get_discrepancy_event",
    "get_release_for_station",
    "get_station",
    "get_station_shift_detail",
    "get_tank_device",
    "get_truck",
    "has_calibration",
    "has_owner",
    "list_active_stations_with_tanks",
    "list_all_owners",
    "list_all_stations_with_overview",
    "list_balance_snapshots",
    "list_batches",
    "list_cashiers_for_stations",
    "list_discrepancy_events",
    "list_dispense_records",
    "list_level_readings",
    "list_level_series",
    "list_receipt_volume",
    "list_station_cashiers",
    "list_station_shifts",
    "list_station_tanks_out",
    "list_station_users",
    "list_stations",
    "list_tank_devices",
    "list_trucks",
    "open_station_shift",
    "publish_release",
    "record_heartbeat",
    "record_reconcile",
    "record_truck_position",
    "register_calibration_hook",
    "register_tank",
    "register_tank_deleted_hook",
    "resolve_discrepancy_event",
    "rotate_tank_token",
    "set_calibration",
    "station_consumption_summary",
    "tank_by_token",
    "tank_remainder",
    "tank_state",
    "update_batch_status",
    "update_owner_account",
    "update_station",
    "update_station_cashier",
    "update_tank_device",
    "update_truck",
]
