"""
新架构的主应用入口
整合所有路由和服务
"""
import asyncio
import os
import sqlite3
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from src.api.auth import install_authentication, require_authentication
from src.api.routes import (
    dashboard,
    tasks,
    logs,
    settings,
    results,
    login_state,
    websocket,
    accounts,
    game_accounts,
    monitoring_plans,
    account_notifications,
    panzhi_collection,
    panzhi_extension_ingest,
)
from src.api.dependencies import (
    set_process_service,
    set_scheduler_service,
)
from src.services.task_service import TaskService
from src.services.process_service import ProcessService
from src.services.scheduler_service import SchedulerService
from src.services.task_log_cleanup_service import cleanup_task_logs
from src.services.account_notification_delivery import run_account_notification_worker
from src.infrastructure.persistence.account_notification_repository import set_delivery_paused
from src.infrastructure.persistence.sqlite_bootstrap import bootstrap_sqlite_storage
from src.infrastructure.persistence.sqlite_runtime import SqliteRuntime
from src.infrastructure.persistence.sqlite_task_repository import SqliteTaskRepository
from src.infrastructure.config.settings import settings as app_settings


# 全局服务实例
process_service = ProcessService()
scheduler_service = SchedulerService(process_service)


async def _sync_task_runtime_status(task_id: int, is_running: bool) -> None:
    task_service = TaskService(SqliteTaskRepository())
    task = await task_service.get_task(task_id)
    if not task or task.is_running == is_running:
        return
    await task_service.update_task_status(task_id, is_running)
    await websocket.broadcast_message(
        "task_status_changed",
        {"id": task_id, "is_running": is_running},
    )


process_service.set_lifecycle_hooks(
    on_started=lambda task_id: _sync_task_runtime_status(task_id, True),
    on_stopped=lambda task_id: _sync_task_runtime_status(task_id, False),
)

# 设置全局 ProcessService 实例供依赖注入使用
set_process_service(process_service)
set_scheduler_service(scheduler_service)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    runtime = SqliteRuntime.from_environment()
    app.state.sqlite_runtime = runtime
    print(f"SQLite 数据库 {runtime.path}，工作目录 {Path.cwd()}，运行模式 {runtime.mode}")
    if runtime.mode == "inspection":
        await run_in_threadpool(runtime.check)
        yield
        return

    print("正在启动应用...")
    bootstrap_sqlite_storage(str(runtime.path))
    await run_in_threadpool(runtime.check)
    if os.getenv("APP_BARK_START_PAUSED", "").strip() == "1":
        await run_in_threadpool(set_delivery_paused, True)
    cleanup_task_logs(keep_days=app_settings.task_log_retention_days)

    # 重置所有任务状态为停止
    task_repo = SqliteTaskRepository()
    task_service = TaskService(task_repo)
    tasks_list = await task_service.get_all_tasks()

    for task in tasks_list:
        if task.is_running:
            await task_service.update_task_status(task.id, False)

    # 加载定时任务
    await scheduler_service.reload_jobs(tasks_list)
    if os.getenv("APP_SCHEDULER_START_PAUSED", "").strip() == "1":
        scheduler_service.start(paused=True)
    else:
        scheduler_service.start()
    notification_worker = asyncio.create_task(run_account_notification_worker())

    print("应用启动完成")

    try:
        yield
    finally:
        print("正在关闭应用...")
        notification_worker.cancel()
        with suppress(asyncio.CancelledError):
            await notification_worker
        scheduler_service.stop()
        await process_service.stop_all()
        print("应用已关闭")


# 创建 FastAPI 应用
app = FastAPI(
    title="API",
    version="2.0.0",
    lifespan=lifespan
)


class InspectionOnlyMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        runtime = getattr(scope["app"].state, "sqlite_runtime", None)
        if runtime and runtime.mode == "inspection":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            if scope["type"] == "http" and (scope["path"] != "/health" or scope["method"] not in {"GET", "HEAD"}):
                response = JSONResponse(status_code=503, content={"detail": "当前 API 处于只读健康检查模式"})
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


app.add_middleware(InspectionOnlyMiddleware)

# 注册路由
install_authentication(app)
for routes in (
    tasks, dashboard, logs, settings, results, login_state, accounts, game_accounts, monitoring_plans,
    account_notifications, panzhi_collection,
):
    app.include_router(routes.router, dependencies=[Depends(require_authentication)])
app.include_router(panzhi_extension_ingest.router)
app.include_router(websocket.router)

# 挂载静态文件
# 旧的静态文件目录（用于截图等）
app.mount("/static", StaticFiles(directory="static"), name="static")

# 挂载 Vue 3 前端构建产物
# 注意：需要在所有 API 路由之后挂载，以避免覆盖 API 路由
if Path("dist/assets").is_dir():
    app.mount("/assets", StaticFiles(directory="dist/assets"), name="assets")


# 健康检查端点
@app.get("/health")
@app.head("/health", include_in_schema=False)
async def health_check(request: Request):
    runtime = getattr(request.app.state, "sqlite_runtime", None)
    if runtime is None:
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    try:
        await run_in_threadpool(runtime.check)
    except sqlite3.Error:
        return JSONResponse(status_code=503, content={"status": "unavailable", "mode": runtime.mode})
    return JSONResponse(
        content={
            "status": "healthy",
            "message": "服务正常运行",
            "mode": runtime.mode,
            "database": {
                "id": runtime.database_id,
                "status": "ready",
                "mode": "read_only" if runtime.mode == "inspection" else "read_write",
            },
        },
        headers={"Cache-Control": "no-store"},
    )


@app.get("/")
async def read_root():
    """提供 Vue 3 SPA 的主页面"""
    if Path("dist/index.html").is_file():
        return FileResponse("dist/index.html")
    else:
        return JSONResponse(
            status_code=500,
            content={"error": "前端构建产物不存在，请先运行 cd web-ui && npm run build"}
        )


# Catch-all 路由 - 处理所有前端路由（必须放在最后）
@app.get("/{full_path:path}")
async def serve_spa(full_path: str):
    """
    Catch-all 路由，将所有非 API 请求重定向到 index.html
    这样可以支持 Vue Router 的 HTML5 History 模式
    """
    if full_path.partition("/")[0] in {"api", "auth", "ws"}:
        raise HTTPException(status_code=404, detail="接口未找到")
    # 如果请求的是静态资源（如 favicon.ico），返回 404
    if full_path.endswith(('.ico', '.png', '.jpg', '.jpeg', '.gif', '.svg', '.css', '.js', '.json')):
        return JSONResponse(status_code=404, content={"error": "资源未找到"})

    # 其他所有路径都返回 index.html，让前端路由处理
    return await read_root()


if __name__ == "__main__":
    import uvicorn

    print(f"启动新架构应用，端口: {app_settings.server_port}")
    uvicorn.run(app, host=app_settings.server_host, port=app_settings.server_port)
