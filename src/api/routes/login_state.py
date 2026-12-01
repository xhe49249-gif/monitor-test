"""
登录状态管理路由
"""
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from src.infrastructure.persistence.login_state_files import replace_state_file


router = APIRouter(prefix="/api/login-state", tags=["login-state"])
STATE_FILE = Path("xianyu_state.json")


class LoginStateUpdate(BaseModel):
    """登录状态更新模型"""
    content: str


@router.post("", response_model=dict)
async def update_login_state(
    data: LoginStateUpdate,
):
    """接收前端发送的登录状态JSON字符串，并保存到 xianyu_state.json"""
    try:
        snapshot = json.loads(data.content)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="提供的内容不是有效的 JSON。") from exc
    if not isinstance(snapshot, dict):
        raise HTTPException(status_code=400, detail="登录状态必须是 JSON 对象。")
    if STATE_FILE.is_symlink():
        raise HTTPException(status_code=400, detail="登录状态文件路径无效。")

    try:
        replace_state_file(STATE_FILE, data.content)
    except OSError as exc:
        raise HTTPException(status_code=500, detail="无法保存登录状态。") from exc
    return {"message": "登录状态文件已成功更新。"}


@router.delete("", response_model=dict)
async def delete_login_state():
    """删除 xianyu_state.json 文件"""
    if STATE_FILE.is_symlink():
        raise HTTPException(status_code=400, detail="登录状态文件路径无效。")
    try:
        STATE_FILE.unlink()
    except FileNotFoundError:
        return {"message": "登录状态文件不存在，无需删除。"}
    except OSError as exc:
        raise HTTPException(status_code=500, detail="无法删除登录状态。") from exc
    return {"message": "登录状态文件已成功删除。"}
