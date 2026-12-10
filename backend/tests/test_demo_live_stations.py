"""Демо-ряд двух АГЗС включается только флагом и не пишется в учёт."""

from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.services.account import list_level_readings, list_level_series, list_tank_devices
from app.services.board_cache import invalidate_public_board_cache
from app.services.station_seed import iter_seed_stations

client = TestClient(create_app())


def _ids() -> dict[str, object]:
    return {row.code: row.id for row in iter_seed_stations()}


def test_demo_flag_is_honored_on_postgres(monkeypatch):
    monkeypatch.setenv("LPG_DEMO_STATIONS", "true")
    monkeypatch.setenv("ACCOUNT_STORE", "postgres")
    get_settings.cache_clear()
    try:
        from app.services.demo_live_stations import enabled

        assert enabled() is True
    finally:
        get_settings.cache_clear()


def test_demo_stations_stay_empty_without_the_flag(monkeypatch):
    monkeypatch.delenv("LPG_DEMO_STATIONS", raising=False)
    get_settings.cache_clear()
    invalidate_public_board_cache()
    try:
        rows = client.get("/api/v1/public/levels").json()
    finally:
        get_settings.cache_clear()
        invalidate_public_board_cache()
    aibi = next(row for row in rows if row["code"] == "AGZS-AKT-101")
    assert aibi["tanks"] == []


def test_demo_stations_look_live_since_november(monkeypatch):
    monkeypatch.setenv("LPG_DEMO_STATIONS", "true")
    get_settings.cache_clear()
    invalidate_public_board_cache()
    try:
        rows = client.get("/api/v1/public/levels").json()
        by_code = {row["code"]: row for row in rows}
        aibi = by_code["AGZS-AKT-101"]["tanks"][0]
        aida = by_code["AGZS-AKT-103"]["tanks"][0]
        assert aibi["code"] == "R-1"
        assert aida["code"] == "R-1"
        assert aibi["online"] is True
        assert aida["online"] is True
        assert aibi["remainder_liters"] != aida["remainder_liters"]
        assert aibi["capacity_liters"] == 10000

        ids = _ids()
        series = list_level_series(
            [ids["AGZS-AKT-101"], ids["AGZS-AKT-103"]],
            since=datetime(2026, 11, 1, tzinfo=timezone.utc),
            until=datetime(2026, 12, 1, tzinfo=timezone.utc),
            bucket="day",
            offset_minutes=300,
        )
        assert {row.station_id for row in series} == {ids["AGZS-AKT-101"], ids["AGZS-AKT-103"]}
        november = next(row for row in series if row.station_id == ids["AGZS-AKT-101"])
        assert len(november.tanks[0].buckets) >= 28
        assert november.tanks[0].opening_liters > 0

        device = list_tank_devices(ids["AGZS-AKT-101"])[0]
        readings = list_level_readings(
            ids["AGZS-AKT-101"],
            device.tank_id,
            since=datetime(2026, 11, 1, tzinfo=timezone.utc),
            limit=5000,
            newest_first=False,
        )
        assert readings[0].recorded_at < datetime(2026, 11, 2, tzinfo=timezone.utc)
        assert readings[-1].recorded_at >= datetime(2026, 11, 30, tzinfo=timezone.utc)
    finally:
        get_settings.cache_clear()
        invalidate_public_board_cache()
