"""Роутер паспортов АГЗС (/api/v1/stations)."""

from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Response

from app.auth import (
    Principal,
    require_admin,
    require_principal,
    require_station_access,
    require_station_cashier,
)
from app.domain.errors import ValidationError
from app.domain.tank_book import summarize_station_tanks
from app.routers.deps import overview_station_to_out, station_to_out
from app.schemas.station import (
    AdminStationOverviewOut,
    GasEmptyIn,
    GasEmptyOut,
    StationCreate,
    StationDetailOut,
    StationLevelSeriesOut,
    StationOut,
    StationUpdate,
)
from app.services.account import (
    create_station,
    delete_station,
    get_station,
    list_all_stations_with_overview,
    list_level_series,
    list_station_tanks_out,
    list_stations,
    set_station_gas_empty,
    update_station,
)

router = APIRouter(prefix="/stations", tags=["stations"])


@router.get("", response_model=list[StationOut])
def list_station_cards(principal: Principal = Depends(require_principal)) -> list[StationOut]:
    rows = list_stations()
    if not principal.is_admin:
        allowed = set(principal.stations())
        rows = [row for row in rows if row.id in allowed]
    return [station_to_out(station) for station in rows]


@router.get("/level-series", response_model=list[StationLevelSeriesOut])
def station_level_series(
    since: datetime,
    until: datetime,
    bucket: Literal["hour", "day"] = "hour",
    offset_minutes: int = 0,
    principal: Principal = Depends(require_principal),
) -> list[StationLevelSeriesOut]:
    """Последний замер каждого часа или дня по всем доступным АГЗС одним ответом."""
    if offset_minutes < -14 * 60 or offset_minutes > 14 * 60:
        raise ValidationError("сдвиг часового пояса вне диапазона")
    start = since if since.tzinfo is not None else since.replace(tzinfo=timezone.utc)
    end = until if until.tzinfo is not None else until.replace(tzinfo=timezone.utc)
    if end <= start:
        raise ValidationError("пустой период")
    if end - start > timedelta(days=62):
        raise ValidationError("период длиннее 62 дней")
    rows = list_stations()
    if not principal.is_admin:
        allowed = set(principal.stations())
        rows = [row for row in rows if row.id in allowed]
    return list_level_series(
        [row.id for row in rows],
        since=start,
        until=end,
        bucket=bucket,
        offset_minutes=offset_minutes,
    )


@router.post("", response_model=StationOut, status_code=201)
def create_station_card(
    body: StationCreate,
    _admin: str = Depends(require_admin),
) -> StationOut:
    return station_to_out(
        create_station(
            code=body.code,
            name=body.name,
            address=body.address,
            lat=body.lat,
            lon=body.lon,
            is_active=body.is_active,
            columns_mode=body.columns_mode,
            columns_count=body.columns_count,
        )
    )


@router.get("/overview", response_model=list[AdminStationOverviewOut])
def list_stations_overview(
    _admin: str = Depends(require_admin),
) -> list[AdminStationOverviewOut]:
    now = datetime.now(timezone.utc)
    return [
        overview_station_to_out(station, pairs, now)
        for station, pairs in list_all_stations_with_overview()
    ]


@router.patch("/{station_id}", response_model=StationOut)
def patch_station_card(
    station_id: UUID,
    body: StationUpdate,
    _admin: str = Depends(require_admin),
) -> StationOut:
    fields = body.model_fields_set
    return station_to_out(
        update_station(
            station_id,
            code=body.code if "code" in fields else None,
            name=body.name if "name" in fields else None,
            address=body.address,
            lat=body.lat if "lat" in fields else None,
            lon=body.lon if "lon" in fields else None,
            is_active=body.is_active if "is_active" in fields else None,
            columns_mode=body.columns_mode if "columns_mode" in fields else None,
            columns_count=body.columns_count if "columns_count" in fields else None,
            address_set="address" in fields,
        )
    )


@router.delete("/{station_id}", status_code=204)
def remove_station_card(station_id: UUID, _admin: str = Depends(require_admin)) -> Response:
    delete_station(station_id)
    return Response(status_code=204)


@router.post("/{station_id}/gas-empty", response_model=GasEmptyOut)
def set_station_gas_empty_endpoint(
    station_id: UUID,
    body: GasEmptyIn,
    principal: Principal = Depends(require_principal),
) -> GasEmptyOut:
    require_station_cashier(station_id, principal)
    return GasEmptyOut(gas_empty=set_station_gas_empty(station_id, body.empty))


@router.get("/{station_id}", response_model=StationDetailOut)
def get_station_card(
    station_id: UUID,
    principal: Principal = Depends(require_principal),
) -> StationDetailOut:
    require_station_access(station_id, principal)
    station = get_station(station_id)
    tanks = list_station_tanks_out(station_id)
    remainder, capacity, delta, balance_status = summarize_station_tanks(tanks)
    return StationDetailOut(
        **station_to_out(station).model_dump(),
        tanks=tanks,
        remainder_liters=remainder,
        capacity_liters=capacity,
        balance_status=balance_status,
        calculated_vs_actual_delta=delta,
    )
