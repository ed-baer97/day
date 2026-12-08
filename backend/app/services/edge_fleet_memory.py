"""In-memory адаптер реестра OTA-релизов и мониторинга парка station-edge."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from uuid import UUID

from app.domain.edge_release import normalize_channel
from app.schemas.ingest import (
    EdgeFleetSummaryOut,
    EdgeHeartbeatAck,
    EdgeHeartbeatIn,
    EdgeNodeStatus,
    EdgeReleaseManifest,
    EdgeReleaseOut,
)
from app.services.edge_fleet_common import (
    RING_ORDER,
    ZERO_SHA256,
    build_fleet_summary,
    prepare_signed_manifest,
    release_out,
    replace_ring_stations,
    resolve_target_from_state,
)
from app.services.memory_state import persist, register_store

_LOCK = threading.RLock()
_RELEASES: dict[str, EdgeReleaseManifest] = {}
_RING0_STATIONS: set[str] = set()
_RING1_STATIONS: set[str] = set()
_NODES: dict[str, EdgeNodeStatus] = {}


def _upsert_node_memory(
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
    prev = _NODES.get(code)
    resolved_id = station_id if station_id is not None else (None if prev is None else prev.station_id)
    _NODES[code] = EdgeNodeStatus(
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
        last_seen_at=datetime.now(timezone.utc),
    )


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
    should_persist = False
    with _LOCK:
        target_ring, target = resolve_target_from_state(
            _RELEASES, _RING0_STATIONS, _RING1_STATIONS, safe_channel, station_code
        )
        out, update_required = release_out(target_ring, target, current_version)
        if record_check and station_code and current_version:
            code = station_code.strip()
            if code:
                prev = _NODES.get(code)
                up_to_date = not update_required
                effective_target = target.version if target is not None else current_version.strip()
                _upsert_node_memory(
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
                should_persist = True
    if should_persist:
        persist()
    return out


def publish_release(
    manifest: EdgeReleaseManifest,
    *,
    canary_stations: list[str] | None = None,
    ring1_stations: list[str] | None = None,
) -> EdgeReleaseManifest:
    stored = prepare_signed_manifest(manifest)
    with _LOCK:
        _RELEASES[stored.channel] = stored
        replace_ring_stations(_RING0_STATIONS, _RING1_STATIONS, canary_stations)
        replace_ring_stations(_RING1_STATIONS, _RING0_STATIONS, ring1_stations)
    persist()
    return stored


def record_heartbeat(hb: EdgeHeartbeatIn) -> EdgeHeartbeatAck:
    with _LOCK:
        release = get_release_for_station(
            channel=hb.channel,
            station_code=hb.station_code,
            current_version=hb.current_version,
        )
        up_to_date = not release.update_required
        target_version = release.version if release.published else hb.current_version.strip()
        _upsert_node_memory(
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
        ack = EdgeHeartbeatAck(
            accepted=True,
            update_required=not up_to_date,
            release=release,
        )
    persist()
    return ack


def fleet_summary() -> EdgeFleetSummaryOut:
    with _LOCK:
        return build_fleet_summary(
            dict(_RELEASES),
            set(_RING0_STATIONS),
            set(_RING1_STATIONS),
            list(_NODES.values()),
        )


def reset_edge_fleet() -> None:
    with _LOCK:
        _RELEASES.clear()
        _RING0_STATIONS.clear()
        _RING1_STATIONS.clear()
        _NODES.clear()


def snapshot() -> dict:
    with _LOCK:
        return {
            "releases": {ring: rel.model_dump(mode="json") for ring, rel in _RELEASES.items()},
            "ring0_stations": sorted(_RING0_STATIONS),
            "ring1_stations": sorted(_RING1_STATIONS),
            "nodes": [node.model_dump(mode="json") for node in _NODES.values()],
        }


def restore_snapshot(data: dict) -> None:
    if not isinstance(data, dict):
        return
    with _LOCK:
        releases = data.get("releases")
        if isinstance(releases, dict):
            restored_releases: dict[str, EdgeReleaseManifest] = {}
            for ring in RING_ORDER:
                raw_rel = releases.get(ring)
                if isinstance(raw_rel, dict):
                    rel = EdgeReleaseManifest.model_validate(raw_rel)
                    if rel.sha256.strip().lower() != ZERO_SHA256:
                        restored_releases[ring] = rel
            _RELEASES.clear()
            _RELEASES.update(restored_releases)
        if "ring0_stations" in data and isinstance(data["ring0_stations"], list):
            _RING0_STATIONS.clear()
            _RING1_STATIONS.clear()
            replace_ring_stations(
                _RING0_STATIONS, _RING1_STATIONS, [str(x) for x in data["ring0_stations"]]
            )
        if "ring1_stations" in data and isinstance(data["ring1_stations"], list):
            replace_ring_stations(
                _RING1_STATIONS, _RING0_STATIONS, [str(x) for x in data["ring1_stations"]]
            )
        if "nodes" in data and isinstance(data["nodes"], list):
            _NODES.clear()
            for raw_node in data["nodes"]:
                node = EdgeNodeStatus.model_validate(raw_node)
                _NODES[node.station_code] = node


register_store("edge_fleet", snapshot, restore_snapshot)
