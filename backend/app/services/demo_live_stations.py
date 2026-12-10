"""Две АГЗС для выступления: ряд замеров с 1 ноября 2026, без записи в базу.

Вырезать модуль: удалить этот файл и вызовы overlay_*. Флаг LPG_DEMO_STATIONS
по умолчанию выключен. На ACCOUNT_STORE=postgres модуль не отвечает.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid5

from app.config import get_settings
from app.domain.calibration import remainder_fill_percent
from app.domain.entities import TankDevice
from app.schemas.public import PublicTankOut
from app.schemas.station import LevelBucketOut, StationLevelSeriesOut, TankLevelSeriesOut, TankOut

_NS = UUID("6f1b2c3d-4e5f-6789-abcd-ef0123456789")
_AKT = timezone(timedelta(hours=5))
_ORIGIN = datetime(2026, 11, 1, 0, 0, tzinfo=_AKT)
_CAPACITY = 10_000.0

_cache_hour: datetime | None = None
_cache: dict[str, list[tuple[datetime, float]]] = {}


@dataclass(frozen=True)
class _Profile:
    code: str
    tank_id: UUID
    start_liters: float
    day_drop: float
    night_drop: float
    refill_below: float
    refill_to: float
    salt: int


@dataclass(frozen=True)
class _Reading:
    id: UUID
    tank_id: UUID
    volts: float | None
    remainder_liters: float
    fill_percent: float | None
    recorded_at: datetime


_PROFILES: dict[str, _Profile] = {
    "AGZS-AKT-101": _Profile(
        code="AGZS-AKT-101",
        tank_id=UUID("d1111111-1111-4111-8111-111111111101"),
        start_liters=7600,
        day_drop=16,
        night_drop=3,
        refill_below=2100,
        refill_to=8800,
        salt=3,
    ),
    "AGZS-AKT-103": _Profile(
        code="AGZS-AKT-103",
        tank_id=UUID("d1111111-1111-4111-8111-111111111103"),
        start_liters=6400,
        day_drop=11,
        night_drop=2,
        refill_below=2500,
        refill_to=8400,
        salt=11,
    ),
}
_BY_TANK: dict[UUID, str] = {row.tank_id: row.code for row in _PROFILES.values()}


def enabled() -> bool:
    settings = get_settings()
    if settings.use_postgres:
        return False
    return bool(settings.lpg_demo_stations)


def _station_ids() -> dict[str, UUID]:
    from app.services.station_seed import iter_seed_stations

    wanted = set(_PROFILES)
    return {row.code: row.id for row in iter_seed_stations() if row.code in wanted}


def _profile_for_station(station_id: UUID) -> _Profile | None:
    if not enabled():
        return None
    code = next((name for name, sid in _station_ids().items() if sid == station_id), None)
    if code is None:
        return None
    return _PROFILES[code]


def _walk(profile: _Profile, now: datetime) -> list[tuple[datetime, float]]:
    liters = profile.start_liters
    points: list[tuple[datetime, float]] = []
    stamp = _ORIGIN
    hour = 0
    while stamp <= now:
        local_hour = stamp.astimezone(_AKT).hour
        base = profile.day_drop if 7 <= local_hour <= 22 else profile.night_drop
        drop = base + ((hour * 3 + profile.salt) % 5)
        if liters - drop < profile.refill_below:
            liters = profile.refill_to
        else:
            liters -= drop
        liters = max(400.0, min(_CAPACITY - 150.0, liters))
        at = stamp.astimezone(timezone.utc)
        points.append((at, round(liters, 1)))
        stamp += timedelta(hours=1)
        hour += 1
    return points


def _points(code: str, now: datetime | None = None) -> list[tuple[datetime, float]]:
    global _cache_hour, _cache
    current = now or datetime.now(timezone.utc)
    hour = current.replace(minute=0, second=0, microsecond=0)
    if _cache_hour != hour:
        _cache = {}
        _cache_hour = hour
    cached = _cache.get(code)
    if cached is None:
        cached = _walk(_PROFILES[code], current)
        _cache[code] = cached
    return cached


def _live_stamp(points: list[tuple[datetime, float]], now: datetime) -> list[tuple[datetime, float]]:
    if not points:
        return points
    at, liters = points[-1]
    if now - at < timedelta(hours=1):
        return [*points[:-1], (now, liters)]
    return points


def _latest(code: str, now: datetime) -> tuple[datetime, float]:
    points = _live_stamp(_points(code, now), now)
    if not points:
        return now, _PROFILES[code].start_liters
    return points[-1]


def demo_device(station_id: UUID) -> TankDevice | None:
    profile = _profile_for_station(station_id)
    if profile is None:
        return None
    return TankDevice(
        station_id=station_id,
        tank_id=profile.tank_id,
        code="R-1",
        capacity_liters=_CAPACITY,
        token=f"demo-live-{profile.code.lower()}",
    )


def demo_device_by_id(station_id: UUID, tank_id: UUID) -> TankDevice | None:
    device = demo_device(station_id)
    if device is None or device.tank_id != tank_id:
        return None
    return device


def overlay_public_tanks(code: str, tanks: list[PublicTankOut], now: datetime) -> list[PublicTankOut]:
    if tanks or not enabled() or code not in _PROFILES:
        return tanks
    measured_at, remainder = _latest(code, now)
    return [
        PublicTankOut(
            code="R-1",
            capacity_liters=_CAPACITY,
            remainder_liters=remainder,
            fill_percent=remainder_fill_percent(remainder, _CAPACITY),
            measured_at=measured_at,
            online=True,
        )
    ]


def overlay_tank_out(station_id: UUID, tanks: list[TankOut]) -> list[TankOut]:
    if tanks:
        return tanks
    profile = _profile_for_station(station_id)
    if profile is None:
        return tanks
    now = datetime.now(timezone.utc)
    measured_at, remainder = _latest(profile.code, now)
    return [
        TankOut(
            id=profile.tank_id,
            code="R-1",
            capacity_liters=_CAPACITY,
            has_electronic_sensor=True,
            actual_remainder_liters=remainder,
            calculated_remainder_liters=remainder,
            level_source="electronic",
            last_measured_at=measured_at,
        )
    ]


def _bucket_start(recorded_at: datetime, bucket: str, offset_minutes: int) -> datetime:
    utc_dt = recorded_at if recorded_at.tzinfo is not None else recorded_at.replace(tzinfo=timezone.utc)
    local_dt = utc_dt.astimezone(timezone.utc) + timedelta(minutes=offset_minutes)
    if bucket == "day":
        truncated = local_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        truncated = local_dt.replace(minute=0, second=0, microsecond=0)
    naive = truncated.replace(tzinfo=None)
    return naive.replace(tzinfo=timezone.utc) - timedelta(minutes=offset_minutes)


def _window(points: list[tuple[datetime, float]], since: datetime, until: datetime) -> list[tuple[datetime, float]]:
    start = since if since.tzinfo is not None else since.replace(tzinfo=timezone.utc)
    end = until if until.tzinfo is not None else until.replace(tzinfo=timezone.utc)
    return [(at, liters) for at, liters in points if start <= at < end]


def overlay_level_series(
    rows: list[StationLevelSeriesOut],
    station_ids: list[UUID],
    *,
    since: datetime,
    until: datetime,
    bucket: str,
    offset_minutes: int,
) -> list[StationLevelSeriesOut]:
    if not enabled():
        return rows
    present = {row.station_id for row in rows if row.tanks}
    extra: list[StationLevelSeriesOut] = []
    for station_id in station_ids:
        if station_id in present:
            continue
        profile = _profile_for_station(station_id)
        if profile is None:
            continue
        chosen = _window(_points(profile.code), since, until)
        if not chosen:
            continue
        buckets: dict[datetime, float] = {}
        for recorded_at, liters in chosen:
            buckets[_bucket_start(recorded_at, bucket, offset_minutes)] = liters
        inflow = 0.0
        previous = next((liters for at, liters in _points(profile.code) if at < chosen[0][0]), None)
        for _, liters in chosen:
            if previous is not None and liters > previous:
                inflow += liters - previous
            previous = liters
        extra.append(
            StationLevelSeriesOut(
                station_id=station_id,
                inflow_liters=round(inflow, 3),
                tanks=[
                    TankLevelSeriesOut(
                        tank_id=profile.tank_id,
                        opening_liters=chosen[0][1],
                        closing_liters=chosen[-1][1],
                        buckets=[LevelBucketOut(start=start, liters=liters) for start, liters in buckets.items()],
                    )
                ],
            )
        )
    if not extra:
        return rows
    return [*rows, *extra]


def demo_readings(
    station_id: UUID,
    tank_id: UUID,
    *,
    since: datetime | None = None,
    limit: int = 50,
    newest_first: bool = True,
) -> list[_Reading] | None:
    profile = _profile_for_station(station_id)
    if profile is None or profile.tank_id != tank_id:
        return None
    now = datetime.now(timezone.utc)
    points = _live_stamp(_points(profile.code, now), now)
    if since is not None:
        start = since if since.tzinfo is not None else since.replace(tzinfo=timezone.utc)
        points = [(at, liters) for at, liters in points if at >= start]
    ordered = list(reversed(points)) if newest_first else points
    capped = ordered[: max(1, limit)]
    rows: list[_Reading] = []
    for recorded_at, liters in capped:
        rows.append(
            _Reading(
                id=uuid5(_NS, f"{tank_id}|{recorded_at.isoformat()}"),
                tank_id=tank_id,
                volts=None,
                remainder_liters=liters,
                fill_percent=remainder_fill_percent(liters, _CAPACITY),
                recorded_at=recorded_at,
            )
        )
    return rows
