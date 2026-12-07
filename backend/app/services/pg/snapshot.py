"""Разовый импорт снимка state.json в пустую БД PostgreSQL (разбит по сущностям)."""

from __future__ import annotations

import logging
import secrets
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from app.domain.tank_book import recompute_tank_book
from app.models.balance import BalanceSnapshot
from app.models.edge import EdgeNodeStatusRecord, EdgeReleaseRecord, EdgeRingStationRecord
from app.models.event import DiscrepancyEvent
from app.models.shift import StationShiftRecord
from app.models.station import LevelSource, Station, StationUser, Tank
from app.models.truck import Truck
from app.services.account_helpers import (
    dump_shift_columns,
    dump_shift_tanks,
    extract_book_fields,
    load_shift_columns,
    load_shift_tanks,
    parse_iso_utc,
)
from app.services.pg.batches import insert_batches_from_snapshot
from app.services.pg.common import session

logger = logging.getLogger(__name__)


def _import_catalog(db: Session, catalog_data: dict) -> set[UUID]:
    imported_station_ids: set[UUID] = set()
    for row in (catalog_data or {}).get("stations") or []:
        if not isinstance(row, dict):
            continue
        sid = UUID(str(row["id"]))
        imported_station_ids.add(sid)
        code = str(row["code"]).strip()
        name = str(row["name"]).strip()
        default_mode = (
            "virtual"
            if ("rekon" in name.lower() or code.lower() in {"agzs-akt-12", "akt-12mkr"})
            else "none"
        )
        db.add(
            Station(
                id=sid,
                code=code,
                name=name,
                address=row.get("address"),
                lat=float(row["lat"]),
                lon=float(row["lon"]),
                is_active=bool(row.get("is_active", True)),
                columns_mode=str(row.get("columns_mode") or default_mode),
                columns_count=int(row["columns_count"]) if row.get("columns_count") is not None else 2,
            )
        )
    for row in (catalog_data or {}).get("trucks") or []:
        if not isinstance(row, dict):
            continue
        db.add(
            Truck(
                id=UUID(str(row["id"])),
                plate_number=str(row["plate_number"]).strip(),
                capacity_liters=float(row["capacity_liters"]),
                carrier_name=row.get("carrier_name"),
                status=str(row.get("status") or "idle"),
                lat=None if row.get("lat") is None else float(row["lat"]),
                lon=None if row.get("lon") is None else float(row["lon"]),
            )
        )
    db.flush()
    return imported_station_ids


def _import_tanks(
    db: Session,
    devices_data: dict,
    imported_station_ids: set[UUID],
) -> set[UUID]:
    books_by_key: dict[tuple[UUID, UUID], dict] = {}
    for b in (devices_data or {}).get("books") or []:
        if isinstance(b, dict) and "station_id" in b and "tank_id" in b:
            books_by_key[(UUID(str(b["station_id"])), UUID(str(b["tank_id"])))] = b

    imported_tank_ids: set[UUID] = set()
    for dev in (devices_data or {}).get("devices") or []:
        if not isinstance(dev, dict):
            continue
        sid = UUID(str(dev["station_id"]))
        if sid not in imported_station_ids:
            logger.warning("import_memory_snapshot: пропуск резервуара %s (нет АГЗС %s)", dev.get("tank_id"), sid)
            continue
        tid = UUID(str(dev["tank_id"]))
        imported_tank_ids.add(tid)
        book = books_by_key.get((sid, tid), {})
        fields = extract_book_fields(book)
        cal = fields["calibration"]
        tank_row = Tank(
            id=tid,
            station_id=sid,
            code=str(dev["code"]).strip(),
            capacity_liters=float(dev["capacity_liters"]),
            has_electronic_sensor=True,
            level_source=LevelSource.electronic,
            ingest_token=str(dev.get("token") or secrets.token_urlsafe(24)),
            opening_liters=fields["opening_liters"],  # type: ignore[arg-type]
            receipts_liters=float(fields["receipts_liters"]),  # type: ignore[arg-type]
            dispense_liters=float(fields["dispense_liters"]),  # type: ignore[arg-type]
            dispense_before_receipts=fields["dispense_before_receipts"],  # type: ignore[arg-type]
            pending_dispense_liters=float(fields["pending_dispense_liters"]),  # type: ignore[arg-type]
            pending_receipt_liters=float(fields["pending_receipt_liters"]),  # type: ignore[arg-type]
            actual_remainder_liters=fields["actual_remainder_liters"],  # type: ignore[arg-type]
            last_volts=fields["last_volts"],  # type: ignore[arg-type]
            last_measured_at=fields["last_measured_at"],  # type: ignore[arg-type]
            level_logged_at=fields["level_logged_at"],  # type: ignore[arg-type]
            sensor_watch_liters=fields["sensor_watch_liters"],  # type: ignore[arg-type]
            sensor_watch_at=fields["sensor_watch_at"],  # type: ignore[arg-type]
            sensor_watch_receipts=float(fields["sensor_watch_receipts"]),  # type: ignore[arg-type]
            sensor_watch_dispense=float(fields["sensor_watch_dispense"]),  # type: ignore[arg-type]
            cal_low_volts=None if cal is None else cal.low_volts,  # type: ignore[union-attr]
            cal_low_percent=None if cal is None else cal.low_percent,  # type: ignore[union-attr]
            cal_high_volts=None if cal is None else cal.high_volts,  # type: ignore[union-attr]
            cal_high_percent=None if cal is None else cal.high_percent,  # type: ignore[union-attr]
        )
        recompute_tank_book(tank_row)
        db.add(tank_row)
    db.flush()
    return imported_tank_ids


