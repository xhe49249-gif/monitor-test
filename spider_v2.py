"""运行已配置的闲鱼关键词监控任务。"""

import argparse
import asyncio
import contextlib
import json
import os
import signal
from pathlib import Path

from src.config import STATE_FILE
from src.domain.models.task import legacy_task_payload
from src.infrastructure.persistence.sqlite_task_repository import SqliteTaskRepository
from src.scraper import scrape_xianyu


def _read_config(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as handle:
        records = json.load(handle)
    if not isinstance(records, list):
        raise ValueError("任务配置必须是列表")
    return [
        legacy_task_payload({**payload, "id": payload.get("id", index)})
        for index, payload in enumerate(records)
        if isinstance(payload, dict)
    ]


def _has_login_state(tasks: list[dict]) -> bool:
    if Path(STATE_FILE).exists() or any(task.get("account_state_file") for task in tasks):
        return True
    state_dir = Path(os.getenv("ACCOUNT_STATE_DIR", "state").strip().strip('"').strip("'"))
    return any(state_dir.glob("*.json"))


async def main() -> None:
    parser = argparse.ArgumentParser(description="闲鱼商品关键词监控")
    parser.add_argument("--debug-limit", type=int, default=0, help="每个任务最多处理的新商品数（0 表示不限）")
    parser.add_argument("--config", help="显式指定 JSON 任务文件，默认使用 SQLite")
    selector = parser.add_mutually_exclusive_group()
    selector.add_argument("--task-id", type=int, help="运行指定任务 ID")
    selector.add_argument("--task-name", help="运行名称唯一的任务")
    args = parser.parse_args()

    if args.config:
        try:
            tasks = _read_config(args.config)
        except (OSError, ValueError) as exc:
            parser.exit(1, f"错误: 无法读取任务配置 '{args.config}': {exc}\n")
    else:
        repository = SqliteTaskRepository()
        if args.task_id is not None:
            task = await repository.find_by_id(args.task_id)
            tasks = [task.model_dump()] if task is not None else []
        else:
            tasks = [task.model_dump() for task in await repository.find_all()]

    if args.task_id is not None:
        tasks = [task for task in tasks if task["id"] == args.task_id]
    elif args.task_name is not None:
        tasks = [task for task in tasks if task.get("task_name") == args.task_name]
        if len(tasks) > 1:
            parser.exit(1, f"同名任务 '{args.task_name}' 有多个，请使用 --task-id。\n")

    tasks = [task for task in tasks if task.get("enabled", False) and task.get("keyword_rules")]
    if not tasks:
        print("没有已启用并配置关键词的任务，程序退出。")
        return
    if not _has_login_state(tasks):
        parser.exit(1, "错误: 未找到登录状态文件。请在 state/ 中添加账号或配置 account_state_file。\n")

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    running = [
        asyncio.create_task(scrape_xianyu(task_config=task, debug_limit=args.debug_limit))
        for task in tasks
    ]

    async def stop_when_signaled() -> None:
        await stop_event.wait()
        for job in running:
            job.cancel()

    watcher = asyncio.create_task(stop_when_signaled())
    try:
        results = await asyncio.gather(*running, return_exceptions=True)
    finally:
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher

    for task, result in zip(tasks, results):
        task_name = task["task_name"]
        if isinstance(result, asyncio.CancelledError):
            print(f"任务 '{task_name}' 已取消。")
        elif isinstance(result, Exception):
            print(f"任务 '{task_name}' 因异常而终止: {result}")
        else:
            print(f"任务 '{task_name}' 正常结束，本次运行共处理了 {result} 个新商品。")


if __name__ == "__main__":
    asyncio.run(main())
