"""
任务仓储层
负责任务数据的持久化操作
"""
from abc import ABC, abstractmethod
from typing import List, Optional

from src.domain.models.task import Task, TaskUpdate


class TaskRepository(ABC):
    """任务仓储接口"""

    @abstractmethod
    async def find_all(self) -> List[Task]:
        """获取所有任务"""
        pass

    @abstractmethod
    async def find_by_id(self, task_id: int) -> Optional[Task]:
        """根据ID获取任务"""
        pass

    @abstractmethod
    async def save(self, task: Task) -> Task:
        """保存任务（创建或更新）"""
        pass

    async def update(self, task_id: int, changes: TaskUpdate) -> Task | None:
        task = await self.find_by_id(task_id)
        return await self.save(task.apply_update(changes)) if task else None

    async def set_running(self, task_id: int, is_running: bool) -> Task | None:
        task = await self.find_by_id(task_id)
        if task is None:
            return None
        return await self.save(task.model_copy(update={"is_running": is_running}))

    @abstractmethod
    async def delete(self, task_id: int) -> bool:
        """删除任务"""
        pass
