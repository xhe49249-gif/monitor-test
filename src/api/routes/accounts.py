"""
闲鱼账号管理路由
"""
import json
import re
from pathlib import Path, PureWindowsPath

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import List

from src.infrastructure.config.env_manager import env_manager
from src.infrastructure.persistence.login_state_files import create_state_file, replace_state_file


router = APIRouter(prefix="/api/accounts", tags=["accounts"])

ACCOUNT_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,50}$")


class AccountCreate(BaseModel):
    name: str
    content: str


class AccountUpdate(BaseModel):
    content: str


def _strip_quotes(value: str) -> str:
    if not value:
        return value
    if value.startswith(("\"", "'")) and value.endswith(("\"", "'")):
        return value[1:-1]
    return value


def _state_dir() -> Path:
    raw = env_manager.get_value("ACCOUNT_STATE_DIR", "state") or "state"
    return Path(_strip_quotes(raw.strip()) or "state")


def _validate_name(name: str) -> str:
    trimmed = name.strip()
    if not ACCOUNT_NAME_RE.fullmatch(trimmed) or PureWindowsPath(f"{trimmed}.json").is_reserved():
        raise HTTPException(status_code=400, detail="账号名称只能包含字母、数字、下划线或短横线。")
    return trimmed


def _account_path(name: str) -> Path:
    path = _state_dir() / f"{name}.json"
    if path.is_symlink():
        raise HTTPException(status_code=400, detail="账号登录状态文件路径无效。")
    return path


def _validate_json(content: str) -> None:
    try:
        snapshot = json.loads(content)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="提供的内容不是有效的 JSON。") from exc
    if not isinstance(snapshot, dict):
        raise HTTPException(status_code=400, detail="登录状态必须是 JSON 对象。")


@router.get("", response_model=List[dict])
async def list_accounts():
    state_dir = _state_dir()
    if not state_dir.is_dir():
        return []
    return [
        {"name": path.stem, "path": str(path)}
        for path in sorted(state_dir.glob("*.json"))
        if not path.is_symlink() and path.is_file()
    ]


@router.get("/{name}", response_model=dict)
async def get_account(name: str):
    account_name = _validate_name(name)
    path = _account_path(account_name)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="账号不存在")
    return {"name": account_name, "path": str(path)}


@router.post("", response_model=dict)
async def create_account(data: AccountCreate):
    account_name = _validate_name(data.name)
    _validate_json(data.content)
    path = _account_path(account_name)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        create_state_file(path, data.content)
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail="账号已存在") from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail="无法保存账号登录状态。") from exc
    return {"message": "账号已添加", "name": account_name, "path": str(path)}


@router.put("/{name}", response_model=dict)
async def update_account(name: str, data: AccountUpdate):
    account_name = _validate_name(name)
    _validate_json(data.content)
    path = _account_path(account_name)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="账号不存在")
    try:
        replace_state_file(path, data.content)
    except OSError as exc:
        raise HTTPException(status_code=500, detail="无法保存账号登录状态。") from exc
    return {"message": "账号已更新", "name": account_name, "path": str(path)}


@router.delete("/{name}", response_model=dict)
async def delete_account(name: str):
    account_name = _validate_name(name)
    path = _account_path(account_name)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="账号不存在")
    try:
        path.unlink()
    except OSError as exc:
        raise HTTPException(status_code=500, detail="无法删除账号登录状态。") from exc
    return {"message": "账号已删除"}
