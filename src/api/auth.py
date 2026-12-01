"""Session authentication for the management UI and its WebSocket."""

import asyncio
import secrets
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response, WebSocket
from pydantic import BaseModel, SecretStr
from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection

from src.infrastructure.config.settings import get_settings
from src.infrastructure.persistence.management_sessions import check_session, create_session, revoke_session


router = APIRouter(prefix="/auth", tags=["auth"])
SESSION_COOKIE = "monitor_session"
COOKIE_MAX_AGE = 400 * 24 * 60 * 60
active_connections: set[WebSocket] = set()


class LoginRequest(BaseModel):
    username: str
    password: SecretStr


def install_authentication(app: FastAPI) -> None:
    app.include_router(router)


def is_allowed_request(connection: HTTPConnection) -> bool:
    allowed_hosts = {
        host.strip().lower().strip("[]")
        for host in get_settings().web_allowed_hosts.split(",")
        if host.strip()
    }
    try:
        url = connection.url
        if url.hostname not in allowed_hosts:
            return False
        if connection.headers.get("sec-fetch-site") == "cross-site":
            return False
        scheme = "https" if url.scheme in {"https", "wss"} else "http"
        default_port = 443 if scheme == "https" else 80
        request_port = url.port if url.port is not None else default_port

        origin = connection.headers.get("origin")
        if origin is None:
            return True
        source = urlsplit(origin)
        origin_port = source.port if source.port is not None else default_port
        return (
            source.scheme == scheme
            and source.hostname == url.hostname
            and origin_port == request_port
            and not (source.username or source.password or source.path or source.query or source.fragment)
        )
    except ValueError:
        return False


def _set_cookie(request: HTTPConnection, response: Response, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE, token, max_age=COOKIE_MAX_AGE, httponly=True,
        secure=request.url.scheme == "https", samesite="strict",
    )
    response.headers["Cache-Control"] = "no-store"


async def get_session(connection: HTTPConnection, response: Response | None = None) -> str | None:
    token = connection.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    settings = get_settings()
    valid, renew = await run_in_threadpool(
        check_session, token, settings.web_username, settings.web_password, renew_cookie=response is not None
    )
    if not valid:
        return None
    if renew and response is not None:
        _set_cookie(connection, response, token)
    return settings.web_username


async def require_authentication(request: Request, response: Response) -> str:
    if not is_allowed_request(request):
        raise HTTPException(status_code=403, detail="请求来源不受信任")
    username = await get_session(request, response)
    if username is None:
        raise HTTPException(status_code=401, detail="请先登录")
    return username


async def _disconnect(request: Request, token: str) -> None:
    await asyncio.gather(
        *(ws.close(code=1008) for ws in list(active_connections)
          if ws.app is request.app and ws.cookies.get(SESSION_COOKIE) == token),
        return_exceptions=True,
    )


@router.post("/status")
async def login(payload: LoginRequest, request: Request, response: Response):
    if not is_allowed_request(request):
        raise HTTPException(status_code=403, detail="请求来源不受信任")
    settings = get_settings()
    valid_username = secrets.compare_digest(payload.username.encode(), settings.web_username.encode())
    valid_password = secrets.compare_digest(
        payload.password.get_secret_value().encode(), settings.web_password.encode()
    )
    if not (valid_username and valid_password):
        raise HTTPException(status_code=401, detail="认证失败")

    previous = request.cookies.get(SESSION_COOKIE)
    token = secrets.token_urlsafe(32)
    await run_in_threadpool(create_session, token, settings.web_username, settings.web_password, previous)
    if previous:
        await _disconnect(request, previous)
    _set_cookie(request, response, token)
    return {"authenticated": True, "username": settings.web_username}


@router.get("/status")
async def auth_status(request: Request, response: Response):
    username = await require_authentication(request, response)
    response.headers["Cache-Control"] = "no-store"
    return {"authenticated": True, "username": username}


@router.post("/logout", status_code=204)
async def logout(request: Request, response: Response):
    if not is_allowed_request(request):
        raise HTTPException(status_code=403, detail="请求来源不受信任")
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        await run_in_threadpool(revoke_session, token)
        await _disconnect(request, token)
    response.delete_cookie(
        SESSION_COOKIE, httponly=True, secure=request.url.scheme == "https", samesite="strict"
    )
    response.headers["Cache-Control"] = "no-store"
