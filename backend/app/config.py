"""Application settings."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

from app import __version__
from app.domain.policy import SENSOR_POLL_SECONDS, SENSOR_STALE_SECONDS


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Цифровой след LPG"
    app_version: str = __version__
    api_prefix: str = "/api/v1"
    debug: bool = False

    database_url: str = "postgresql+psycopg://lpg:lpg@localhost:5432/lpg_trace"
    # Пул одного воркера uvicorn. statement_timeout задаётся только соединению приложения.
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_recycle_seconds: int = 1800
    db_statement_timeout_ms: int = 30_000
    cors_origins: str = "http://localhost:5173,http://localhost:3000"

    # memory — тесты и локальный стенд. postgres — площадка.
    account_store: str = "memory"

    # Файл учёта: заправки, резервуары, токены, шкала, книга остатка.
    # Пусто — только память процесса (локальный запуск и тесты).
    # На площадке с ACCOUNT_STORE=postgres файл читается один раз при пустой базе.
    state_path: str = ""

    # Публичный адрес сайта для карточки резервуара и скрипта Shelly.
    public_base_url: str = "http://localhost:8000"

    # Пусто — анонимный доступ закрыт (приёму нужен токен устройства или сессия админа).
    # ALLOW_ANONYMOUS_INGEST=true — только для локального стенда и тестов.
    ingest_token: str = ""
    gps_ingest_token: str = ""
    allow_anonymous_ingest: bool = False

    # Как часто сервер и скрипт Shelly снимают напряжение. Витрина обновляется чаще.
    # Env перекрывает.
    shelly_poll_seconds: float = SENSOR_POLL_SECONDS
    # На площадке выключено (SHELLY_POLLER_ENABLED=false): датчик доступен только в LAN станции.
    shelly_poller_enabled: bool = True

    # Нет замера дольше порога — на витрине «нет связи». Env перекрывает.
    sensor_stale_seconds: float = SENSOR_STALE_SECONDS

    # Выступление: Aibi и Aida выглядят как живые с 1 ноября 2026.
    # Вырезать — удалить app/services/demo_live_stations.py и вызовы overlay, затем убрать этот флаг.
    # На postgres не включается, даже если переменная задана.
    lpg_demo_stations: bool = False

    # Вход в учёт. На площадке задайте свои ADMIN_USERNAME, ADMIN_PASSWORD и AUTH_SECRET.
    admin_username: str = "admin"
    admin_password: str = "lpg-admin"
    auth_secret: str = "lpg-dev-secret-change-me"
    auth_disabled: bool = False

    # Ключи криптоподписи OTA-релизов station-edge: Ed25519 (основной) и legacy HMAC.
    edge_release_private_key: str = ""
    edge_release_public_key: str = ""
    edge_release_signing_key: str = ""

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def use_postgres(self) -> bool:
        return self.account_store.strip().lower() == "postgres"

    @property
    def ingest_level_path(self) -> str:
        return f"{self.api_prefix.rstrip('/')}/ingest/level"

    @property
    def ingest_level_url(self) -> str:
        return f"{self.public_base_url.rstrip('/')}{self.ingest_level_path}"

    def validate_production_secrets(self) -> None:
        """Запрещает запуск в postgres-режиме с небезопасными настройками, дефолтами или обходами."""
        if not self.use_postgres:
            return
        if self.auth_disabled:
            raise RuntimeError(
                "AUTH_DISABLED=true недопустим для ACCOUNT_STORE=postgres: "
                "отключите AUTH_DISABLED на боевом сервере"
            )
        if self.allow_anonymous_ingest:
            raise RuntimeError(
                "ALLOW_ANONYMOUS_INGEST=true недопустим для ACCOUNT_STORE=postgres: "
                "используйте токены устройств"
            )
        if ":" in self.admin_username:
            raise RuntimeError("ADMIN_USERNAME не должен содержать символ ':'")
        admin_pwd = self.admin_password.strip()
        if (
            admin_pwd in {"lpg-admin", "change-me"}
            or admin_pwd.lower().startswith("replace-with-")
            or len(admin_pwd) < 8
        ):
            raise RuntimeError(
                "Небезопасный ADMIN_PASSWORD для ACCOUNT_STORE=postgres: "
                "задайте собственный пароль длиной не менее 8 символов в .env"
            )
        secret = self.auth_secret.strip()
        if (
            secret in {"lpg-dev-secret-change-me", "change-me"}
            or secret.lower().startswith("replace-with-")
            or len(secret) < 16
        ):
            raise RuntimeError(
                "Небезопасный AUTH_SECRET для ACCOUNT_STORE=postgres: "
                "задайте собственный секрет длиной не менее 16 символов в .env"
            )
        for env_name, raw_tok in (
            ("INGEST_TOKEN", self.ingest_token),
            ("GPS_INGEST_TOKEN", self.gps_ingest_token),
            ("EDGE_RELEASE_PRIVATE_KEY", self.edge_release_private_key),
            ("EDGE_RELEASE_PUBLIC_KEY", self.edge_release_public_key),
            ("EDGE_RELEASE_SIGNING_KEY", self.edge_release_signing_key),
        ):
            tok = raw_tok.strip()
            if tok and (tok == "change-me" or tok.lower().startswith("replace-with-")):
                raise RuntimeError(
                    f"Небезопасный {env_name} для ACCOUNT_STORE=postgres: "
                    f"замените шаблонное значение в .env"
                )
        hmac_rel_key = self.edge_release_signing_key.strip()
        if hmac_rel_key and len(hmac_rel_key) < 16:
            raise RuntimeError(
                "Небезопасный EDGE_RELEASE_SIGNING_KEY для ACCOUNT_STORE=postgres: "
                "длина секрета должна быть не менее 16 символов"
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()
