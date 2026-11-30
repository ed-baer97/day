"""Шкала пустого резервуара: 0% только после подтверждения кассира."""

from app.services.account import set_station_gas_empty
from app.services.board_cache import invalidate_public_board_cache
from app.services.catalog import clear_gas_empty_if_refilled, list_stations
from app.services.public_board import list_public_stations


def test_public_board_keeps_cashier_empty_flag():
    station = next(row for row in list_stations() if row.is_active)
    try:
        assert set_station_gas_empty(station.id, True) is True
        invalidate_public_board_cache()
        published = next(row for row in list_public_stations() if row.code == station.code)
        assert published.gas_empty is True
        clear_gas_empty_if_refilled(station.id, 0.4)
        assert next(row for row in list_stations() if row.id == station.id).gas_empty is True
        clear_gas_empty_if_refilled(station.id, 1.0)
        assert next(row for row in list_stations() if row.id == station.id).gas_empty is True
        clear_gas_empty_if_refilled(station.id, 2)
        assert next(row for row in list_stations() if row.id == station.id).gas_empty is False
    finally:
        set_station_gas_empty(station.id, False)
        invalidate_public_board_cache()
