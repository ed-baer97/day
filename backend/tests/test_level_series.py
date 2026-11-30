"""Ряд графика одним ответом, без журнала на каждую АГЗС."""

from datetime import datetime, timezone
from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import create_app
from app.services.postgres_account import _build_station_level_series, local_bucket_to_utc

client = TestClient(create_app())


def test_local_bucket_keeps_the_wall_hour():
    start = local_bucket_to_utc(datetime(2026, 11, 30, 13, 0, 0), 300)
    assert start == datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc)


def test_single_pass_series_builds_buckets_and_inflow():
    station_id = uuid4()
    tank_id = uuid4()
    level_rows = [
        (station_id, tank_id, datetime(2026, 11, 30, 8, 10, tzinfo=timezone.utc), 1000.0, 10000.0),
        (station_id, tank_id, datetime(2026, 11, 30, 8, 45, tzinfo=timezone.utc), 3000.0, 10000.0),
        (station_id, tank_id, datetime(2026, 11, 30, 9, 15, tzinfo=timezone.utc), 2800.0, 10000.0),
    ]
    sale_rows = [
        (station_id, None, datetime(2026, 11, 30, 8, 30, tzinfo=timezone.utc), 150.0),
    ]
    series = _build_station_level_series(
        level_rows,
        sale_rows,
        bucket="hour",
        offset_minutes=300,
    )
    assert len(series) == 1
    assert series[0].station_id == station_id
    assert series[0].inflow_liters == 2150.0
    assert len(series[0].tanks) == 1
    tank = series[0].tanks[0]
    assert tank.opening_liters == 1000.0
    assert tank.closing_liters == 2800.0
    assert [(b.start, b.liters) for b in tank.buckets] == [
        (datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc), 3000.0),
        (datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc), 2800.0),
    ]


def test_level_series_answers_once():
    response = client.get(
        "/api/v1/stations/level-series",
        params={
            "since": "2026-11-30T00:00:00Z",
            "until": "2026-12-01T00:00:00Z",
            "bucket": "hour",
            "offset_minutes": 300,
        },
    )
    assert response.status_code == 200
    assert response.json() == []


def test_level_series_rejects_an_impossible_offset():
    response = client.get(
        "/api/v1/stations/level-series",
        params={
            "since": "2026-11-30T00:00:00Z",
            "until": "2026-12-01T00:00:00Z",
            "offset_minutes": 9999,
        },
    )
    assert response.status_code == 422
