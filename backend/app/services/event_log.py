"""Журнал расхождений: делегирует потокобезопасному хранилищу balance_log."""

from __future__ import annotations

from uuid import UUID

from app.services.balance_log import (
    generated_events,
    get_event_mem,
    list_events_mem,
    resolve_event_mem,
)


def all_events() -> list[dict]:
    return generated_events()


def list_events(station_id: UUID | None = None, unresolved_only: bool = False) -> list[dict]:
    return list_events_mem(station_id=station_id, unresolved_only=unresolved_only)


def get_event(event_id: UUID) -> dict | None:
    return get_event_mem(event_id)


def resolve_event(event_id: UUID, note: str | None) -> dict | None:
    return resolve_event_mem(event_id, note)
