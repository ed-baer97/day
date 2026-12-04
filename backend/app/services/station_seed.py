"""Стартовый справочник АГЗС Мангистауской области.

Координаты публичных станций взяты из 2ГИС (регион Актау, ноябрь 2026).
Своя АГЗС «12 мкр» остаётся отдельной записью с прежним id.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from uuid import UUID

_DATA = Path(__file__).resolve().parents[1] / "data" / "mangystau_agzs.json"


@dataclass(frozen=True)
class SeedStation:
    id: UUID
    code: str
    name: str
    address: str
    lat: float
    lon: float
    columns_mode: str
    columns_count: int


HOME_STATION = SeedStation(
    id=UUID("a1111111-1111-1111-1111-111111111101"),
    code="AGZS-AKT-12",
    name="АГЗС Актау · 12 мкр",
    address="Актау, 12 микрорайон",
    lat=43.6479,
    lon=51.2480,
    columns_mode="virtual",
    columns_count=2,
)


def _from_row(row: dict) -> SeedStation:
    return SeedStation(
        id=UUID(str(row["id"])),
        code=str(row["code"]),
        name=str(row["name"]),
        address=str(row["address"]),
        lat=float(row["lat"]),
        lon=float(row["lon"]),
        columns_mode=str(row.get("columns_mode") or "none"),
        columns_count=2 if row.get("columns_count") is None else int(row["columns_count"]),
    )


@lru_cache(maxsize=1)
def iter_seed_stations() -> tuple[SeedStation, ...]:
    payload = json.loads(_DATA.read_text(encoding="utf-8"))
    public = tuple(_from_row(row) for row in payload["stations"])
    stations = (HOME_STATION, *public)
    codes = [row.code for row in stations]
    ids = [row.id for row in stations]
    if len(codes) != len(set(codes)) or len(ids) != len(set(ids)):
        raise RuntimeError("в справочнике АГЗС повторяются код или id")
    return stations


def seed_codes() -> set[str]:
    return {row.code for row in iter_seed_stations()}


def seed_station_count() -> int:
    return len(iter_seed_stations())
