"""Общие примитивы сессий и транзакций для PostgreSQL-адаптера."""

from __future__ import annotations

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.domain.errors import ConflictError


def session() -> Session:
    return SessionLocal()


def commit_or_conflict(db: Session, detail: str) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError(detail) from exc
