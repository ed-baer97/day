"""Приём уровня и отпуска без приборов."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.services.device_ingest import reset_device_ingest

client = TestClient(create_app())

STATION = "a2222222-2222-2222-2222-222222222201"
TANK = "b2222222-2222-2222-2222-222222222201"
DISPENSER = "d2222222-2222-2222-2222-222222222201"


@pytest.fixture(autouse=True)
def _clean_store():
    reset_device_ingest()
    yield
    reset_device_ingest()


def test_dispense_without_receipt_follows_the_sensor():
    opened = client.post(
        "/api/v1/ingest/level",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "actual_remainder_liters": 10000,
            "recorded_at": "2026-10-04T10:00:00Z",
            "source_event_id": "lvl-open",
        },
    )
    assert opened.status_code == 200
    body = opened.json()
    assert body["balance_status"] == "ok"
    assert body["delta_liters"] == 0
    assert body["calculated_remainder_liters"] == 10000

    sale = client.post(
        "/api/v1/ingest/dispense",
        json={
            "station_id": STATION,
            "dispenser_id": DISPENSER,
            "tank_id": TANK,
            "volume_liters": 400,
            "started_at": "2026-10-04T11:00:00Z",
            "external_txn_id": "topaz-1",
        },
    )
    assert sale.json()["calculated_remainder_liters"] == 10000
    assert sale.json()["balance_status"] == "ok"

    again = client.post(
        "/api/v1/ingest/dispense",
        json={
            "station_id": STATION,
            "dispenser_id": DISPENSER,
            "tank_id": TANK,
            "volume_liters": 400,
            "started_at": "2026-10-04T11:00:00Z",
            "external_txn_id": "topaz-1",
        },
    )
    assert again.json()["duplicate"] is True
    assert again.json()["calculated_remainder_liters"] == 10000

    measured = client.post(
        "/api/v1/ingest/level",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "actual_remainder_liters": 9000,
            "recorded_at": "2026-10-04T12:00:00Z",
            "source_event_id": "lvl-2",
        },
    )
    assert measured.json()["balance_status"] == "ok"
    assert measured.json()["delta_liters"] == 0
    assert measured.json()["calculated_remainder_liters"] == 9000


def test_volts_need_calibration_then_convert():
    raw = client.post(
        "/api/v1/ingest/level",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "volts": 2.5,
            "recorded_at": "2026-10-04T10:00:00Z",
            "source_event_id": "volt-1",
        },
    )
    assert raw.status_code == 422

    cal = client.put(
        "/api/v1/ingest/calibration",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "capacity_liters": 10000,
            "low_volts": 1.2,
            "low_percent": 20,
            "high_volts": 3.8,
            "high_percent": 80,
        },
    )
    assert cal.status_code == 200
    assert cal.json()["calibrated"] is True

    reading = client.post(
        "/api/v1/ingest/level",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "volts": 2.5,
            "recorded_at": "2026-10-04T10:05:00Z",
            "source_event_id": "volt-1",
        },
    )
    assert reading.status_code == 200
    assert reading.json()["actual_remainder_liters"] == pytest.approx(5000)

    state = client.get(f"/api/v1/ingest/tanks/{TANK}")
    assert state.status_code == 200
    assert state.json()["opening_liters"] == pytest.approx(5000)
    assert state.json()["last_volts"] == 2.5


def test_calibration_rejects_the_same_percent_on_both_points():
    same = client.put(
        "/api/v1/ingest/calibration",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "capacity_liters": 10000,
            "low_volts": 1.2,
            "low_percent": 40,
            "high_volts": 3.8,
            "high_percent": 40,
        },
    )
    assert same.status_code == 422


def test_receipt_moves_the_book():
    client.post(
        "/api/v1/ingest/level",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "actual_remainder_liters": 10000,
            "recorded_at": "2026-10-04T08:00:00Z",
            "source_event_id": "open",
        },
    )
    receipt = client.post(
        "/api/v1/ingest/receipt",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "volume_liters": 5000,
            "recorded_at": "2026-10-04T09:00:00Z",
            "source_event_id": "rcv-1",
        },
    )
    assert receipt.json()["calculated_remainder_liters"] == 15000

    client.post(
        "/api/v1/ingest/level",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "actual_remainder_liters": 14800,
            "recorded_at": "2026-10-04T09:30:00Z",
            "source_event_id": "after-rcv",
        },
    )
    state = client.get(f"/api/v1/ingest/tanks/{TANK}").json()
    assert state["delta_liters"] == pytest.approx(-200)
    assert state["balance_status"] == "outside_band"


def test_quiet_drop_opens_unmetered_event_and_a_documented_rise_does_not():
    client.post(
        "/api/v1/ingest/level",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "actual_remainder_liters": 8000,
            "recorded_at": "2026-10-04T08:00:00Z",
            "source_event_id": "watch-open",
        },
    )
    armed = client.post(
        "/api/v1/ingest/dispense",
        json={
            "station_id": STATION,
            "dispenser_id": DISPENSER,
            "tank_id": TANK,
            "volume_liters": 10,
            "started_at": "2026-10-04T08:05:00Z",
            "external_txn_id": "watch-sale",
        },
    )
    assert armed.json()["calculated_remainder_liters"] == 8000

    quiet = client.get("/api/v1/events", params={"station_id": STATION, "unresolved_only": True})
    assert quiet.status_code == 200
    assert quiet.json() == []

    dropped = client.post(
        "/api/v1/ingest/level",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "actual_remainder_liters": 7500,
            "recorded_at": "2026-10-04T12:05:00Z",
            "source_event_id": "watch-drop",
        },
    )
    assert dropped.json()["balance_status"] == "ok"
    events = client.get("/api/v1/events", params={"station_id": STATION, "unresolved_only": True})
    assert [row["event_type"] for row in events.json()] == ["unregistered_dispense"]

    client.post(
        "/api/v1/ingest/receipt",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "volume_liters": 4000,
            "recorded_at": "2026-10-04T13:00:00Z",
            "source_event_id": "watch-rcv",
        },
    )
    risen = client.post(
        "/api/v1/ingest/level",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "actual_remainder_liters": 11400,
            "recorded_at": "2026-10-04T13:20:00Z",
            "source_event_id": "watch-rise",
        },
    )
    assert risen.status_code == 200
    types = [
        row["event_type"]
        for row in client.get("/api/v1/events", params={"station_id": STATION}).json()
    ]
    assert types == ["unregistered_dispense"]


def test_level_without_reading_is_rejected():
    response = client.post(
        "/api/v1/ingest/level",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "recorded_at": "2026-10-04T10:00:00Z",
        },
    )
    assert response.status_code == 422


def test_token_required_when_configured(monkeypatch):
    monkeypatch.setenv("INGEST_TOKEN", "secret")
    monkeypatch.setenv("ALLOW_ANONYMOUS_INGEST", "false")
    get_settings.cache_clear()
    try:
        payload = {
            "station_id": STATION,
            "tank_id": TANK,
            "actual_remainder_liters": 1000,
            "recorded_at": "2026-10-04T10:00:00Z",
            "source_event_id": "tok-1",
        }
        denied = client.post("/api/v1/ingest/level", json=payload)
        assert denied.status_code == 401
        allowed = client.post(
            "/api/v1/ingest/level",
            json=payload,
            headers={"X-Device-Token": "secret"},
        )
        assert allowed.status_code == 200
    finally:
        get_settings.cache_clear()


def test_unknown_tank_status():
    assert client.get(f"/api/v1/ingest/tanks/{uuid4()}").status_code == 404


def test_site_tank_card_sets_volume_and_token():
    station = "a1111111-1111-1111-1111-111111111101"
    created = client.post(
        f"/api/v1/stations/{station}/devices",
        json={"code": "R-9", "capacity_liters": 10000},
    )
    assert created.status_code == 201
    body = created.json()
    token = body["ingest_token"]
    tank_id = body["id"]
    assert body["level_path"] == "/api/v1/ingest/level"

    duplicate = client.post(
        f"/api/v1/stations/{station}/devices",
        json={"code": "R-9", "capacity_liters": 8000},
    )
    assert duplicate.status_code == 409

    # Токен резервуара не может менять калибровку (это делает администратор), а сам уровень по токену принимается.
    calibrated = client.put(
        "/api/v1/ingest/calibration",
        json={
            "station_id": station,
            "tank_id": tank_id,
            "capacity_liters": 1,
            "low_volts": 1.2,
            "low_percent": 20,
            "high_volts": 3.8,
            "high_percent": 80,
        },
    )
    assert calibrated.status_code == 200

    reading = client.post(
        "/api/v1/ingest/level",
        headers={"X-Device-Token": token},
        json={
            "volts": 2.5,
            "recorded_at": "2026-10-04T10:05:00Z",
            "source_event_id": "card-volt",
        },
    )
    assert reading.status_code == 200
    assert reading.json()["actual_remainder_liters"] == pytest.approx(5000)

    patched = client.patch(
        f"/api/v1/stations/{station}/devices/{tank_id}",
        json={"capacity_liters": 20000},
    )
    assert patched.status_code == 200

    again = client.post(
        "/api/v1/ingest/level",
        headers={"X-Device-Token": token},
        json={
            "volts": 2.5,
            "recorded_at": "2026-10-04T10:10:00Z",
            "source_event_id": "card-volt-2",
        },
    )
    assert again.status_code == 200
    assert again.json()["actual_remainder_liters"] == pytest.approx(10000)

    listed = client.get(f"/api/v1/stations/{station}/devices")
    assert listed.status_code == 200
    assert any(row["id"] == tank_id and row["capacity_liters"] == 20000 for row in listed.json())


def test_level_is_stored_only_when_percent_changes():
    client.put(
        "/api/v1/ingest/calibration",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "capacity_liters": 10000,
            "low_volts": 1.2,
            "low_percent": 20,
            "high_volts": 3.8,
            "high_percent": 80,
        },
    )
    first = client.post(
        "/api/v1/ingest/level",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "volts": 3.14,
            "recorded_at": "2026-10-04T11:00:00Z",
            "source_event_id": "noise-1",
        },
    )
    assert first.status_code == 200
    held = first.json()["actual_remainder_liters"]

    noise = client.post(
        "/api/v1/ingest/level",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "volts": 3.141,
            "recorded_at": "2026-10-04T11:01:00Z",
            "source_event_id": "noise-2",
        },
    )
    assert noise.status_code == 200
    assert noise.json()["message"] == "level unchanged"
    assert noise.json()["actual_remainder_liters"] == pytest.approx(held)

    hundredth = client.post(
        "/api/v1/ingest/level",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "volts": 3.15,
            "recorded_at": "2026-10-04T11:01:30Z",
            "source_event_id": "noise-2b",
        },
    )
    assert hundredth.status_code == 200
    assert hundredth.json()["message"] == "level unchanged"
    assert hundredth.json()["actual_remainder_liters"] == pytest.approx(held)

    step = client.post(
        "/api/v1/ingest/level",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "volts": 3.19,
            "recorded_at": "2026-10-04T11:02:00Z",
            "source_event_id": "noise-3",
        },
    )
    assert step.status_code == 200
    assert step.json()["message"] == "level accepted"
    assert step.json()["actual_remainder_liters"] == pytest.approx(6600)

    same_percent = client.post(
        "/api/v1/ingest/level",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "volts": 3.20,
            "recorded_at": "2026-10-04T11:03:00Z",
            "source_event_id": "noise-4",
        },
    )
    assert same_percent.status_code == 200
    assert same_percent.json()["message"] == "level unchanged"
    assert same_percent.json()["actual_remainder_liters"] == pytest.approx(6600)

    state = client.get(f"/api/v1/ingest/tanks/{TANK}")
    assert state.json()["last_volts"] == pytest.approx(3.19)

    recorded = client.post(
        "/api/v1/ingest/level",
        json={
            "station_id": STATION,
            "tank_id": TANK,
            "volts": 3.21,
            "recorded_at": "2026-10-04T11:04:00Z",
            "source_event_id": "noise-5",
        },
    )
    assert recorded.status_code == 200
    assert recorded.json()["message"] == "level accepted"
    assert client.get(f"/api/v1/ingest/tanks/{TANK}").json()["last_volts"] == pytest.approx(3.21)


def test_ingest_tank_state_exposes_code_capacity_and_fill_percent(monkeypatch):
    from app.auth import reset_auth_state
    from app.services.catalog import reset_catalog

    reset_auth_state()
    reset_catalog()
    reset_device_ingest()
    monkeypatch.setenv("AUTH_DISABLED", "false")
    monkeypatch.setenv("AUTH_SECRET", "tank-state-test-secret")
    monkeypatch.setenv("ADMIN_USERNAME", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "lpg-admin")
    get_settings.cache_clear()

    sec_client = TestClient(create_app())
    admin_tok = sec_client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "lpg-admin"},
    ).json()["token"]
    admin_h = {"Authorization": f"Bearer {admin_tok}"}

    sid = "a1111111-1111-1111-1111-111111111101"
    tank = sec_client.post(
        f"/api/v1/stations/{sid}/devices",
        json={"code": "Р-1", "capacity_liters": 10000},
        headers=admin_h,
    ).json()
    dev_h = {"X-Device-Token": tank["ingest_token"]}

    lvl = sec_client.post(
        "/api/v1/ingest/level",
        headers=dev_h,
        json={
            "actual_remainder_liters": 6850,
            "recorded_at": "2026-10-04T12:00:00Z",
            "source_event_id": "lvl-pct-1",
        },
    )
    assert lvl.status_code == 200

    state_resp = sec_client.get(f"/api/v1/ingest/tanks/{tank['id']}", headers=dev_h)
    assert state_resp.status_code == 200
    body = state_resp.json()
    assert body["tank_code"] == "Р-1"
    assert body["capacity_liters"] == pytest.approx(10000.0)
    assert body["actual_remainder_liters"] == pytest.approx(6850.0)
    assert body["fill_percent"] == pytest.approx(69.0)
    assert body["balance_status"] == "ok"

    reset_auth_state()
    reset_catalog()
    get_settings.cache_clear()
