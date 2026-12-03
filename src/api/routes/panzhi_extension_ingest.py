"""Loopback receiver for observations from chrome-extension-panzhi."""

import ipaddress
import os
import re
import secrets
import sqlite3

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from src.infrastructure.persistence.game_account_repository import PanzhiObservationReceipt, PanzhiSubmissionConflict
from src.infrastructure.persistence.sqlite_runtime import SqliteRuntime
from src.services.panzhi_extension_ingest import PanzhiExtensionSubmission, ingest_panzhi_observation


router = APIRouter(prefix="/api/collectors/panzhi", tags=["panzhi-extension"])
MAX_OBSERVATION_BYTES = 262_144
EXTENSION_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}")


def _authorize_receiver(request: Request) -> SqliteRuntime:
    try:
        loopback = request.client is not None and ipaddress.ip_address(request.client.host).is_loopback
    except ValueError:
        loopback = False
    origin = request.headers.get("origin")
    if not loopback or request.url.hostname not in ("127.0.0.1", "localhost", "::1") or (
        origin is not None and not EXTENSION_ORIGIN.fullmatch(origin)
    ):
        raise HTTPException(403, "仅允许本机的 Chrome 扩展访问接收接口。")

    configured = os.getenv("PANZHI_EXTENSION_INGEST_TOKEN", "")
    if len(configured) < 32:
        raise HTTPException(503, "盼之扩展接收凭据尚未配置。")
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.casefold() != "bearer" or not secrets.compare_digest(configured.encode(), token.encode()):
        raise HTTPException(401, "盼之扩展接收凭据无效。", headers={"WWW-Authenticate": "Bearer"})

    runtime = getattr(request.app.state, "sqlite_runtime", None)
    try:
        if runtime is None or runtime.mode != "normal" or runtime != SqliteRuntime.from_environment():
            raise HTTPException(503, "当前 SQLite 运行配置不可用于扩展入库。")
    except RuntimeError:
        raise HTTPException(503, "当前 SQLite 运行配置不可用于扩展入库。") from None
    expected = request.headers.get("x-panzhi-database-id", "")
    if not secrets.compare_digest(runtime.database_id.encode(), expected.encode()):
        raise HTTPException(412, "扩展提交的 SQLite 标识与当前服务不一致。")
    return runtime


@router.get("/connection", status_code=204, response_class=Response)
async def check_connection(request: Request) -> Response:
    runtime = _authorize_receiver(request)
    try:
        await run_in_threadpool(runtime.check)
    except sqlite3.Error:
        raise HTTPException(503, "正式 SQLite 当前不可读。") from None
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.post("/observations", response_model=PanzhiObservationReceipt)
async def receive_observation(request: Request) -> PanzhiObservationReceipt:
    runtime = _authorize_receiver(request)
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > MAX_OBSERVATION_BYTES:
            raise HTTPException(413, "单条扩展观测超过大小上限。")
        content.extend(chunk)

    try:
        submission = PanzhiExtensionSubmission.model_validate_json(content)
        return await run_in_threadpool(ingest_panzhi_observation, submission, db_path=str(runtime.path))
    except PanzhiSubmissionConflict:
        raise HTTPException(409, "提交编号已用于不同的观测。") from None
    except (ValidationError, ValueError, RecursionError):
        raise HTTPException(422, "盼之扩展观测格式无效。") from None
