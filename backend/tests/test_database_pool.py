"""Пул Postgres и statement_timeout задаются только движку приложения."""

from app.config import get_settings


def test_postgres_engine_limits_pool_and_statements(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://lpg:lpg@localhost:5432/lpg_trace")
    monkeypatch.setenv("DB_POOL_SIZE", "4")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "6")
    monkeypatch.setenv("DB_POOL_RECYCLE_SECONDS", "120")
    monkeypatch.setenv("DB_STATEMENT_TIMEOUT_MS", "15000")
    get_settings.cache_clear()

    import app.database as database

    captured: dict = {}

    def fake_create(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(database, "create_engine", fake_create)
    database._engine = None
    database._engine_url = None
    database._session_factory = None
    try:
        database.get_engine()
        options = captured["kwargs"]
        assert options["pool_pre_ping"] is True
        assert options["pool_size"] == 4
        assert options["max_overflow"] == 6
        assert options["pool_recycle"] == 120
        assert options["connect_args"]["options"] == "-c statement_timeout=15000"
    finally:
        database._engine = None
        database._engine_url = None
        database._session_factory = None
        get_settings.cache_clear()
