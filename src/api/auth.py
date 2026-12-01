"""Session authentication for the management UI and its WebSocket."""

import asyncio
import secrets
from dataclasses import dataclass, field
from time import monotonic
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response, WebSocket
from pydantic import BaseModel, SecretStr
from starlette.requests import HTTPConnection

from src.infrastructure.config.settings import get_settings


router = APIRouter(prefix="/auth", tags=["auth"])
SESSION_COOKIE = "monitor_session"
SESSION_TTL = 8 * 60 * 60


@dataclass
class Session:
    username: str
    expires_at: float
    connections: set[WebSocket] = field(default_factory=set)


class LoginRequest(BaseModel):
    username: str
    password: SecretStr


def install_authentication(app: FastAPI) -> None:
    app.state.auth_sessions = {}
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


def get_session(connection: HTTPConnection) -> Session | None:
    token = connection.cookies.get(SESSION_COOKIE)
    session = connection.app.state.auth_sessions.get(token)
    if session is None or session.expires_at <= monotonic():
        return None
    return session


async def require_authentication(request: Request) -> Session:
    if not is_allowed_request(request):
        raise HTTPException(status_code=403, detail="请求来源不受信任")
    session = get_session(request)
    if session is None:
        raise HTTPException(status_code=401, detail="请先登录")
    return session


async def _end_session(request: Request, token: str | None) -> None:
    session = request.app.state.auth_sessions.pop(token, None)
    if session is None:
        return
    session.expires_at = monotonic()
    await asyncio.gather(
        *(connection.close(code=1008) for connection in list(session.connections)),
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

    await _end_session(request, request.cookies.get(SESSION_COOKIE))
    sessions = request.app.state.auth_sessions
    now = monotonic()
    for token, session in list(sessions.items()):
        if session.expires_at <= now:
            sessions.pop(token)
    token = secrets.token_urlsafe(32)
    sessions[token] = Session(settings.web_username, now + SESSION_TTL)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_TTL,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
    )
    response.headers["Cache-Control"] = "no-store"
    return {"authenticated": True, "username": settings.web_username}


@router.get("/status")
async def auth_status(request: Request, response: Response):
    session = await require_authentication(request)
    response.headers["Cache-Control"] = "no-store"
    return {"authenticated": True, "username": session.username}


@router.post("/logout", status_code=204)
async def logout(request: Request, response: Response):
    if not is_allowed_request(request):
        raise HTTPException(status_code=403, detail="请求来源不受信任")
    await _end_session(request, request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(
        SESSION_COOKIE, httponly=True, secure=request.url.scheme == "https", samesite="strict"
    )
    response.headers["Cache-Control"] = "no-store"
