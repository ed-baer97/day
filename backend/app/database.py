"""SQLAlchemy engine and session helpers (lazy engine creation for memory-mode isolation)."""

from __future__ import annotations

import threading
from collections.abc import Generator
from typing import Any

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


_engine_lock = threading.Lock()
_engine: Engine | None = None
_engine_url: str | None = None
_session_factory: sessionmaker[Session] | None = None


def _engine_options(url: str) -> dict[str, Any]:
    settings = get_settings()
    options: dict[str, Any] = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        return options
    options["pool_size"] = settings.db_pool_size
    options["max_overflow"] = settings.db_max_overflow
    options["pool_recycle"] = settings.db_pool_recycle_seconds
    timeout_ms = settings.db_statement_timeout_ms
    if timeout_ms > 0:
        options["connect_args"] = {"options": f"-c statement_timeout={int(timeout_ms)}"}
    return options


def get_engine() -> Engine:
    global _engine, _engine_url, _session_factory
    url = get_settings().database_url
    with _engine_lock:
        if _engine is None or _engine_url != url:
            _engine = create_engine(url, **_engine_options(url))
            _engine_url = url
            _session_factory = sessionmaker(autocommit=False, autoflush=False, bind=_engine)
        return _engine


def SessionLocal() -> Session:  # noqa: N802
    get_engine()
    assert _session_factory is not None
    return _session_factory()


def __getattr__(name: str) -> Any:
    if name == "engine":
        return get_engine()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
