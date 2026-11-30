"""Ряд графика одним ответом, без журнала на каждую АГЗС."""

from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.main import create_app
from app.services.postgres_account import local_bucket_to_utc

client = TestClient(create_app())


def test_local_bucket_keeps_the_wall_hour():
    start = local_bucket_to_utc(datetime(2026, 11, 30, 13, 0, 0), 300)
    assert start == datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc)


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
