import pytest

from src.domain.models.task import Task, TaskCreate, TaskUpdate


def make_task(**changes):
    return Task(**{
        "id": 1,
        "task_name": "Sony A7M4",
        "keyword": "sony a7m4",
        "keyword_rules": ["a7m4"],
        **changes,
    })


def test_task_can_start_and_stop():
    task = make_task()

    assert task.can_start() is True
    assert task.can_stop() is False
    assert make_task(keyword_rules=[]).can_start() is False

    running = task.model_copy(update={"is_running": True})
    assert running.can_start() is False
    assert running.can_stop() is True


def test_task_apply_update():
    task = make_task(account_state_file="state/camera.json", is_running=True)
    updated = task.apply_update(TaskUpdate(enabled=False, max_pages=5))

    assert updated.enabled is False
    assert updated.max_pages == 5
    assert updated.task_name == task.task_name
    assert updated.is_running is True
    assert updated.account_strategy == "fixed"
    assert updated.account_state_file == "state/camera.json"


def test_legacy_keyword_groups_are_flattened_to_keyword_rules():
    task = TaskCreate(
        task_name="Legacy",
        keyword="sony a7m4",
        keyword_rule_groups=[
            {"include_keywords": ["a7m4", "验货宝"], "exclude_keywords": ["瑕疵"]},
            {"include_keywords": ["全画幅", "A7M4"], "exclude_keywords": ["拆修"]},
        ],
    )

    assert task.keyword_rules == ["a7m4", "验货宝", "全画幅"]


def test_enabled_task_requires_keyword_rules():
    with pytest.raises(ValueError, match="筛选关键词"):
        TaskCreate(task_name="No rules", keyword="sony a7m4")
    assert TaskCreate(task_name="Draft", keyword="sony a7m4", enabled=False).keyword_rules == []


def test_create_task_requires_state_file_for_fixed_account_strategy():
    with pytest.raises(ValueError, match="固定账号模式下必须选择账号"):
        TaskCreate(task_name="Fixed account", keyword="sony a7m4", keyword_rules=["a7m4"],
                   account_strategy="fixed")

