"""Доменные типы и узлы цепочки цифрового следа партии СУГ."""

from __future__ import annotations

import enum


class BatchStatus(str, enum.Enum):
    formed = "formed"
    in_transit = "in_transit"
    delivered = "delivered"
    partially_sold = "partially_sold"
    closed = "closed"


class TrailNodeType(str, enum.Enum):
    supplier = "supplier"
    factory = "factory"
    batch = "batch"
    truck = "truck"
    route = "route"
    station = "station"
    tank = "tank"
    dispense = "dispense"
    sale = "sale"


TRAIL_CHAIN: tuple[TrailNodeType, ...] = (
    TrailNodeType.supplier,
    TrailNodeType.factory,
    TrailNodeType.batch,
    TrailNodeType.truck,
    TrailNodeType.route,
    TrailNodeType.station,
    TrailNodeType.tank,
    TrailNodeType.dispense,
    TrailNodeType.sale,
)


def trail_chain_labels() -> list[str]:
    return [n.value for n in TRAIL_CHAIN]
