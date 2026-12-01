import asyncio
import sys
from types import SimpleNamespace

from src.domain.models.task import Task
from src.services.process_service import ProcessService
from src.services.scheduler_service import SchedulerService


class FakeProcess:
    def __init__(self, pid: int):
        self.pid = pid
        self.returncode = None
        self._done = asyncio.Event()

    async def wait(self):
        await self._done.wait()
        return self.returncode

    def finish(self, returncode: int = 0):
        self.returncode = returncode
        self._done.set()

    def terminate(self):
        self.finish(-15)

    def kill(self):
        self.finish(-9)


def configure_service(service, monkeypatch, tmp_path):
    async def load_task(task_id):
        return Task(id=task_id, task_name="task-a", keyword="camera", keyword_rules=["a7m4"])

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(service, "_load_task", load_task)
    monkeypatch.setattr(service.failure_guard, "should_skip_start",
                        lambda *args, **kwargs: SimpleNamespace(skip=False))


def test_process_service_marks_task_stopped_when_process_exits(monkeypatch, tmp_path):
    fake_process = FakeProcess(pid=4321)
    events = []

    async def run_scenario():
        service = ProcessService()
        configure_service(service, monkeypatch, tmp_path)

        stopped = asyncio.Event()

        async def on_started(task_id: int):
            events.append(("started", task_id))

        async def on_stopped(task_id: int):
            events.append(("stopped", task_id))
            stopped.set()

        service.set_lifecycle_hooks(on_started=on_started, on_stopped=on_stopped)

        async def fake_create_subprocess_exec(*_args, **_kwargs):
            return fake_process

        monkeypatch.setattr(
            "src.services.process_service.resolve_task_log_path",
            lambda task_id, _task_name: str(tmp_path / f"task-{task_id}.log"),
        )
        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

        started = await service.start_task(0, "task-a")
        assert started is True
        assert events == [("started", 0)]
        assert service.is_running(0) is True

        fake_process.finish(0)
        await asyncio.wait_for(stopped.wait(), timeout=1)

        assert ("stopped", 0) in events
        assert service.is_running(0) is False

    asyncio.run(run_scenario())


def test_manual_and_cron_start_share_one_inflight_task(monkeypatch, tmp_path):
    async def run_scenario():
        service = ProcessService()
        configure_service(service, monkeypatch, tmp_path)
        scheduler = SchedulerService(service)
        process = FakeProcess(pid=2)
        spawn_entered = asyncio.Event()
        allow_spawn = asyncio.Event()
        commands = []

        async def fake_spawn(*command, **_kwargs):
            commands.append(command)
            spawn_entered.set()
            await allow_spawn.wait()
            return process

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
        manual = asyncio.create_task(service.start_task(47, "stale display name"))
        await asyncio.wait_for(spawn_entered.wait(), timeout=1)
        await scheduler._run_task(47, "stale display name")
        assert len(commands) == 1
        assert commands[0][3:5] == ("--task-id", "47")
        allow_spawn.set()
        assert await manual is True
        assert service.task_names[47] == "task-a"

        watcher = service.exit_watchers[47]
        process.finish()
        await watcher

    asyncio.run(run_scenario())


def test_cron_triggers_only_eligible_tasks_offline():
    async def run_scenario():
        fired = asyncio.Event()
        calls = []

        class FakeProcessService:
            async def start_task(self, task_id, task_name):
                calls.append((task_id, task_name))
                fired.set()
                return True

        scheduler = SchedulerService(FakeProcessService())
        await scheduler.reload_jobs([
            Task(id=7, task_name="eligible", keyword="camera",
                 keyword_rules=["a7m4"], cron="*/1 * * * * *"),
            Task(id=8, task_name="missing rules", keyword="camera", cron="*/1 * * * * *"),
        ])
        assert scheduler.get_next_run_time(7) is not None
        assert scheduler.get_next_run_time(8) is None
        scheduler.start()
        try:
            await asyncio.wait_for(fired.wait(), timeout=3)
        finally:
            scheduler.stop()
            await asyncio.sleep(0)

        assert calls == [(7, "eligible")]

    asyncio.run(run_scenario())


def test_process_service_adds_debug_limit_arg_when_env_enabled(monkeypatch):
    monkeypatch.setenv("SPIDER_DEBUG_LIMIT", "1")
    service = ProcessService()

    command = service._build_spawn_command(47)

    assert command == [
        sys.executable,
        "-u",
        "spider_v2.py",
        "--task-id",
        "47",
        "--debug-limit",
        "1",
    ]
