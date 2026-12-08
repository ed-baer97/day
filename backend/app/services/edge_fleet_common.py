"""Общая доменно-сервисная логика реестра релизов station-edge без привязки к СУБД."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from app.config import get_settings
from app.domain.edge_release import (
    derive_ed25519_public_key,
    normalize_channel,
    parse_version_tuple,
    sign_release_ed25519,
    sign_release_manifest,
    verify_release_ed25519,
    verify_release_signature,
)
from app.domain.errors import ValidationError
from app.schemas.ingest import (
    EdgeFleetSummaryOut,
    EdgeNodeStatus,
    EdgeReleaseManifest,
    EdgeReleaseOut,
)

RING_ORDER = ("ring0", "ring1", "ring2")
ZERO_SHA256 = "0" * 64


def utc_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def prepare_signed_manifest(manifest: EdgeReleaseManifest) -> EdgeReleaseManifest:
    cleaned_sha = manifest.sha256.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", cleaned_sha) or cleaned_sha == ZERO_SHA256:
        raise ValidationError("укажите реальный SHA-256 артефакта (64 hex-символа, не нули)")

    ring = normalize_channel(manifest.channel)
    settings = get_settings()
    priv_key = settings.edge_release_private_key.strip()
    pub_key = settings.edge_release_public_key.strip()
    hmac_key = settings.edge_release_signing_key.strip()
    sig_in = (manifest.signature or "").strip()

    updates: dict[str, object] = {"channel": ring, "sha256": cleaned_sha}
    if priv_key or pub_key:
        effective_pub = pub_key or derive_ed25519_public_key(priv_key)
        if sig_in:
            if not verify_release_ed25519(
                manifest.version,
                cleaned_sha,
                manifest.min_version,
                sig_in,
                effective_pub,
                channel=ring,
                artifact_url=manifest.artifact_url,
            ):
                raise ValidationError("неверная подпись релиза (Ed25519)")
            updates["signature"] = sig_in.lower()
        elif priv_key:
            updates["signature"] = sign_release_ed25519(
                manifest.version,
                cleaned_sha,
                manifest.min_version,
                priv_key,
                channel=ring,
                artifact_url=manifest.artifact_url,
            )
        else:
            raise ValidationError("укажите подпись Ed25519 или EDGE_RELEASE_PRIVATE_KEY")
    elif hmac_key:
        if sig_in:
            if not verify_release_signature(
                manifest.version,
                cleaned_sha,
                manifest.min_version,
                sig_in,
                hmac_key,
                channel=ring,
                artifact_url=manifest.artifact_url,
            ):
                raise ValidationError("неверная подпись релиза")
            updates["signature"] = sig_in.lower()
        else:
            updates["signature"] = sign_release_manifest(
                manifest.version,
                cleaned_sha,
                manifest.min_version,
                hmac_key,
                channel=ring,
                artifact_url=manifest.artifact_url,
            )
    elif sig_in:
        updates["signature"] = sig_in.lower()
    elif settings.use_postgres:
        raise ValidationError(
            "для публикации OTA-релиза в ACCOUNT_STORE=postgres задайте EDGE_RELEASE_PRIVATE_KEY "
            "(или передайте подписанный манифест с EDGE_RELEASE_PUBLIC_KEY)"
        )

    return manifest.model_copy(update=updates)


def resolve_target_from_state(
    releases: dict[str, EdgeReleaseManifest],
    ring0_stations: set[str],
    ring1_stations: set[str],
    channel: str,
    station_code: str | None,
) -> tuple[str, EdgeReleaseManifest | None]:
    normalized_code = station_code.strip() if station_code else ""
    if normalized_code and normalized_code in ring0_stations:
        ring = "ring0"
    elif normalized_code and normalized_code in ring1_stations:
        ring = "ring1"
    else:
        ring = normalize_channel(channel)

    if ring == "ring0":
        order = ("ring0", "ring1", "ring2")
    elif ring == "ring1":
        order = ("ring1", "ring2")
    else:
        order = ("ring2",)

    candidates = [releases[item] for item in order if item in releases]
    if not candidates:
        return ring, None
    return ring, max(candidates, key=lambda rel: parse_version_tuple(rel.version))


def release_out(
    target_ring: str,
    target: EdgeReleaseManifest | None,
    current_version: str | None,
) -> tuple[EdgeReleaseOut, bool]:
    if target is None:
        return (
            EdgeReleaseOut(
                published=False,
                version="",
                artifact_url="",
                sha256="",
                channel=target_ring,
                min_version=None,
                notes="Релиз для кольца ещё не опубликован",
                signature=None,
                update_required=False,
            ),
            False,
        )
    update_required = bool(
        current_version and parse_version_tuple(target.version) > parse_version_tuple(current_version)
    )
    return (
        EdgeReleaseOut(
            published=True,
            version=target.version,
            artifact_url=target.artifact_url,
            sha256=target.sha256,
            channel=target.channel,
            min_version=target.min_version,
            notes=target.notes,
            signature=target.signature,
            update_required=update_required,
        ),
        update_required,
    )


def replace_ring_stations(
    target_set: set[str],
    other_set: set[str],
    codes: list[str] | None,
) -> None:
    if codes is None:
        return
    target_set.clear()
    for code in codes:
        cleaned = code.strip()
        if cleaned:
            target_set.add(cleaned)
            other_set.discard(cleaned)


def build_fleet_summary(
    releases: dict[str, EdgeReleaseManifest],
    ring0: set[str],
    ring1: set[str],
    nodes: list[EdgeNodeStatus],
) -> EdgeFleetSummaryOut:
    nodes_out: list[EdgeNodeStatus] = []
    up_to_date_count = 0
    for node in sorted(nodes, key=lambda item: item.station_code):
        target_ring, target = resolve_target_from_state(
            releases, ring0, ring1, node.channel, node.station_code
        )
        if target is None:
            is_fresh = True
            target_version = node.current_version
            eff_channel = target_ring
        else:
            is_fresh = parse_version_tuple(node.current_version) >= parse_version_tuple(target.version)
            target_version = target.version
            eff_channel = target.channel
        if is_fresh:
            up_to_date_count += 1
        nodes_out.append(
            node.model_copy(
                update={
                    "target_version": target_version,
                    "channel": eff_channel,
                    "up_to_date": is_fresh,
                }
            )
        )
    total = len(nodes_out)
    releases_map: dict[str, EdgeReleaseManifest] = {}
    for ring in RING_ORDER:
        if ring in releases:
            releases_map[ring] = releases[ring]
    if "ring0" in releases:
        releases_map["canary"] = releases["ring0"]
    if "ring2" in releases:
        releases_map["stable"] = releases["ring2"]
    return EdgeFleetSummaryOut(
        total_nodes=total,
        up_to_date_nodes=up_to_date_count,
        outdated_nodes=total - up_to_date_count,
        releases=releases_map,
        canary_stations=sorted(ring0),
        ring1_stations=sorted(ring1),
        nodes=nodes_out,
    )