def _import_users_and_shifts(
    db: Session,
    owners_data: list,
    shifts_data: list,
    imported_station_ids: set[UUID],
) -> None:
    for owner in owners_data or []:
        if not isinstance(owner, dict):
            continue
        kind = str(owner.get("kind") or "owner")
        station_ids = owner.get("station_ids") or [owner.get("station_id")]
        for raw_sid in station_ids:
            if not raw_sid:
                continue
            sid_val = UUID(str(raw_sid))
            if sid_val not in imported_station_ids:
                logger.warning("import_memory_snapshot: пропуск привязки %s (нет АГЗС %s)", owner.get("username"), sid_val)
                continue
            db.add(
                StationUser(
                    id=uuid4(),
                    station_id=sid_val,
                    username=str(owner["username"]).strip().lower(),
                    password_hash=str(owner["password_hash"]),
                    kind=kind,
                )
            )
    for shift in shifts_data or []:
        if not isinstance(shift, dict) or not shift.get("id") or not shift.get("station_id"):
            continue
        sid_val = UUID(str(shift["station_id"]))
        if sid_val not in imported_station_ids:
            logger.warning("import_memory_snapshot: пропуск смены %s (нет АГЗС %s)", shift.get("id"), sid_val)
            continue
        opened_at = parse_iso_utc(shift.get("opened_at"))
        if opened_at is None:
            continue
        db.add(
            StationShiftRecord(
                id=UUID(str(shift["id"])),
                station_id=sid_val,
                status=str(shift.get("status") or "open"),
                opened_by=str(shift.get("opened_by") or ""),
                closed_by=None if shift.get("closed_by") is None else str(shift["closed_by"]),
                opened_at=opened_at,
                closed_at=parse_iso_utc(shift.get("closed_at")),
                opening_tank_liters=None
                if shift.get("opening_tank_liters") is None
                else float(shift["opening_tank_liters"]),
                opening_tanks_json=dump_shift_tanks(load_shift_tanks(shift.get("opening_tanks"))),
                closing_tank_liters=None
                if shift.get("closing_tank_liters") is None
                else float(shift["closing_tank_liters"]),
                closing_tanks_json=dump_shift_tanks(load_shift_tanks(shift.get("closing_tanks"))),
                receipts_liters=float(shift.get("receipts_liters") or 0.0),
                dispensed_liters=float(shift.get("dispensed_liters") or 0.0),
                dispense_count=int(shift.get("dispense_count") or 0),
                total_amount_kzt=None
                if shift.get("total_amount_kzt") is None
                else float(shift["total_amount_kzt"]),
                columns_summary_json=dump_shift_columns(load_shift_columns(shift.get("columns"))),
                tank_delta_liters=None
                if shift.get("tank_delta_liters") is None
                else float(shift["tank_delta_liters"]),
                discrepancy_liters=None
                if shift.get("discrepancy_liters") is None
                else float(shift["discrepancy_liters"]),
                note=None if shift.get("note") is None else str(shift["note"]),
            )
        )


def _import_edge_fleet(db: Session, edge_data: dict) -> None:
    for ring, raw_rel in ((edge_data or {}).get("releases") or {}).items():
        if not isinstance(raw_rel, dict) or not raw_rel.get("version"):
            continue
        db.add(
            EdgeReleaseRecord(
                channel=str(raw_rel.get("channel") or ring),
                version=str(raw_rel["version"]),
                artifact_url=str(raw_rel.get("artifact_url") or ""),
                sha256=str(raw_rel.get("sha256") or ""),
                min_version=raw_rel.get("min_version"),
                notes=str(raw_rel.get("notes") or ""),
                signature=raw_rel.get("signature"),
            )
        )
    seen_rings: dict[str, str] = {}
    for code in (edge_data or {}).get("ring0_stations") or []:
        cleaned_code = str(code).strip()
        if cleaned_code:
            seen_rings[cleaned_code] = "ring0"
    for code in (edge_data or {}).get("ring1_stations") or []:
        cleaned_code = str(code).strip()
        if cleaned_code:
            seen_rings[cleaned_code] = "ring1"
    for code, ring in seen_rings.items():
        db.add(EdgeRingStationRecord(station_code=code, ring=ring))
    for raw_node in (edge_data or {}).get("nodes") or []:
        if not isinstance(raw_node, dict) or not raw_node.get("station_code"):
            continue
        raw_sid = raw_node.get("station_id")
        sid_val = UUID(str(raw_sid)) if raw_sid else None
        if sid_val is not None and db.get(Station, sid_val) is None:
            sid_val = None
        db.add(
            EdgeNodeStatusRecord(
                station_code=str(raw_node["station_code"]).strip(),
                station_id=sid_val,
                current_version=str(raw_node.get("current_version") or ""),
                target_version=str(raw_node.get("target_version") or ""),
                channel=str(raw_node.get("channel") or "ring2"),
                up_to_date=bool(raw_node.get("up_to_date", True)),
                outbox_pending=int(raw_node.get("outbox_pending") or 0),
                active_pumps=int(raw_node.get("active_pumps") or 0),
                update_status=str(raw_node.get("update_status") or "ok"),
                last_error=raw_node.get("last_error"),
                last_seen_at=parse_iso_utc(raw_node.get("last_seen_at")) or datetime.now(timezone.utc),
            )
        )


