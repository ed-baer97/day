"""Вход и завершение сессии в системе учёта."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request

from app.domain.access import ROLE_ADMIN, ROLE_CASHIER, ROLE_OWNER, ROLE_STATION
from app.auth import (
    _MAX_IP_FAILED_ATTEMPTS,
    check_login_rate_limit,
    clear_login_failures,
    credentials_match,
    issue_token,
    record_login_failure,
    require_principal,
    revoke_token,
)
from app.config import get_settings
from app.schemas.auth import LoginIn, SessionOut
from app.services.account import authenticate_station_user

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=SessionOut)
def login(body: LoginIn, request: Request) -> SessionOut:
    client_host = request.client.host if request.client else "local"
    ip_key = f"ip:{client_host}"
    key = f"{client_host}:{body.username.strip().lower()}"
    check_login_rate_limit(ip_key, max_attempts=_MAX_IP_FAILED_ATTEMPTS)
    check_login_rate_limit(key)
    settings = get_settings()
    if credentials_match(body.username, body.password):
        clear_login_failures(key)
        clear_login_failures(ip_key)
        return SessionOut(
            token=issue_token(body.username, settings.auth_secret, role=ROLE_ADMIN),
            username=settings.admin_username,
            role=ROLE_ADMIN,
            station_id=None,
        )
    user = authenticate_station_user(body.username, body.password)
    if user is not None:
        clear_login_failures(key)
        clear_login_failures(ip_key)
        ids = list(user.stations()) if hasattr(user, "stations") else [user.station_id]
        kind = getattr(user, "kind", None)
        if kind == "cashier":
            role = ROLE_CASHIER
        elif kind == "owner":
            role = ROLE_OWNER
        else:
            role = ROLE_STATION
        return SessionOut(
            token=issue_token(user.username, settings.auth_secret, role=role, station_ids=ids),
            username=user.username,
            role=role,
            station_id=ids[0] if len(ids) == 1 else None,
            station_ids=ids,
        )
    record_login_failure(key)
    record_login_failure(ip_key)
    raise HTTPException(status_code=401, detail="Неверный логин или пароль")


@router.post("/logout")
def logout(
    authorization: Annotated[str | None, Header()] = None,
    _user=Depends(require_principal),
) -> dict:
    if authorization and authorization.lower().startswith("bearer "):
        revoke_token(authorization.split(" ", 1)[1].strip())
    return {"status": "ok"}


@router.get("/me")
def me(principal=Depends(require_principal)) -> dict:
    return {
        "username": principal.username,
        "role": principal.role,
        "station_id": None if principal.station_id is None else str(principal.station_id),
        "station_ids": [str(item) for item in principal.stations()],
    }
