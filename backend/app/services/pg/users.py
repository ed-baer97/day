"""PostgreSQL-репозиторий владельцев и кассиров АГЗС."""

from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.domain.entities import StationOwner
from app.domain.errors import ConflictError, NotFoundError, ValidationError
from app.models.station import Station, StationUser
from app.services.account_helpers import (
    clean_owner_username,
    require_owner_password,
    require_user_password,
)
from app.services.passwords import hash_password, verify_dummy_password, verify_password
from app.services.pg.common import commit_or_conflict, session


def _to_station_owner(rows: list[StationUser]) -> StationOwner:
    first = rows[0]
    kind = getattr(first, "kind", None) or "owner"
    return StationOwner(
        id=first.id,
        station_id=first.station_id,
        username=first.username,
        password_hash=first.password_hash,
        kind=kind,
        station_ids=[row.station_id for row in rows],
    )


def _lock_username(db: Session, cleaned_username: str) -> None:
    """Сериализует создание/изменение учётных записей с одинаковым username в PostgreSQL."""
    get_bind = getattr(db, "get_bind", None)
    bind = get_bind() if callable(get_bind) else None
    if bind is not None and getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
        db.execute(
            select(func.pg_advisory_xact_lock(func.hashtext(f"station_user:{cleaned_username}")))
        )


def _require_all_stations_exist(db: Session, station_ids: list[UUID]) -> None:
    found_ids = set(db.scalars(select(Station.id).where(Station.id.in_(station_ids))).all())
    if len(found_ids) != len(station_ids):
        raise NotFoundError("Station not found")


def list_station_users(station_id: UUID) -> list[StationOwner]:
    with session() as db:
        if db.get(Station, station_id) is None:
            raise NotFoundError("Station not found")
        rows = list(
            db.scalars(
                select(StationUser).where(
                    StationUser.station_id == station_id,
                    StationUser.kind == "owner",
                )
            ).all()
        )
        return [_to_station_owner([row]) for row in rows]


def create_station_user(station_id: UUID, username: str, password: str) -> StationOwner:
    cleaned = clean_owner_username(
        username,
        get_settings().admin_username,
        empty_detail="укажите логин владельца",
    )
    with session() as db:
        _lock_username(db, cleaned)
        if db.get(Station, station_id) is None:
            raise NotFoundError("Station not found")
        existing = list(
            db.scalars(
                select(StationUser).where(StationUser.username == cleaned).with_for_update()
            ).all()
        )
        if existing:
            if existing[0].kind != "owner":
                raise ConflictError("логин уже занят кассиром")
            already = next((row for row in existing if row.station_id == station_id), None)
            if already is None:
                row = StationUser(
                    id=uuid4(),
                    station_id=station_id,
                    username=cleaned,
                    password_hash=existing[0].password_hash,
                    kind="owner",
                )
                db.add(row)
                commit_or_conflict(db, "пользователь с таким логином уже существует")
                db.refresh(row)
                existing.append(row)
            return _to_station_owner(existing)
        require_owner_password(password)
        row = StationUser(
            id=uuid4(),
            station_id=station_id,
            username=cleaned,
            password_hash=hash_password(password),
            kind="owner",
        )
        db.add(row)
        commit_or_conflict(db, "пользователь с таким логином уже существует")
        db.refresh(row)
        return _to_station_owner([row])


def authenticate_station_user(username: str, password: str) -> StationOwner | None:
    cleaned = username.strip().lower()
    if not cleaned:
        return None
    with session() as db:
        rows = list(
            db.scalars(
                select(StationUser)
                .where(StationUser.username == cleaned)
                .order_by(StationUser.created_at)
            ).all()
        )
        if not rows:
            verify_dummy_password(password)
            return None
        if not verify_password(password, rows[0].password_hash):
            return None
        return _to_station_owner(rows)


