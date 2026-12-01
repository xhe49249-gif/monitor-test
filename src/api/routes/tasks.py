"""任务管理 API。"""

from fastapi import APIRouter, Depends, HTTPException

from src.api.dependencies import get_process_service, get_scheduler_service, get_task_service
from src.domain.models.task import TaskCreate, TaskUpdate
from src.services.process_service import ProcessService
from src.services.scheduler_service import SchedulerService
from src.services.task_payloads import serialize_task, serialize_tasks
from src.services.task_service import TaskService


router = APIRouter(prefix="/api/tasks", tags=["tasks"])


async def _reload_scheduler(service: TaskService, scheduler: SchedulerService) -> None:
    await scheduler.reload_jobs(await service.get_all_tasks())


@router.get("", response_model=list[dict])
async def get_tasks(
    service: TaskService = Depends(get_task_service),
    scheduler_service: SchedulerService = Depends(get_scheduler_service),
):
    return serialize_tasks(await service.get_all_tasks(), scheduler_service)


@router.get("/{task_id}", response_model=dict)
async def get_task(
    task_id: int,
    service: TaskService = Depends(get_task_service),
    scheduler_service: SchedulerService = Depends(get_scheduler_service),
):
    task = await service.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务未找到")
    return serialize_task(task, scheduler_service)


@router.post("/", response_model=dict)
async def create_task(
    task_create: TaskCreate,
    service: TaskService = Depends(get_task_service),
    scheduler_service: SchedulerService = Depends(get_scheduler_service),
):
    task = await service.create_task(task_create)
    await _reload_scheduler(service, scheduler_service)
    return {"message": "任务创建成功", "task": serialize_task(task, scheduler_service)}


@router.patch("/{task_id}", response_model=dict)
async def update_task(
    task_id: int,
    task_update: TaskUpdate,
    service: TaskService = Depends(get_task_service),
    scheduler_service: SchedulerService = Depends(get_scheduler_service),
):
    try:
        task = await service.update_task(task_id, task_update)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if task is None:
        raise HTTPException(status_code=404, detail="任务未找到")
    await _reload_scheduler(service, scheduler_service)
    return {"message": "任务更新成功", "task": serialize_task(task, scheduler_service)}


@router.delete("/{task_id}", response_model=dict)
async def delete_task(
    task_id: int,
    service: TaskService = Depends(get_task_service),
    process_service: ProcessService = Depends(get_process_service),
    scheduler_service: SchedulerService = Depends(get_scheduler_service),
):
    # Removing the persisted task prevents already queued triggers from starting it.
    if not await service.delete_task(task_id):
        raise HTTPException(status_code=404, detail="任务未找到")
    await process_service.stop_task(task_id)
    await _reload_scheduler(service, scheduler_service)
    return {"message": "任务删除成功"}


@router.post("/start/{task_id}", response_model=dict)
async def start_task(
    task_id: int,
    task_service: TaskService = Depends(get_task_service),
    process_service: ProcessService = Depends(get_process_service),
):
    task = await task_service.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务未找到")
    if not task.enabled or not task.keyword_rules:
        raise HTTPException(status_code=400, detail="启用任务并配置筛选关键词后才能启动")
    if task.is_running:
        raise HTTPException(status_code=409, detail="任务已在运行中")
    if not await process_service.start_task(task_id, task.task_name):
        raise HTTPException(status_code=409, detail="任务无法启动，请检查运行状态与日志")
    return {"message": f"任务 '{task.task_name}' 已启动"}


@router.post("/stop/{task_id}", response_model=dict)
async def stop_task(
    task_id: int,
    task_service: TaskService = Depends(get_task_service),
    process_service: ProcessService = Depends(get_process_service),
):
    if await task_service.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail="任务未找到")
    await process_service.stop_task(task_id)
    return {"message": f"任务ID {task_id} 已发送停止信号"}
