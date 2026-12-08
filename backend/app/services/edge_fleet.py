"""Фасад реестра релизов station-edge над адаптерами memory и PostgreSQL."""

from __future__ import annotations

from uuid import UUID

from app.domain.edge_release import (
    canonical_release_payload,
    normalize_channel,
    parse_version_tuple,
    sign_release_ed25519,
    sign_release_manifest,
    verify_release_ed25519,
    verify_release_signature,
)
from app.schemas.ingest import (
    EdgeFleetSummaryOut,
    EdgeHeartbeatAck,
    EdgeHeartbeatIn,
    EdgeReleaseManifest,
    EdgeReleaseOut,
)
from app.services import account_mode, edge_fleet_memory
from app.services.edge_fleet_memory import reset_edge_fleet, restore_snapshot, snapshot
from app.services.pg import edge_fleet as edge_fleet_pg
from app.services.pg.edge_fleet import default_edge_session as session


def _store():
    return edge_fleet_pg if account_mode.use_postgres() else edge_fleet_memory


def get_release_for_station(
    channel: str = "stable",
    station_code: str | None = None,
    current_version: str | None = None,
    *,
    outbox_pending: int | None = None,
    record_check: bool = False,
    station_id: UUID | None = None,
) -> EdgeReleaseOut:
    return _store().get_release_for_station(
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
    return _store().publish_release(
        manifest,
        canary_stations=canary_stations,
        ring1_stations=ring1_stations,
    )


def record_heartbeat(hb: EdgeHeartbeatIn) -> EdgeHeartbeatAck:
    return _store().record_heartbeat(hb)


def fleet_summary() -> EdgeFleetSummaryOut:
    return _store().fleet_summary()


__all__ = [
    "canonical_release_payload",
    "fleet_summary",
    "get_release_for_station",
    "normalize_channel",
    "parse_version_tuple",
    "publish_release",
    "record_heartbeat",
    "reset_edge_fleet",
    "restore_snapshot",
    "session",
    "sign_release_ed25519",
    "sign_release_manifest",
    "snapshot",
    "verify_release_ed25519",
    "verify_release_signature",
]
