"""Общие примитивы сессий и транзакций для PostgreSQL-адаптера."""

from __future__ import annotations

import sys

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.domain.errors import ConflictError


def session() -> Session:
    pa = sys.modules.get("app.services.postgres_account")
    if pa is not None:
        patched = getattr(pa, "session", None)
        if patched is not None and patched is not session:
            return patched()
    return SessionLocal()


def commit_or_conflict(db: Session, detail: str) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError(detail) from exc