def has_owner(username: str) -> bool:
    cleaned = username.strip().lower()
    if not cleaned:
        return False
    with session() as db:
        row = db.scalar(
            select(StationUser).where(
                StationUser.username == cleaned,
                StationUser.kind == "owner",
            )
        )
        return row is not None


def list_all_owners() -> list[StationOwner]:
    with session() as db:
        rows = list(
            db.scalars(
                select(StationUser)
                .where(StationUser.kind == "owner")
                .order_by(StationUser.username, StationUser.created_at)
            ).all()
        )
        grouped: dict[str, list[StationUser]] = {}
        for row in rows:
            grouped.setdefault(row.username, []).append(row)
        return [_to_station_owner(grouped[name]) for name in sorted(grouped.keys())]


def create_owner_account(username: str, password: str, station_ids: list[UUID]) -> StationOwner:
    cleaned = clean_owner_username(
        username,
        get_settings().admin_username,
        empty_detail="укажите логин владельца",
    )
    require_owner_password(password)
    unique_ids = list(dict.fromkeys(station_ids))
    if not unique_ids:
        raise ValidationError("укажите хотя бы одну АГЗС")
    with session() as db:
        _lock_username(db, cleaned)
        existing_user = db.scalar(
            select(StationUser).where(StationUser.username == cleaned).with_for_update()
        )
        if existing_user is not None:
            if existing_user.kind != "owner":
                raise ConflictError("логин уже занят кассиром")
            raise ConflictError("владелец с таким логином уже существует")
        _require_all_stations_exist(db, unique_ids)
        pwd_hash = hash_password(password)
        created_rows: list[StationUser] = []
        for sid in unique_ids:
            row = StationUser(
                id=uuid4(),
                station_id=sid,
                username=cleaned,
                password_hash=pwd_hash,
                kind="owner",
            )
            db.add(row)
            created_rows.append(row)
        commit_or_conflict(db, "владелец с таким логином уже существует")
        for row in created_rows:
            db.refresh(row)
        return _to_station_owner(created_rows)


def update_owner_account(
    username: str,
    *,
    station_ids: list[UUID] | None = None,
    password: str | None = None,
) -> StationOwner:
    cleaned = username.strip().lower()
    if not cleaned:
        raise NotFoundError("владелец не найден")
    with session() as db:
        _lock_username(db, cleaned)
        rows = list(
            db.scalars(
                select(StationUser)
                .where(StationUser.username == cleaned, StationUser.kind == "owner")
                .order_by(StationUser.created_at)
                .with_for_update()
            ).all()
        )
        if not rows:
            raise NotFoundError("владелец не найден")
        pwd_hash = rows[0].password_hash
        if password is not None:
            require_owner_password(password)
            pwd_hash = hash_password(password)
            for row in rows:
                row.password_hash = pwd_hash
        if station_ids is not None:
            unique_ids = list(dict.fromkeys(station_ids))
            if not unique_ids:
                raise ValidationError("оставьте хотя бы одну АГЗС или удалите владельца")
            _require_all_stations_exist(db, unique_ids)
            target_set = set(unique_ids)
            existing_by_sid = {row.station_id: row for row in rows}
            for sid, row in existing_by_sid.items():
                if sid not in target_set:
                    db.delete(row)
            kept = [row for row in rows if row.station_id in target_set]
            for sid in unique_ids:
                if sid not in existing_by_sid:
                    new_row = StationUser(
                        id=uuid4(),
                        station_id=sid,
                        username=cleaned,
                        password_hash=pwd_hash,
                        kind="owner",
                    )
                    db.add(new_row)
                    kept.append(new_row)
            rows = kept
        db.commit()
        for row in rows:
            db.refresh(row)
        return _to_station_owner(rows)


def detach_station_user(station_id: UUID, username: str) -> None:
    cleaned = username.strip().lower()
    with session() as db:
        _lock_username(db, cleaned)
        if db.get(Station, station_id) is None:
            raise NotFoundError("Station not found")
        row = db.scalar(
            select(StationUser).where(
                StationUser.station_id == station_id,
                StationUser.username == cleaned,
                StationUser.kind == "owner",
            )
        )
        if row is None:
            raise NotFoundError("владелец не привязан к этой АГЗС")
        db.delete(row)
        db.commit()


