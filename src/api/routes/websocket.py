"""
WebSocket 路由
提供实时通信功能
"""
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from src.api.auth import active_connections, get_session, is_allowed_request


router = APIRouter()

@router.websocket("/ws")
async def websocket_endpoint(
    websocket: WebSocket,
):
    """仅接受已登录、同源的管理页面连接。"""
    if not is_allowed_request(websocket) or await get_session(websocket) is None:
        await websocket.close(code=1008)
        return

    await websocket.accept()
    active_connections.add(websocket)

    try:
        # Logout can race with the handshake before this socket is registered.
        if await get_session(websocket) is None:
            await websocket.close(code=1008)
            return
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
    except WebSocketDisconnect:
        return
    finally:
        active_connections.discard(websocket)


async def broadcast_message(message_type: str, data: dict):
    """向所有连接的客户端广播消息"""
    message = {
        "type": message_type,
        "data": data
    }

    # 移除已断开的连接
    disconnected = set()

    for connection in list(active_connections):
        if await get_session(connection) is None:
            disconnected.add(connection)
            continue
        try:
            await connection.send_json(message)
        except Exception:
            disconnected.add(connection)

    # 清理断开的连接
    for connection in disconnected:
        active_connections.discard(connection)
