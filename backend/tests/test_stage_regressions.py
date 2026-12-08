"""Регрессионные тесты для критических исправлений безопасности и паритета (без сокетов)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from app.auth import issue_token, read_principal
from app.domain.errors import NotFoundError, ValidationError
from app.schemas.ingest import DispenseIngest
from app.services import postgres_account
from app.services.account_helpers import clean_owner_username


def test_username_rejects_colon_and_whitespace_and_token_parser_rejects_extra_colons():
    with pytest.raises(ValidationError):
        clean_owner_username("x:admin:", "admin")
    with pytest.raises(ValidationError):
        clean_owner_username("bad user", "admin")

    with pytest.raises(ValueError):
        issue_token("x:admin:", "secret-1234567890", role="cashier", station_id=uuid4())

    # Старый или вручную подделанный payload с >5 частями не должен парситься
    import base64
    import hashlib
    import hmac

    payload = f"9999999999:nonce:x:admin::{uuid4()}".encode()
    sig = hmac.new(b"secret-1234567890", payload, hashlib.sha256).hexdigest()
    blob = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    assert read_principal(f"{blob}.{sig}", "secret-1234567890") is None


def test_insert_once_reraises_non_duplicate_integrity_error():
    class _Nested:
        def rollback(self) -> None:
            pass

        def commit(self) -> None:
            pass

    class _FakeDb:
        def begin_nested(self) -> _Nested:
            return _Nested()

        def add(self, _row: object) -> None:
            pass

        def flush(self) -> None:
            raise IntegrityError("INSERT", {}, Exception("fk violation"))

        def scalar(self, _stmt: object):
            return None

    with pytest.raises(IntegrityError):
        postgres_account._insert_once(_FakeDb(), object(), object())


def test_postgres_accept_dispense_missing_station_raises_404_and_preserves_batch_id():
    added: list[object] = []

    class _Nested:
        def rollback(self) -> None:
            pass

        def commit(self) -> None:
            pass

    class _FakeDb:
        def scalar(self, _stmt: object):
            return None

        def get(self, _model: object, _pk: object):
            return None

    body = DispenseIngest(
        station_id=uuid4(),
        dispenser_id=uuid4(),
        tank_id=None,
        batch_id=uuid4(),
        volume_liters=10.0,
        started_at=datetime.now(timezone.utc),
        external_txn_id="tx-missing-station",
    )
    with pytest.raises(NotFoundError):
        postgres_account._accept_dispense(_FakeDb(), body)

    class _ValidDb:
        def scalar(self, _stmt: object):
            return None

        def get(self, _model: object, _pk: object):
            return object()

        def begin_nested(self) -> _Nested:
            return _Nested()

        def add(self, row: object) -> None:
            added.append(row)

        def flush(self) -> None:
            pass

    ack = postgres_account._accept_dispense(_ValidDb(), body)
    assert ack.accepted is True
    assert len(added) == 1
    assert getattr(added[0], "batch_id") == body.batch_id


def test_session_revocation_invalidates_prior_tokens_on_account_change():
    from app.auth import reset_auth_state
    from app.services import account, catalog, station_accounts

    reset_auth_state()
    catalog.reset_catalog()
    station_accounts.reset_station_accounts()
    st = catalog.create_station(code="S-REV", name="Rev", address=None, lat=43.6, lon=51.2, is_active=True)
    account.create_station_cashier(st.id, "cashier1", "secret123")
    secret = "super-secret-key-123456"
    tok_before = issue_token("cashier1", secret, role="cashier", station_id=st.id)
    assert read_principal(tok_before, secret) is not None

    account.delete_station_cashier(st.id, "cashier1")
    assert read_principal(tok_before, secret) is None


def test_batch_book_validation_and_atomic_memory_mutations():
    from app.services import batch_book, catalog, station_accounts

    catalog.reset_catalog()
    station_accounts.reset_station_accounts()
    batch_book.reset_batches()

    with pytest.raises(ValidationError):
        batch_book.create_batch(
            trail_code="   ",
            supplier_id=None,
            factory_id=None,
            product_grade=None,
            density_kg_per_liter=None,
            volume_liters=1000.0,
            mass_kg=None,
            notes=None,
        )

    created = batch_book.create_batch(
        trail_code="B-001",
        supplier_id=None,
        factory_id=None,
        product_grade="ПБТ",
        density_kg_per_liter=None,
        volume_liters=1000.0,
        mass_kg=None,
        notes=None,
    )
    with pytest.raises(ValidationError):
        batch_book.add_batch_event(created["id"], node_type="bad_node", title="x")
    with pytest.raises(ValidationError):
        batch_book.update_batch_status(created["id"], "bad_status")

    st1 = catalog.create_station(code="S-A", name="A", address=None, lat=43.6, lon=51.2, is_active=True)
    st2 = catalog.create_station(code="S-B", name="B", address=None, lat=43.6, lon=51.2, is_active=True)
    owner = station_accounts.create_owner_account("own1", "secret123", [st1.id])
    with pytest.raises(ValidationError):
        station_accounts.update_owner_account("own1", station_ids=[st2.id], password="123")
    assert owner.stations() == [st1.id]


def test_device_ingest_separate_seen_and_shelly_persist_on_delete(tmp_path, monkeypatch):
    from app.config import get_settings
    from app.schemas.ingest import LevelIngest, ReceiptIngest
    from app.services import account, catalog, device_ingest, shelly_link
    from app.services.shelly import ShellyError

    state_file = tmp_path / "state.json"
    monkeypatch.setenv("STATE_PATH", str(state_file))
    get_settings.cache_clear()
    catalog.reset_catalog()
    device_ingest.reset_device_ingest()
    shelly_link.reset_shelly_links()

    class _Offline:
        def call(self, host: str, method: str, params: dict | None = None) -> dict:
            raise ShellyError("offline")

    shelly_link.set_shelly_rpc(_Offline())
    st = catalog.create_station(code="S-SH", name="Sh", address=None, lat=43.6, lon=51.2, is_active=True)
    dev = account.register_tank(st.id, "R-1", 10000.0)
    shelly_link.connect_shelly(st.id, dev.tank_id, "192.168.0.120")
    account.delete_tank_device(st.id, dev.tank_id)

    shelly_link.reset_shelly_links()
    from app.services.memory_state import restore

    restore()
    assert shelly_link.shelly_view(dev.tank_id) is None

    # Одинаковый ID события для приёмки и уровня не даёт ложного дубликата
    dev2 = account.register_tank(st.id, "R-2", 10000.0)
    now = datetime.now(timezone.utc)
    rec = account.accept_receipt(
        ReceiptIngest(
            station_id=st.id,
            tank_id=dev2.tank_id,
            volume_liters=100.0,
            recorded_at=now,
            source_event_id="shared-evt-1",
        )
    )
    lvl = account.accept_level(
        LevelIngest(
            station_id=st.id,
            tank_id=dev2.tank_id,
            actual_remainder_liters=5000.0,
            recorded_at=now,
            source_event_id="shared-evt-1",
        )
    )
    assert rec.duplicate is False
    assert lvl.duplicate is False


def test_config_rejects_change_me_in_postgres_mode(monkeypatch):
    from app.config import Settings

    s = Settings(account_store="postgres", admin_password="change-me", auth_secret="a" * 20, auth_disabled=False)
    with pytest.raises(RuntimeError):
        s.validate_production_secrets()
    s2 = Settings(account_store="postgres", admin_password="strong-password-1", auth_secret="change-me", auth_disabled=False)
    with pytest.raises(RuntimeError):
        s2.validate_production_secrets()
    s3 = Settings(
        account_store="postgres",
        admin_password="replace-with-strong-password",
        auth_secret="a" * 20,
        auth_disabled=False,
    )
    with pytest.raises(RuntimeError):
        s3.validate_production_secrets()
    s4 = Settings(
        account_store="postgres",
        admin_password="strong-password-1",
        auth_secret="replace-with-long-random-secret-key",
        auth_disabled=False,
    )
    with pytest.raises(RuntimeError):
        s4.validate_production_secrets()


def test_same_second_revocation_and_delete_station_session_invalidation(monkeypatch):
    from app.auth import issue_token, read_principal, reset_auth_state
    from app.services import account, catalog, device_ingest, shelly_link, station_accounts
    from app.services.session_revocation import invalidate_user_sessions

    monkeypatch.setattr("app.services.account_mode.use_postgres", lambda: False)
    reset_auth_state()
    catalog.reset_catalog()
    device_ingest.reset_device_ingest()
    shelly_link.reset_shelly_links()
    station_accounts.reset_station_accounts()

    st = catalog.create_station(code="S-REV", name="Rev", address=None, lat=43.6, lon=51.2, is_active=True)
    secret = "test-secret-0123456789abcdef"
    old_tok = issue_token("owner_same", secret, role="owner", station_id=st.id)
    invalidate_user_sessions("owner_same")
    new_tok = issue_token("owner_same", secret, role="owner", station_id=st.id)
    assert read_principal(old_tok, secret) is None
    assert read_principal(new_tok, secret) is not None

    account.create_station_user(st.id, "st_owner_del", "owner-pass-123")
    owner_tok = issue_token("st_owner_del", secret, role="owner", station_id=st.id)
    assert read_principal(owner_tok, secret) is not None
    account.delete_station(st.id)
    assert read_principal(owner_tok, secret) is None


def test_real_consumption_summary_and_deploy_configs(monkeypatch):
    from datetime import datetime, timezone
    from pathlib import Path
    from uuid import uuid4

    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.schemas.ingest import DispenseIngest
    from app.services import account, catalog, device_ingest

    monkeypatch.setattr("app.services.account_mode.use_postgres", lambda: False)
    catalog.reset_catalog()
    device_ingest.reset_device_ingest()
    st = catalog.create_station(code="S-CONS", name="Cons", address=None, lat=43.6, lon=51.2, is_active=True)
    account.accept_dispense(
        DispenseIngest(
            station_id=st.id,
            dispenser_id=uuid4(),
            volume_liters=42.5,
            started_at=datetime.now(timezone.utc),
            external_txn_id="cons-1",
        )
    )
    client = TestClient(create_app())
    resp = client.get(f"/api/v1/balance/stations/{st.id}/consumption")
    assert resp.status_code == 200
    body = resp.json()
    assert body["day_liters"] == pytest.approx(42.5)
    assert body["sales_day_count"] == 1
    assert len(body["movement_history"]) == 1

    repo = Path(__file__).resolve().parents[2]
    compose = (repo / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
    assert "SENSOR_STALE_SECONDS:-600" in compose
    assert "/usr/share/nginx/releases" in compose
    playbook = (repo / "deploy" / "fleet" / "update-stations.yml").read_text(encoding="utf-8")
    assert "--env-file" in playbook
    assert "--restart-marker" in playbook


def test_batch_list_limit_keeps_newest():
    from app.services import batch_book

    batch_book.reset_batches()
    created = []
    for index in range(3):
        created.append(
            batch_book.create_batch(
                trail_code=f"LIM-{index}",
                supplier_id=None,
                factory_id=None,
                product_grade="ПБТ",
                density_kg_per_liter=None,
                volume_liters=1000.0,
                mass_kg=None,
                notes=None,
            )
        )
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index, row in enumerate(created):
        batch_book._BATCHES[row["id"]]["created_at"] = base + timedelta(days=index)

    newest = batch_book.list_batches(limit=2)
    assert [row["trail_code"] for row in newest] == ["LIM-2", "LIM-1"]
    assert len(batch_book.list_batches(limit=0)) == 1
    assert len(batch_book.list_batches(limit=9000)) == 3