def delete_owner_account(username: str) -> None:
    cleaned = username.strip().lower()
    with session() as db:
        _lock_username(db, cleaned)
        rows = list(
            db.scalars(
                select(StationUser).where(
                    StationUser.username == cleaned,
                    StationUser.kind == "owner",
                )
            ).all()
        )
        if not rows:
            raise NotFoundError("владелец не найден")
        for row in rows:
            db.delete(row)
        db.commit()


def list_station_cashiers(station_id: UUID) -> list[StationOwner]:
    with session() as db:
        if db.get(Station, station_id) is None:
            raise NotFoundError("Station not found")
        rows = list(
            db.scalars(
                select(StationUser)
                .where(
                    StationUser.station_id == station_id,
                    StationUser.kind == "cashier",
                )
                .order_by(StationUser.username)
            ).all()
        )
        return [_to_station_owner([row]) for row in rows]


def list_cashiers_for_stations(station_ids: list[UUID] | None = None) -> list[StationOwner]:
    with session() as db:
        stmt = select(StationUser).where(StationUser.kind == "cashier")
        if station_ids is not None:
            if not station_ids:
                return []
            stmt = stmt.where(StationUser.station_id.in_(station_ids))
        rows = list(db.scalars(stmt.order_by(StationUser.username)).all())
        return [_to_station_owner([row]) for row in rows]


def create_station_cashier(station_id: UUID, username: str, password: str) -> StationOwner:
    cleaned = clean_owner_username(
        username,
        get_settings().admin_username,
        empty_detail="укажите логин кассира",
    )
    require_user_password(password, "кассира")
    with session() as db:
        _lock_username(db, cleaned)
        if db.get(Station, station_id) is None:
            raise NotFoundError("Station not found")
        if db.scalar(select(StationUser).where(StationUser.username == cleaned).with_for_update()) is not None:
            raise ConflictError("пользователь с таким логином уже существует")
        row = StationUser(
            id=uuid4(),
            station_id=station_id,
            username=cleaned,
            password_hash=hash_password(password),
            kind="cashier",
        )
        db.add(row)
        commit_or_conflict(db, "пользователь с таким логином уже существует")
        db.refresh(row)
        return _to_station_owner([row])


def update_station_cashier(
    station_id: UUID,
    username: str,
    *,
    password: str | None = None,
    new_station_id: UUID | None = None,
) -> StationOwner:
    cleaned = username.strip().lower()
    if not cleaned:
        raise NotFoundError("кассир не найден")
    with session() as db:
        _lock_username(db, cleaned)
        if db.get(Station, station_id) is None:
            raise NotFoundError("Station not found")
        row = db.scalar(
            select(StationUser).where(
                StationUser.station_id == station_id,
                StationUser.username == cleaned,
                StationUser.kind == "cashier",
            )
        )
        if row is None:
            raise NotFoundError("кассир не найден")
        if password is not None:
            require_user_password(password, "кассира")
            row.password_hash = hash_password(password)
        if new_station_id is not None:
            if db.get(Station, new_station_id) is None:
                raise NotFoundError("Station not found")
            row.station_id = new_station_id
        commit_or_conflict(db, "пользователь с таким логином уже существует")
        db.refresh(row)
        return _to_station_owner([row])


def delete_station_cashier(station_id: UUID, username: str) -> None:
    cleaned = username.strip().lower()
    with session() as db:
        _lock_username(db, cleaned)
        if db.get(Station, station_id) is None:
            raise NotFoundError("Station not found")
        row = db.scalar(
            select(StationUser).where(
                StationUser.station_id == station_id,
                StationUser.username == cleaned,
                StationUser.kind == "cashier",
            )
        )
        if row is None:
            raise NotFoundError("кассир не найден")
        db.delete(row)
        db.commit()
