"""
WebSocket 路由
提供实时通信功能
"""
import asyncio
from time import monotonic

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from src.api.auth import get_session, is_allowed_request


router = APIRouter()

# 全局 WebSocket 连接管理
active_connections: set[WebSocket] = set()


@router.websocket("/ws")
async def websocket_endpoint(
    websocket: WebSocket,
):
    """仅接受已登录、同源的管理页面连接。"""
    session = get_session(websocket) if is_allowed_request(websocket) else None
    if session is None:
        await websocket.close(code=1008)
        return

    await websocket.accept()
    session.connections.add(websocket)
    active_connections.add(websocket)

    try:
        while True:
            remaining = session.expires_at - monotonic()
            if remaining <= 0:
                break
            message = await asyncio.wait_for(websocket.receive(), timeout=remaining)
            if message["type"] == "websocket.disconnect":
                return
    except TimeoutError:
        pass
    except WebSocketDisconnect:
        return
    finally:
        active_connections.discard(websocket)
        session.connections.discard(websocket)

    await websocket.close(code=1008)


async def broadcast_message(message_type: str, data: dict):
    """向所有连接的客户端广播消息"""
    message = {
        "type": message_type,
        "data": data
    }

    # 移除已断开的连接
    disconnected = set()

    for connection in list(active_connections):
        if get_session(connection) is None:
            disconnected.add(connection)
            continue
        try:
            await connection.send_json(message)
        except Exception:
            disconnected.add(connection)

    # 清理断开的连接
    for connection in disconnected:
        active_connections.discard(connection)
