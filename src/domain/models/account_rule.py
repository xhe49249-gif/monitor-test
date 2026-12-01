"""王者荣耀账号监控方案、可配置规则和评估记录。"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictInt, StringConstraints, field_validator, model_validator


Operator = Literal["range", "gte", "lte", "in", "all_of", "any_of"]
FieldType = Literal["number", "text", "date", "boolean", "skins"]
Truth = Literal["true", "false", "unknown"]
UnknownPolicy = Literal["reject", "accept", "review"]
MatchResult = Literal["match", "no_match", "review"]


class RuleField(BaseModel):
    name: str
    label: str
    type: FieldType
    operators: tuple[Operator, ...]


ORDERED_OPERATORS = ("range", "gte", "lte")
RULE_FIELDS = {
    field.name: field
    for field in (
        *(
            RuleField(name=name, label=label, type="number", operators=ORDERED_OPERATORS)
            for name, label in (
                ("price", "价格"),
                ("skin_count", "皮肤总数"),
                ("honor_collection_count", "荣耀典藏数量"),
                ("wushuang_count", "无双皮肤数量"),
                ("legendary_count", "传说皮肤数量"),
                ("epic_count", "史诗皮肤数量"),
                ("hero_count", "英雄数量"),
                ("nobility_level", "贵族等级"),
            )
        ),
        *(
            RuleField(name=name, label=label, type="text", operators=("in",))
            for name, label in (
                ("platform", "交易平台"),
                ("server", "游戏区服"),
                ("os", "操作系统"),
                ("current_rank", "当前段位"),
                ("highest_rank", "历史最高段位"),
                ("status", "商品状态"),
                ("source", "数据来源"),
                ("skin_qualities", "拥有的皮肤品质"),
                ("skin_rarities", "拥有的皮肤稀有属性"),
            )
        ),
        RuleField(name="published_at", label="商品发布时间", type="date", operators=ORDERED_OPERATORS),
        RuleField(name="updated_at", label="来源更新时间", type="date", operators=ORDERED_OPERATORS),
        RuleField(name="skin_limited", label="拥有的皮肤限定属性", type="boolean", operators=("in",)),
        RuleField(name="skins", label="指定皮肤（ID、名称或别名）", type="skins", operators=("all_of", "any_of")),
    )
}


def parse_rule_threshold(value: JsonValue, field_type: FieldType) -> Decimal | date:
    """数值使用 Decimal，日期以 YYYY-MM-DD 日历日为比较单位。"""
    if field_type == "date":
        if not isinstance(value, str):
            raise ValueError("日期须使用 YYYY-MM-DD。")
        try:
            day = date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("日期须使用有效的 YYYY-MM-DD。") from exc
        if day.isoformat() != value:
            raise ValueError("日期须使用 YYYY-MM-DD。")
        return day

    if type(value) not in (str, int, float):
        raise ValueError("阈值须是有限数值。")
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("阈值须是有限数值。") from exc
    if not number.is_finite():
        raise ValueError("阈值须是有限数值。")
    return number


class RuleCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["condition"]
    field: str
    operator: Operator
    value: JsonValue

    @model_validator(mode="after")
    def validate_condition(self) -> RuleCondition:
        definition = RULE_FIELDS.get(self.field)
        if definition is None or self.operator not in definition.operators:
            raise ValueError("该字段不支持此运算符。")

        if self.operator == "range":
            if (
                not isinstance(self.value, dict)
                or self.value.keys() - {"min", "max"}
                or all(self.value.get(bound) is None for bound in ("min", "max"))
            ):
                raise ValueError("范围须提供最小值或最大值。")
            lower = self.value.get("min")
            upper = self.value.get("max")
            lower = parse_rule_threshold(lower, definition.type) if lower is not None else None
            upper = parse_rule_threshold(upper, definition.type) if upper is not None else None
            if lower is not None and upper is not None and lower > upper:
                raise ValueError("最小值不能大于最大值。")
        elif self.operator in ("gte", "lte"):
            parse_rule_threshold(self.value, definition.type)
        else:
            self._validate_choices(definition.type)
        return self

    def _validate_choices(self, field_type: FieldType) -> None:
        if not isinstance(self.value, list) or not 1 <= len(self.value) <= 200:
            raise ValueError("请提供 1 到 200 个选项。")
        if field_type == "boolean":
            valid = all(type(choice) is bool for choice in self.value)
        else:
            valid = all(
                isinstance(choice, str) and 1 <= len(choice.strip()) <= 200
                for choice in self.value
            )
        if not valid:
            raise ValueError("选项的类型或长度无效。")


class RuleGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["and", "or"]
    children: list[Rule] = Field(min_length=1, max_length=100)


class RuleExclusion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["not"]
    child: Rule


Rule = Annotated[RuleCondition | RuleGroup | RuleExclusion, Field(discriminator="type")]
RuleGroup.model_rebuild()
RuleExclusion.model_rebuild()


PreferredSkins = Annotated[list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]], Field(max_length=200)]


class MonitoringPlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    task_id: StrictInt | None = Field(default=None, ge=0)
    unknown_policy: UnknownPolicy = "review"
    rule: Rule | None
    preferred_skins: PreferredSkins = Field(default_factory=list)

    @field_validator("preferred_skins")
    @classmethod
    def unique_preferences(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def validate_rule_size(self) -> MonitoringPlanInput:
        if self.rule is None:
            if not self.preferred_skins:
                raise ValueError("请选择至少一个筛选条件或一款偏好皮肤。")
            return self
        pending = [(self.rule, 1)]
        count = 0
        while pending:
            node, depth = pending.pop()
            count += 1
            if depth > 12 or count > 100:
                raise ValueError("单条规则最多 12 层、100 个节点。")
            if isinstance(node, RuleGroup):
                pending.extend((child, depth + 1) for child in node.children)
            elif isinstance(node, RuleExclusion):
                pending.append((node.child, depth + 1))
        return self


class MonitoringPlan(MonitoringPlanInput):
    id: int
    version: int
    created_at: datetime
    updated_at: datetime


class MonitoringPlanVersion(BaseModel):
    plan_id: int
    version: int
    unknown_policy: UnknownPolicy
    rule: Rule | None
    preferred_skins: PreferredSkins = Field(default_factory=list)
    created_at: datetime


class EvaluateMonitoringPlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: StrictInt | None = Field(default=None, ge=1)
    offset: StrictInt = Field(default=0, ge=0)
    limit: StrictInt = Field(default=50, ge=1, le=100)


class RuleReason(BaseModel):
    path: str
    field: str | None = None
    truth: Truth
    message: str


class MonitoringPlanMatch(BaseModel):
    id: int
    plan_id: int
    task_id: int | None
    version: int
    account_id: int
    account_title: str | None
    observation_id: int
    result: MatchResult
    truth: Truth
    reasons: list[RuleReason]
    evaluated_at: datetime


class CurrentCandidate(BaseModel):
    account_id: int
    title: str | None
    price: Decimal | None
    url: str | None
    preferences: list[str]


class CurrentCandidates(BaseModel):
    items: list[CurrentCandidate]
    total: int
    offset: int
    limit: int


class MonitoringPlanMatches(BaseModel):
    items: list[MonitoringPlanMatch]
    total: int
    limit: int
    offset: int


class RuleFieldsResponse(BaseModel):
    fields: list[RuleField]
