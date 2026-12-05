"""Память сверки. Роутер только принимает запрос и отдаёт ответ."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from app.domain.balance import SensorAlert, as_utc, classify_sensor_watch
from app.domain.tank_book import take_sensor_alert
from app.services.account_helpers import parse_iso_utc
from app.services.balance import calculate_remainder, classify_discrepancy
from app.services.memory_state import persist, register_store

_MAX_RECORDS = 5000
_lock = threading.Lock()
_SNAPSHOTS: list[dict] = []
_EVENTS: list[dict] = []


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
    capacity_liters: float | None = None,
) -> dict:
    calculated = calculate_remainder(previous_remainder_liters, receipts_liters, dispense_liters)
    result = classify_discrepancy(
        calculated,
        actual_remainder_liters,
        capacity_liters=capacity_liters,
    )
    alert = None
    if actual_remainder_liters is not None:
        elapsed = as_utc(period_end) - as_utc(period_start)
        if elapsed.total_seconds() < 0:
            elapsed = timedelta(0)
        alert = classify_sensor_watch(
            previous_liters=previous_remainder_liters,
            current_liters=actual_remainder_liters,
            elapsed=elapsed,
            receipts_liters=receipts_liters,
            dispense_liters=dispense_liters,
            capacity_liters=capacity_liters,
        )
    now = datetime.now(timezone.utc)
    snapshot_row = {
        "id": uuid4(),
        "station_id": station_id,
        "tank_id": tank_id,
        "period_start": period_start,
        "period_end": period_end,
        "previous_remainder_liters": previous_remainder_liters,
        "receipts_liters": receipts_liters,
        "dispense_liters": dispense_liters,
        "calculated_remainder_liters": result.calculated_remainder_liters,
        "actual_remainder_liters": actual_remainder_liters,
        "delta_liters": result.delta_liters,
        "status": result.status,
        "created_at": now,
    }
    with _lock:
        if len(_SNAPSHOTS) >= _MAX_RECORDS:
            _SNAPSHOTS.pop(0)
        _SNAPSHOTS.append(snapshot_row)

        if alert is not None:
            _append_event_locked(
                station_id=station_id,
                tank_id=tank_id,
                balance_snapshot_id=snapshot_row["id"],
                alert=alert,
                detected_at=now,
            )
    persist()
    return dict(snapshot_row)


def _append_event_locked(
    *,
    station_id: UUID,
    tank_id: UUID,
    alert: SensorAlert,
    detected_at: datetime,
    balance_snapshot_id: UUID | None = None,
) -> None:
    if len(_EVENTS) >= _MAX_RECORDS:
        _EVENTS.pop(0)
    _EVENTS.append(
        {
            "id": uuid4(),
            "station_id": station_id,
            "tank_id": tank_id,
            "balance_snapshot_id": balance_snapshot_id,
            "event_type": alert.event_type.value,
            "severity": alert.severity.value,
            "delta_liters": alert.delta_liters,
            "title": alert.title,
            "description": alert.description,
            "is_resolved": False,
            "detected_at": detected_at,
            "resolved_at": None,
        }
    )


def publish_pending_sensor_alert(target: object, *, station_id: UUID, tank_id: UUID) -> None:
    alert = take_sensor_alert(target)
    if alert is None:
        return
    with _lock:
        _append_event_locked(
            station_id=station_id,
            tank_id=tank_id,
            alert=alert,
            detected_at=datetime.now(timezone.utc),
        )


def reset_generated_events() -> None:
    with _lock:
        _EVENTS.clear()
        _SNAPSHOTS.clear()


def snapshots_for(station_id: str | UUID) -> list[dict]:
    target = str(station_id)
    with _lock:
        return [dict(row) for row in _SNAPSHOTS if str(row["station_id"]) == target]


def generated_events() -> list[dict]:
    with _lock:
        return [dict(row) for row in _EVENTS]


def list_events_mem(station_id: UUID | None = None, unresolved_only: bool = False) -> list[dict]:
    with _lock:
        items = list(_EVENTS)
        if station_id is not None:
            items = [row for row in items if row["station_id"] == station_id]
        if unresolved_only:
            items = [row for row in items if not row["is_resolved"]]
        return [dict(row) for row in items]


def get_event_mem(event_id: UUID) -> dict | None:
    with _lock:
        for row in _EVENTS:
            if row["id"] == event_id:
                return dict(row)
    return None


def resolve_event_mem(event_id: UUID, note: str | None) -> dict | None:
    with _lock:
        target = next((row for row in _EVENTS if row["id"] == event_id), None)
        if target is None:
            return None
        target["is_resolved"] = True
        target["resolved_at"] = datetime.now(timezone.utc)
        if note:
            target["description"] = (target.get("description") or "") + f" | resolved: {note}"
        result = dict(target)
    persist()
    return result


def snapshot() -> dict:
    with _lock:
        return {
            "snapshots": [
                {
                    "id": str(row["id"]),
                    "station_id": str(row["station_id"]),
                    "tank_id": str(row["tank_id"]),
                    "period_start": row["period_start"].isoformat(),
                    "period_end": row["period_end"].isoformat(),
                    "previous_remainder_liters": float(row["previous_remainder_liters"]),
                    "receipts_liters": float(row["receipts_liters"]),
                    "dispense_liters": float(row["dispense_liters"]),
                    "calculated_remainder_liters": float(row["calculated_remainder_liters"]),
                    "actual_remainder_liters": row["actual_remainder_liters"],
                    "delta_liters": row["delta_liters"],
                    "status": str(row["status"]),
                    "created_at": row["created_at"].isoformat(),
                }
                for row in _SNAPSHOTS
            ],
            "events": [
                {
                    "id": str(row["id"]),
                    "station_id": str(row["station_id"]),
                    "tank_id": None if row["tank_id"] is None else str(row["tank_id"]),
                    "balance_snapshot_id": None
                    if row["balance_snapshot_id"] is None
                    else str(row["balance_snapshot_id"]),
                    "event_type": str(row["event_type"]),
                    "severity": str(row["severity"]),
                    "delta_liters": row["delta_liters"],
                    "title": str(row["title"]),
                    "description": row["description"],
                    "is_resolved": bool(row["is_resolved"]),
                    "detected_at": row["detected_at"].isoformat(),
                    "resolved_at": None
                    if row["resolved_at"] is None
                    else row["resolved_at"].isoformat(),
                }
                for row in _EVENTS
            ],
        }


def restore_snapshot(data: object) -> None:
    if not isinstance(data, dict):
        return
    snaps: list[dict] = []
    for row in data.get("snapshots") or []:
        if not isinstance(row, dict):
            continue
        snaps.append(
            {
                "id": UUID(str(row["id"])),
                "station_id": UUID(str(row["station_id"])),
                "tank_id": UUID(str(row["tank_id"])),
                "period_start": parse_iso_utc(row.get("period_start")) or datetime.now(timezone.utc),
                "period_end": parse_iso_utc(row.get("period_end")) or datetime.now(timezone.utc),
                "previous_remainder_liters": float(row["previous_remainder_liters"]),
                "receipts_liters": float(row.get("receipts_liters") or 0.0),
                "dispense_liters": float(row.get("dispense_liters") or 0.0),
                "calculated_remainder_liters": float(row["calculated_remainder_liters"]),
                "actual_remainder_liters": row.get("actual_remainder_liters"),
                "delta_liters": row.get("delta_liters"),
                "status": str(row.get("status") or "ok"),
                "created_at": parse_iso_utc(row.get("created_at")) or datetime.now(timezone.utc),
            }
        )
    evts: list[dict] = []
    for row in data.get("events") or []:
        if not isinstance(row, dict):
            continue
        evts.append(
            {
                "id": UUID(str(row["id"])),
                "station_id": UUID(str(row["station_id"])),
                "tank_id": None if not row.get("tank_id") else UUID(str(row["tank_id"])),
                "balance_snapshot_id": None
                if not row.get("balance_snapshot_id")
                else UUID(str(row["balance_snapshot_id"])),
                "event_type": str(row["event_type"]),
                "severity": str(row.get("severity") or "warning"),
                "delta_liters": row.get("delta_liters"),
                "title": str(row["title"]),
                "description": row.get("description"),
                "is_resolved": bool(row.get("is_resolved", False)),
                "detected_at": parse_iso_utc(row.get("detected_at")) or datetime.now(timezone.utc),
                "resolved_at": parse_iso_utc(row.get("resolved_at")),
            }
        )
    with _lock:
        if "snapshots" in data:
            _SNAPSHOTS[:] = snaps
        if "events" in data:
            _EVENTS[:] = evts


register_store("balance_log", snapshot, restore_snapshot)


def demo_consumption(station_id: UUID) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    return {
        "station_id": station_id,
        "day_liters": 3100,
        "week_liters": 21400,
        "month_liters": 86500,
        "sales_day_count": 142,
        "movement_history": [
            {"kind": "receipt", "volume_liters": 8200, "at": now},
            {"kind": "dispense", "volume_liters": 45.2, "at": now},
        ],
    }