def _import_balance_log(
    db: Session,
    balance_data: dict,
    imported_station_ids: set[UUID],
    imported_tank_ids: set[UUID],
) -> None:
    imported_snapshot_ids: set[UUID] = set()
    for snap in (balance_data or {}).get("snapshots") or []:
        if not isinstance(snap, dict) or not snap.get("id"):
            continue
        sid_val = UUID(str(snap["station_id"]))
        tid_val = UUID(str(snap["tank_id"]))
        if sid_val not in imported_station_ids or tid_val not in imported_tank_ids:
            continue
        snap_id = UUID(str(snap["id"]))
        imported_snapshot_ids.add(snap_id)
        db.add(
            BalanceSnapshot(
                id=snap_id,
                station_id=sid_val,
                tank_id=tid_val,
                period_start=parse_iso_utc(snap.get("period_start")) or datetime.now(timezone.utc),
                period_end=parse_iso_utc(snap.get("period_end")) or datetime.now(timezone.utc),
                previous_remainder_liters=float(snap["previous_remainder_liters"]),
                receipts_liters=float(snap.get("receipts_liters") or 0.0),
                dispense_liters=float(snap.get("dispense_liters") or 0.0),
                calculated_remainder_liters=float(snap["calculated_remainder_liters"]),
                actual_remainder_liters=snap.get("actual_remainder_liters"),
                delta_liters=snap.get("delta_liters"),
                status=str(snap.get("status") or "ok"),
                created_at=parse_iso_utc(snap.get("created_at")) or datetime.now(timezone.utc),
            )
        )
    db.flush()
    for ev in (balance_data or {}).get("events") or []:
        if not isinstance(ev, dict) or not ev.get("id"):
            continue
        sid_val = UUID(str(ev["station_id"]))
        if sid_val not in imported_station_ids:
            continue
        raw_tid = ev.get("tank_id")
        tid_val = UUID(str(raw_tid)) if raw_tid else None
        if tid_val is not None and tid_val not in imported_tank_ids:
            tid_val = None
        raw_snap_id = ev.get("balance_snapshot_id")
        snap_id_val = UUID(str(raw_snap_id)) if raw_snap_id else None
        if snap_id_val is not None and snap_id_val not in imported_snapshot_ids:
            snap_id_val = None
        db.add(
            DiscrepancyEvent(
                id=UUID(str(ev["id"])),
                station_id=sid_val,
                tank_id=tid_val,
                balance_snapshot_id=snap_id_val,
                event_type=str(ev["event_type"]),
                severity=str(ev.get("severity") or "warning"),
                delta_liters=ev.get("delta_liters"),
                title=str(ev["title"]),
                description=ev.get("description"),
                is_resolved=bool(ev.get("is_resolved", False)),
                detected_at=parse_iso_utc(ev.get("detected_at")) or datetime.now(timezone.utc),
                resolved_at=parse_iso_utc(ev.get("resolved_at")),
            )
        )


def import_memory_snapshot(data: dict) -> None:
    """Разовый импорт state.json в пустую БД Postgres при старте."""
    catalog_data = data.get("catalog") if isinstance(data.get("catalog"), dict) else {}
    devices_data = data.get("devices") if isinstance(data.get("devices"), dict) else {}
    owners_data = data.get("owners") if isinstance(data.get("owners"), list) else []
    batches_data = data.get("batches") if isinstance(data.get("batches"), list) else []
    shifts_data = data.get("shifts") if isinstance(data.get("shifts"), list) else []
    edge_data = data.get("edge_fleet") if isinstance(data.get("edge_fleet"), dict) else {}
    balance_data = data.get("balance_log") if isinstance(data.get("balance_log"), dict) else {}

    with session() as db:
        imported_station_ids = _import_catalog(db, catalog_data)
        imported_tank_ids = _import_tanks(db, devices_data, imported_station_ids)
        _import_users_and_shifts(db, owners_data, shifts_data, imported_station_ids)
        insert_batches_from_snapshot(db, batches_data, skip_existing=False)
        _import_edge_fleet(db, edge_data)
        _import_balance_log(db, balance_data, imported_station_ids, imported_tank_ids)
        db.commit()
