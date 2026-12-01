"""
进程管理服务
负责管理爬虫进程的启动和停止
"""

import asyncio
import contextlib
import os
import signal
import sys
from datetime import datetime
from typing import Awaitable, Callable, Dict, TextIO

from src.config import STATE_FILE
from src.domain.models.task import Task
from src.failure_guard import FailureGuard
from src.infrastructure.persistence.sqlite_task_repository import SqliteTaskRepository
from src.services.notification_service import notify_product
from src.utils import resolve_task_log_path

STOP_TIMEOUT_SECONDS = 20
SPIDER_DEBUG_LIMIT_ENV = "SPIDER_DEBUG_LIMIT"
LifecycleHook = Callable[[int], Awaitable[None] | None]


class ProcessService:
    """进程管理服务"""

    def __init__(self):
        self.processes: Dict[int, asyncio.subprocess.Process] = {}
        self.log_paths: Dict[int, str] = {}
        self.log_handles: Dict[int, TextIO] = {}
        self.task_names: Dict[int, str] = {}
        self.exit_watchers: Dict[int, asyncio.Task] = {}
        self._starting: dict[int, asyncio.Task[bool]] = {}
        self._stopping: dict[int, asyncio.Task[bool]] = {}
        self.failure_guard = FailureGuard()
        self._on_started: LifecycleHook | None = None
        self._on_stopped: LifecycleHook | None = None

    def set_lifecycle_hooks(
        self,
        *,
        on_started: LifecycleHook | None = None,
        on_stopped: LifecycleHook | None = None,
    ) -> None:
        self._on_started = on_started
        self._on_stopped = on_stopped

    async def _invoke_hook(self, hook: LifecycleHook | None, task_id: int) -> None:
        if hook is None:
            return
        result = hook(task_id)
        if asyncio.iscoroutine(result):
            await result

    async def _load_task(self, task_id: int) -> Task | None:
        return await SqliteTaskRepository().find_by_id(task_id)

    def _resolve_cookie_path(self, task: Task) -> str | None:
        if task.account_state_file:
            return task.account_state_file
        return STATE_FILE if os.path.exists(STATE_FILE) else None

    def is_running(self, task_id: int) -> bool:
        """检查任务是否正在运行"""
        process = self.processes.get(task_id)
        return process is not None and process.returncode is None

    async def _drain_finished_process(self, task_id: int) -> None:
        process = self.processes.get(task_id)
        if process is None or process.returncode is None:
            return

        watcher = self.exit_watchers.get(task_id)
        if watcher is not None:
            await asyncio.shield(watcher)
            return

        self._cleanup_runtime(task_id, process)
        await self._invoke_hook(self._on_stopped, task_id)

    def _open_log_file(self, task_id: int, task_name: str) -> tuple[str, TextIO]:
        os.makedirs("logs", exist_ok=True)
        log_file_path = resolve_task_log_path(task_id, task_name)
        log_file_handle = open(log_file_path, "a", encoding="utf-8")
        return log_file_path, log_file_handle

    def _build_spawn_command(self, task_id: int) -> list[str]:
        command = [
            sys.executable,
            "-u",
            "spider_v2.py",
            "--task-id",
            str(task_id),
        ]
        debug_limit = str(os.getenv(SPIDER_DEBUG_LIMIT_ENV, "")).strip()
        if debug_limit.isdigit() and int(debug_limit) > 0:
            command.extend(["--debug-limit", debug_limit])
        return command

    async def _spawn_process(
        self,
        task_id: int,
        log_file_handle: TextIO,
    ) -> asyncio.subprocess.Process:
        preexec_fn = os.setsid if sys.platform != "win32" else None
        child_env = os.environ.copy()
        child_env["PYTHONIOENCODING"] = "utf-8"
        child_env["PYTHONUTF8"] = "1"
        return await asyncio.create_subprocess_exec(
            *self._build_spawn_command(task_id),
            stdout=log_file_handle,
            stderr=log_file_handle,
            preexec_fn=preexec_fn,
            env=child_env,
        )

    def _register_runtime(
        self,
        task_id: int,
        task_name: str,
        process: asyncio.subprocess.Process,
        log_file_path: str,
        log_file_handle: TextIO,
    ) -> None:
        self.processes[task_id] = process
        self.log_paths[task_id] = log_file_path
        self.log_handles[task_id] = log_file_handle
        self.task_names[task_id] = task_name

    async def start_task(self, task_id: int, task_name: str) -> bool:
        """手动与定时执行共享同一启动入口。"""
        if task_id in self._starting or task_id in self._stopping or self.is_running(task_id):
            print(f"任务 '{task_name}' (ID: {task_id}) 已在运行中")
            return False
        request = asyncio.create_task(self._start_claimed_task(task_id))
        self._starting[task_id] = request
        return await asyncio.shield(request)

    async def _start_claimed_task(self, task_id: int) -> bool:
        try:
            await self._drain_finished_process(task_id)
            task = await self._load_task(task_id)
            if task is None or not task.enabled or not task.keyword_rules or task_id in self._stopping:
                return False
            task_name = task.task_name
            decision = self.failure_guard.should_skip_start(
                task_name,
                cookie_path=self._resolve_cookie_path(task),
            )
            if decision.skip:
                await self._notify_skip(task_name, decision)
                return False

            log_file_handle = None
            try:
                log_file_path, log_file_handle = self._open_log_file(task_id, task_name)
                process = await self._spawn_process(task_id, log_file_handle)
            except BaseException:
                self._close_log_handle(log_file_handle)
                raise

            self._register_runtime(task_id, task_name, process, log_file_path, log_file_handle)
            print(f"启动任务 '{task_name}' (PID: {process.pid})")
            try:
                await self._invoke_hook(self._on_started, task_id)
            finally:
                self.exit_watchers[task_id] = asyncio.create_task(self._watch_process_exit(task_id, process))
            return True
        except Exception as exc:
            print(f"启动任务 ID {task_id} 时出错: {exc}")
            # A successfully created process must still be watched if the status hook failed.
            return self.is_running(task_id)
        finally:
            self._starting.pop(task_id, None)

    async def _notify_skip(self, task_name: str, decision) -> None:
        print(
            f"[FailureGuard] 跳过启动任务 '{task_name}'，已暂停重试 "
            f"(连续失败 {decision.consecutive_failures}/{self.failure_guard.threshold})"
        )
        if not decision.should_notify:
            return
        try:
            await notify_product(
                {
                    "商品标题": f"[任务暂停] {task_name}",
                    "当前售价": "N/A",
                    "商品链接": "#",
                },
                "任务处于暂停状态，将跳过执行。\n"
                f"原因: {decision.reason}\n"
                f"连续失败: {decision.consecutive_failures}/{self.failure_guard.threshold}\n"
                f"暂停到: {decision.paused_until.strftime('%Y-%m-%d %H:%M:%S') if decision.paused_until else 'N/A'}\n"
                "修复方法: 更新登录态/cookies文件后会自动恢复。",
            )
        except Exception as exc:
            print(f"发送任务暂停通知失败: {exc}")

    async def _watch_process_exit(self, task_id: int, process: asyncio.subprocess.Process) -> None:
        await process.wait()
        try:
            await self._invoke_hook(self._on_stopped, task_id)
        except Exception as exc:
            print(f"更新任务 ID {task_id} 的退出状态时出错: {exc}")
        finally:
            self._cleanup_runtime(task_id, process)

    def _cleanup_runtime(
        self,
        task_id: int,
        process: asyncio.subprocess.Process,
    ) -> None:
        if self.processes.get(task_id) is not process:
            return
        self.processes.pop(task_id, None)
        self.log_paths.pop(task_id, None)
        self.task_names.pop(task_id, None)
        self._close_log_handle(self.log_handles.pop(task_id, None))
        self.exit_watchers.pop(task_id, None)

    def _close_log_handle(self, log_handle: TextIO | None) -> None:
        if log_handle is None:
            return
        with contextlib.suppress(Exception):
            log_handle.close()

    def _append_stop_marker(self, log_path: str | None) -> None:
        if not log_path:
            return
        try:
            timestamp = datetime.now().strftime(" %Y-%m-%d %H:%M:%S")
            with open(log_path, "a", encoding="utf-8") as log_file:
                log_file.write(f"[{timestamp}] !!! 任务已被终止 !!!\n")
        except Exception as exc:
            print(f"写入任务终止标记失败: {exc}")

    async def stop_task(self, task_id: int) -> bool:
        """停止任务进程"""
        request = self._stopping.get(task_id)
        if request is None:
            request = asyncio.create_task(self._stop_claimed_task(task_id))
            self._stopping[task_id] = request
        return await asyncio.shield(request)

    async def _stop_claimed_task(self, task_id: int) -> bool:
        try:
            request = self._starting.get(task_id)
            if request is not None:
                await asyncio.shield(request)
            return await self._stop_process(task_id)
        finally:
            self._stopping.pop(task_id, None)

    async def _stop_process(self, task_id: int) -> bool:
        await self._drain_finished_process(task_id)
        process = self.processes.get(task_id)
        if process is None:
            print(f"任务 ID {task_id} 没有正在运行的进程")
            return False
        if process.returncode is not None:
            await self._await_exit_watcher(task_id)
            print(f"任务进程 {process.pid} (ID: {task_id}) 已退出，略过停止")
            return False

        log_path = self.log_paths.get(task_id)
        try:
            await self._terminate_process(process, task_id)
            self._append_stop_marker(log_path)
            await self._await_exit_watcher(task_id)
            print(f"任务进程 {process.pid} (ID: {task_id}) 已终止")
            return True
        except ProcessLookupError:
            print(f"进程 (ID: {task_id}) 已不存在")
            return False
        except Exception as exc:
            print(f"停止任务进程 (ID: {task_id}) 时出错: {exc}")
            return False

    async def _terminate_process(
        self,
        process: asyncio.subprocess.Process,
        task_id: int,
    ) -> None:
        if sys.platform != "win32":
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        else:
            process.terminate()

        try:
            await asyncio.wait_for(process.wait(), timeout=STOP_TIMEOUT_SECONDS)
            return
        except asyncio.TimeoutError:
            print(
                f"任务进程 {process.pid} (ID: {task_id}) 未在 "
                f"{STOP_TIMEOUT_SECONDS} 秒内退出，准备强制终止..."
            )

        if sys.platform != "win32":
            with contextlib.suppress(ProcessLookupError):
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        else:
            process.kill()
        await process.wait()

    async def _await_exit_watcher(self, task_id: int) -> None:
        watcher = self.exit_watchers.get(task_id)
        if watcher is None:
            return
        await asyncio.shield(watcher)

    async def stop_all(self) -> None:
        """停止所有任务进程"""
        task_ids = self.processes.keys() | self._starting.keys() | self._stopping.keys()
        for task_id in task_ids:
            await self.stop_task(task_id)
