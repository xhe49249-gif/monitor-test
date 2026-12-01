"""任务配置模型及关键词规则兼容。"""

import re
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.core.cron_utils import validate_cron_expression
from src.services.account_strategy_service import (
    clean_account_state_file,
    normalize_account_strategy,
)


class TaskStatus(str, Enum):
    STOPPED = "stopped"
    RUNNING = "running"
    SCHEDULED = "scheduled"


AccountStrategy = Literal["auto", "fixed", "rotate"]


def _normalize_keywords(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = re.split(r"[\n,]+", value)
    elif not isinstance(value, (list, tuple, set)):
        value = [value]

    keywords = {}
    for item in value:
        if isinstance(item, (str, int, float)) and (keyword := str(item).strip()):
            keywords.setdefault(keyword.lower(), keyword)
    return list(keywords.values())


def _normalize_keyword_payload(payload):
    if not isinstance(payload, dict):
        return payload
    values = dict(payload)
    if "keyword_rules" in values:
        values["keyword_rules"] = _normalize_keywords(values["keyword_rules"])
    elif isinstance(values.get("keyword_rule_groups"), list):
        keywords = []
        for group in values["keyword_rule_groups"]:
            if isinstance(group, dict):
                keywords.extend(_normalize_keywords(group.get("include_keywords")))
        values["keyword_rules"] = _normalize_keywords(keywords)
    return values


def legacy_task_payload(payload: dict) -> dict:
    """保留旧任务设置，需要新规则的任务保持停用。"""
    values = _normalize_keyword_payload(payload)
    if str(values.get("decision_mode", "")).strip().lower() == "ai":
        values["keyword_rules"] = []
    if not values.get("keyword_rules"):
        values["enabled"] = False
        values["is_running"] = False
    for field in (
        "decision_mode", "analyze_images", "ai_prompt_file",
        "ai_prompt_base_file", "ai_prompt_criteria_file", "ai_prompt_text",
    ):
        values.pop(field, None)
    return values


def _normalize_optional_string(value):
    return None if value in (None, "", "null", "undefined") else value


def _normalize_price(value):
    value = _normalize_optional_string(value)
    return str(value) if isinstance(value, (int, float)) else value


class _TaskConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    task_name: str
    enabled: bool = True
    keyword: str
    description: str | None = ""
    max_pages: int = 3
    personal_only: bool = True
    min_price: str | None = None
    max_price: str | None = None
    cron: str | None = None
    account_state_file: str | None = None
    account_strategy: AccountStrategy = "auto"
    free_shipping: bool = True
    new_publish_option: str | None = None
    region: str | None = None
    keyword_rules: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def normalize_payload(cls, payload):
        values = _normalize_keyword_payload(payload)
        if isinstance(values, dict):
            values["account_state_file"] = clean_account_state_file(values.get("account_state_file"))
            values["account_strategy"] = normalize_account_strategy(
                values.get("account_strategy"), values["account_state_file"]
            )
        return values

    @field_validator("min_price", "max_price", mode="before")
    @classmethod
    def normalize_price(cls, value):
        return _normalize_price(value)

    def validate_enabled_config(self) -> None:
        if self.enabled and not self.keyword_rules:
            raise ValueError("启用任务前至少添加一个筛选关键词。")
        if self.account_strategy == "fixed" and not self.account_state_file:
            raise ValueError("固定账号模式下必须选择账号。")


class Task(_TaskConfig):
    id: int | None = None
    is_running: bool = False

    def can_start(self) -> bool:
        return self.enabled and bool(self.keyword_rules) and not self.is_running

    def can_stop(self) -> bool:
        return self.is_running

    def apply_update(self, update: "TaskUpdate") -> "Task":
        payload = {**self.model_dump(), **update.model_dump(exclude_unset=True)}
        updated = self.model_validate(payload)
        updated.validate_enabled_config()
        return updated


class TaskCreate(_TaskConfig):
    @field_validator("cron", mode="before")
    @classmethod
    def validate_cron(cls, value):
        return validate_cron_expression(_normalize_optional_string(value))

    @model_validator(mode="after")
    def validate_config(self):
        self.validate_enabled_config()
        return self


class TaskUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    task_name: str | None = None
    enabled: bool | None = None
    keyword: str | None = None
    description: str | None = None
    max_pages: int | None = None
    personal_only: bool | None = None
    min_price: str | None = None
    max_price: str | None = None
    cron: str | None = None
    account_state_file: str | None = None
    account_strategy: AccountStrategy | None = None
    free_shipping: bool | None = None
    new_publish_option: str | None = None
    region: str | None = None
    keyword_rules: list[str] | None = None

    @model_validator(mode="before")
    @classmethod
    def normalize_payload(cls, payload):
        return _normalize_keyword_payload(payload)

    @field_validator("min_price", "max_price", mode="before")
    @classmethod
    def normalize_price(cls, value):
        return _normalize_price(value)

    @field_validator("cron", mode="before")
    @classmethod
    def validate_cron(cls, value):
        return validate_cron_expression(_normalize_optional_string(value))
