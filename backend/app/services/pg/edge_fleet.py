"""PostgreSQL-адаптер реестра OTA-релизов и мониторинга парка station-edge."""

from __future__ import annotations

import sys
import threading
import weakref
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import delete, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.domain.edge_release import normalize_channel
from app.models.edge import EdgeNodeStatusRecord, EdgeReleaseRecord, EdgeRingStationRecord
from app.models.station import Station
from app.schemas.ingest import (
    EdgeFleetSummaryOut,
    EdgeHeartbeatAck,
    EdgeHeartbeatIn,
    EdgeNodeStatus,
    EdgeReleaseManifest,
    EdgeReleaseOut,
)
from app.services.edge_fleet_common import (
    build_fleet_summary,
    prepare_signed_manifest,
    release_out,
    resolve_target_from_state,
    utc_aware,
)


@contextmanager
def default_edge_session() -> Iterator[Session]:
    """Открывает транзакцию SQLAlchemy для PostgreSQL-реестра station-edge."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _edge_session():
    ef = sys.modules.get("app.services.edge_fleet")
    if ef is not None:
        patched = getattr(ef, "session", None)
        if patched is not None and patched is not default_edge_session:
            return patched()
    return default_edge_session()


def _load_pg_releases_and_rings(
    db: Session,
) -> tuple[dict[str, EdgeReleaseManifest], set[str], set[str]]:
    rel_rows = db.scalars(select(EdgeReleaseRecord)).all()
    releases = {
        row.channel: EdgeReleaseManifest(
            version=row.version,
            artifact_url=row.artifact_url,
            sha256=row.sha256,
            channel=row.channel,
            min_version=row.min_version,
            notes=row.notes or "",
            signature=row.signature,
        )
        for row in rel_rows
    }
    ring_rows = db.scalars(select(EdgeRingStationRecord)).all()
    ring0 = {row.station_code for row in ring_rows if row.ring == "ring0"}
    ring1 = {row.station_code for row in ring_rows if row.ring == "ring1"}
    return releases, ring0, ring1


def _load_pg_nodes(db: Session) -> list[EdgeNodeStatus]:
    rows = db.scalars(select(EdgeNodeStatusRecord).order_by(EdgeNodeStatusRecord.station_code)).all()
    return [
        EdgeNodeStatus(
            station_code=row.station_code,
            station_id=row.station_id,
            current_version=row.current_version,
            target_version=row.target_version,
            channel=row.channel,
            up_to_date=row.up_to_date,
            outbox_pending=row.outbox_pending,
            active_pumps=row.active_pumps,
            update_status=row.update_status,
            last_error=row.last_error,
            last_seen_at=utc_aware(row.last_seen_at),
        )
        for row in rows
    ]


_STATIONS_TABLE_CACHE_LOCK = threading.Lock()
_STATIONS_TABLE_VERIFIED_BINDS: weakref.WeakSet[Any] = weakref.WeakSet()


def _safe_pg_station_id(db: Session, station_id: UUID | None) -> UUID | None:
    if station_id is None:
        return None
    bind = db.get_bind()
    if bind is None:
        return station_id
    with _STATIONS_TABLE_CACHE_LOCK:
        verified = bind in _STATIONS_TABLE_VERIFIED_BINDS
    if not verified:
        if not inspect(bind).has_table("stations"):
            return station_id
        with _STATIONS_TABLE_CACHE_LOCK:
            _STATIONS_TABLE_VERIFIED_BINDS.add(bind)
    return station_id if db.get(Station, station_id) is not None else None


def _upsert_node_pg(
    db: Session,
    *,
    station_code: str,
    station_id: UUID | None,
    current_version: str,
    target_version: str,
    channel: str,
    up_to_date: bool,
    outbox_pending: int,
    active_pumps: int,
    update_status: str,
    last_error: str | None,
) -> None:
    code = station_code.strip()
    if not code:
        return
    now = datetime.now(timezone.utc)
    existing = db.get(EdgeNodeStatusRecord, code)
    resolved_id = _safe_pg_station_id(db, station_id)
    if existing is None:
        nested = db.begin_nested()
        try:
            db.add(
                EdgeNodeStatusRecord(
                    station_code=code,
                    station_id=resolved_id,
                    current_version=current_version.strip(),
                    target_version=target_version,
                    channel=channel,
                    up_to_date=up_to_date,
                    outbox_pending=outbox_pending,
                    active_pumps=active_pumps,
                    update_status=update_status,
                    last_error=last_error,
                    last_seen_at=now,
                )
            )
            db.flush()
            nested.commit()
            return
        except IntegrityError:
            nested.rollback()
            existing = db.get(EdgeNodeStatusRecord, code)
            if existing is None:
                raise
    existing.station_id = resolved_id if resolved_id is not None else existing.station_id
    existing.current_version = current_version.strip()
    existing.target_version = target_version
    existing.channel = channel
    existing.up_to_date = up_to_date
    existing.outbox_pending = outbox_pending
    existing.active_pumps = active_pumps
    existing.update_status = update_status
    existing.last_error = last_error
    existing.last_seen_at = now


def get_release_for_station(
    channel: str = "stable",
    station_code: str | None = None,
    current_version: str | None = None,
    *,
    outbox_pending: int | None = None,
    record_check: bool = False,
    station_id: UUID | None = None,
) -> EdgeReleaseOut:
    safe_channel = normalize_channel(channel)
    with _edge_session() as db:
        releases, ring0, ring1 = _load_pg_releases_and_rings(db)
        target_ring, target = resolve_target_from_state(
            releases, ring0, ring1, safe_channel, station_code
        )
        out, update_required = release_out(target_ring, target, current_version)
        if record_check and station_code and current_version:
            code = station_code.strip()
            if code:
                prev = db.get(EdgeNodeStatusRecord, code)
                up_to_date = not update_required
                effective_target = target.version if target is not None else current_version.strip()
                _upsert_node_pg(
                    db,
                    station_code=code,
                    station_id=station_id if station_id is not None else (prev.station_id if prev else None),
                    current_version=current_version,
                    target_version=effective_target,
                    channel=out.channel,
                    up_to_date=up_to_date,
                    outbox_pending=(
                        outbox_pending
                        if outbox_pending is not None
                        else (prev.outbox_pending if prev else 0)
                    ),
                    active_pumps=prev.active_pumps if prev else 0,
                    update_status=prev.update_status if prev else ("up_to_date" if up_to_date else "checking"),
                    last_error=prev.last_error if prev else None,
                )
        return out


def publish_release(
    manifest: EdgeReleaseManifest,
    *,
    canary_stations: list[str] | None = None,
    ring1_stations: list[str] | None = None,
) -> EdgeReleaseManifest:
    stored = prepare_signed_manifest(manifest)
    with _edge_session() as db:
        row = db.get(EdgeReleaseRecord, stored.channel)
        if row is None:
            db.add(
                EdgeReleaseRecord(
                    channel=stored.channel,
                    version=stored.version,
                    artifact_url=stored.artifact_url,
                    sha256=stored.sha256,
                    min_version=stored.min_version,
                    notes=stored.notes,
                    signature=stored.signature,
                )
            )
        else:
            row.version = stored.version
            row.artifact_url = stored.artifact_url
            row.sha256 = stored.sha256
            row.min_version = stored.min_version
            row.notes = stored.notes
            row.signature = stored.signature

        ring_updates = {
            ring_name: list(dict.fromkeys(c.strip() for c in raw_codes if c and c.strip()))
            for ring_name, raw_codes in (("ring0", canary_stations), ("ring1", ring1_stations))
            if raw_codes is not None
        }
        if ring_updates:
            db.execute(
                delete(EdgeRingStationRecord).where(
                    EdgeRingStationRecord.ring.in_(list(ring_updates.keys()))
                )
            )
            db.flush()
            desired: dict[str, str] = {}
            for ring_name in ("ring0", "ring1"):
                if ring_name not in ring_updates:
                    continue
                for code in ring_updates[ring_name]:
                    desired[code] = ring_name
            for code, target_ring in desired.items():
                existing = db.get(EdgeRingStationRecord, code)
                if existing is None:
                    db.add(EdgeRingStationRecord(station_code=code, ring=target_ring))
                else:
                    existing.ring = target_ring
    return stored


def record_heartbeat(hb: EdgeHeartbeatIn) -> EdgeHeartbeatAck:
    with _edge_session() as db:
        releases, ring0, ring1 = _load_pg_releases_and_rings(db)
        target_ring, target = resolve_target_from_state(
            releases, ring0, ring1, normalize_channel(hb.channel), hb.station_code
        )
        release, update_required = release_out(target_ring, target, hb.current_version)
        up_to_date = not update_required
        target_version = target.version if target is not None else hb.current_version.strip()
        _upsert_node_pg(
            db,
            station_code=hb.station_code,
            station_id=hb.station_id,
            current_version=hb.current_version,
            target_version=target_version,
            channel=release.channel,
            up_to_date=up_to_date,
            outbox_pending=hb.outbox_pending,
            active_pumps=hb.active_pumps,
            update_status=hb.update_status,
            last_error=hb.last_error,
        )
        return EdgeHeartbeatAck(
            accepted=True,
            update_required=update_required,
            release=release,
        )


def fleet_summary() -> EdgeFleetSummaryOut:
    with _edge_session() as db:
        releases, ring0, ring1 = _load_pg_releases_and_rings(db)
        nodes = _load_pg_nodes(db)
        return build_fleet_summary(releases, ring0, ring1, nodes)
